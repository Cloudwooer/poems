#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
中国诗歌网 · 我的诗歌同步 + 结构化解析

站点真实结构（单首详情页 /c/YYYY-MM-DD/ID.shtml）:
  <h3>              标题（权威）
  .signatureDiv     .signature=标签(题记：/序：) + .signatureBox=序正文
  .mwebfont         标题复本《…》 + 韵部行(平水●十灰) + 正文(<br> 分行)
  .noteBox          .note=标签(注释：) + .noteCon=注释正文

正文里还会出现（均已按真实样本处理）:
  · 组诗小节标题    夜宿沪定 / 七曲山 / （一）浣花溪 / 二：〈泥盆栽葱〉 / 秋行鹧鸪山●平水●四支
  · 小节内小序      小序：同窗偕游龙苍沟…
  · 小节内脚注      ☆：时在辛丑九月初…
  · 开头整段散文    实为序，不是诗句（后面常跟一行重复的《标题》）

同步模式:
  --mode incremental  默认，按「发布时间」拉新增：列表按发布时间倒序，
                      从最新一页读到「上次同步过的那首」就停（翻 1~2 页就够）。
                      只抓本地没有的作品，已有记录直接复用、不发请求。
                      适用：只发新诗、不改旧稿（站点没有 Last-Modified/ETag，
                      「改正文但标题和日期都没变」这种改动抓不到）。
  --mode full         全量：每首重抓重解析，能发现任何改动（172 首约 2 分半）。
  --since 2025-01-01  额外把该日期之后发布的作品重抓一遍（含已有的）。

用法:
  python3 zgshige_sync.py                        # 增量
  python3 zgshige_sync.py --mode full            # 全量重建
  python3 zgshige_sync.py --limit 3 --verbose    # 试跑
产物: <out>/poems.json, poems.jsonl, raw/*.html, sync_report.json
"""
import argparse, hashlib, html, json, os, re, sys, time
from datetime import datetime, timedelta, timezone
from collections import Counter
import urllib.parse, urllib.request, urllib.error

BASE = "https://www.zgshige.cn"
LIST = BASE + "/zcms/poem/list"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

CST = timezone(timedelta(hours=8))       # 中国标准时间，固定用这个，避免 CI 机器是 UTC


def now_cst():
    """当前北京时间，ISO 字符串（带 +08:00）"""
    return datetime.now(CST).strftime("%Y-%m-%dT%H:%M:%S+08:00")


CN_NUM = {"一":1,"二":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9,"十":10,
          "十一":11,"十二":12,"十三":13,"十四":14,"十五":15,"十六":16,"十八":18,"二十":20}
FORM_WORDS = ["七古","五古","七律","五律","七绝","五绝","七言","五言","古风","律诗","绝句","排律",
              "词","曲","赋","新诗","现代诗","散文诗","歌行","乐府","竹枝词","四言","六言"]
SEQ_RE = re.compile(r"^[一二三四五六七八九十]+首$")
RHYME_SYS = ("平水韵", "平水", "词林正韵", "中华新韵", "中华通韵", "佩文")

NOTE_RE = re.compile(r"^(题记|小序|序|注|☆|★|※|▲)\s*[:：]?")
ENUM_RE = re.compile(r"^[（(]?\s*([一二三四五六七八九十百\d]{1,3})\s*[）)]?\s*$")
ENUM_HEAD_RE = re.compile(r"^([（(]?\s*[一二三四五六七八九十百\d]{1,3}\s*[）)]?)\s*[:：]\s*(.*)$")
BRACKET_RE = re.compile(r"[《〈]([^》〉]+)[》〉]")
SENTENCE_RE = re.compile(r"[。！？…]")

# 解析规则版本：规则一改就把这个数字 +1，增量同步会自动重解析旧记录
SCHEMA_VERSION = 5


# ---------------------------------------------------------------- HTTP
def fetch(url, timeout=30, retries=3):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Referer": BASE + "/",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return raw.decode(r.headers.get_content_charset() or "utf-8", errors="ignore"), r.status
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (403, 404):
                break
        except Exception as e:                                  # noqa: BLE001
            last = e
        time.sleep(1.2 * (i + 1))
    raise RuntimeError(f"抓取失败 {url}: {last}")


# ---------------------------------------------------------------- 文本工具
def text_of(fragment):
    s = re.sub(r"<br\s*/?>", "\n", fragment or "", flags=re.I)
    s = re.sub(r"</(p|div)\s*>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s).replace("\xa0", " ").replace("\u3000", " ")
    out, prev_blank = [], True
    for ln in s.replace("\r", "").split("\n"):
        ln = ln.strip()
        if not ln:
            if prev_blank or not out:
                continue
            prev_blank = True
            out.append("")
        else:
            prev_blank = False
            out.append(ln)
    while out and out[-1] == "":
        out.pop()
    return out


def block(raw, cls):
    """取 <div class="…cls…"> 内部 HTML，按嵌套层级配对"""
    m = re.search(r'<div[^>]*class="[^"]*\b' + re.escape(cls) + r'\b[^"]*"[^>]*>', raw)
    if not m:
        return None
    i, depth = m.end(), 1
    tag_re = re.compile(r"<div\b[^>]*>|</div\s*>", re.I)
    while depth > 0:
        t = tag_re.search(raw, i)
        if not t:
            return raw[m.end():]
        depth += -1 if t.group(0).lower().startswith("</") else 1
        i = t.end()
    return raw[m.end(): i - len("</div>")]


def title_from_h3(raw):
    m = re.search(r"<h3[^>]*>([\s\S]{1,300}?)</h3>", raw)
    if not m:
        return None
    t = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
    return re.sub(r"^[《巜〈\s]+|[》巛〉\s]+$", "", t) or None


def column_from_crumb(raw):
    i = raw.find("<h3")
    zone = raw[:i] if i > 0 else raw[:5000]
    found = []
    for c in re.findall(r"<a[^>]*>([^<]{2,40})</a>", html.unescape(zone)):
        c = c.strip()
        if not c or c in ("首页", "-->", "/") or "$" in c or "{" in c:
            continue
        found.append(c)
    return found[-1] if found else None


def split_stanzas(lines):
    out, cur = [], []
    for ln in lines:
        if not ln:
            if cur:
                out.append(cur); cur = []
        else:
            cur.append(ln)
    if cur:
        out.append(cur)
    return out


def cjk_len(s):
    return len(re.sub(r"[^\u4e00-\u9fff]", "", s or ""))


# ---------------------------------------------------------------- 标题 / 体裁
def split_segments(title):
    segs = [s.strip() for s in re.split(r"[●・]", title or "") if s.strip()]
    main = segs[0] if segs else title
    form = sequence = None
    sub, has_seq = [], False
    for s in segs[1:]:
        if SEQ_RE.match(s):
            sequence = CN_NUM.get(s[0]); continue
        if s in ("并序", "有序", "序"):
            has_seq = True; continue
        if any(w in s for w in FORM_WORDS):
            form = form or s; continue
        sub.append(s)
    return main, segs[1:], form, sequence, has_seq, sub


ANNOT_EXTRA = ("古风", "律诗", "绝句", "歌行", "乐府", "竹枝", "排律")


def parse_annotation(line):
    """识别标题下的标注行：'七言●古风'、'平水●十灰'、'中华通韵●八寒'
    返回 (form, rhyme_sys, rhyme_bu)；不像标注行返回 (None, None, None)。
    注意：诗句末尾的 ● 是脚注符号（如「雨霁芙蓉开天光●」），不能当标注行。"""
    t = (line or "").strip()
    if "●" not in t or cjk_len(t) > 18 or re.search(r"[。！？，、；：]", t):
        return None, None, None
    segs = [x.strip() for x in t.split("●") if x.strip()]
    if len(segs) < 2:
        return None, None, None
    has_sys = any(any(x in seg for x in RHYME_SYS) for seg in segs)
    has_form = any(any(w in seg for w in FORM_WORDS) or any(w in seg for w in ANNOT_EXTRA)
                   for seg in segs)
    if not (has_sys or has_form):
        return None, None, None
    form_parts, rhyme_sys, rhyme_bu = [], None, None
    for seg in segs:
        if any(w in seg for w in FORM_WORDS) or any(w in seg for w in ANNOT_EXTRA):
            form_parts.append(seg)
            continue
        hit = next((x for x in RHYME_SYS if x in seg), None)
        if hit:
            rhyme_sys = rhyme_sys or hit
            continue
        if has_sys and 1 <= cjk_len(seg) <= 6:
            rhyme_bu = rhyme_bu or seg
            continue
        return None, None, None
    if not form_parts and not rhyme_sys:
        return None, None, None
    return ("·".join(form_parts) or None), rhyme_sys, rhyme_bu


def parse_rhyme_line(line):
    if not line or "●" not in line:
        return None, None
    sys_name = next((s for s in RHYME_SYS if s in line), None)
    if not sys_name:
        return None, None
    bu = line.split("●")[-1].strip()
    return sys_name, (bu if 1 <= len(bu) <= 6 else None)


def guess_genre(lines):
    lens = [cjk_len(l) for l in lines if l]
    lens = [n for n in lens if 1 < n <= 12]
    if not lens:
        return None, None
    top, cnt = Counter(lens).most_common(1)[0]
    if top in (5, 7) and cnt >= max(2, len(lens) * 0.6):
        return "近体/古体", ("七言" if top == 7 else "五言")
    return None, None


# ---------------------------------------------------------------- 小节（二级标题）
def is_note(line):
    return bool(NOTE_RE.match((line or "").strip()))


def is_prose(line):
    t = (line or "").strip()
    return bool(re.search(r"[。，、；：]", t)) or cjk_len(t) > 14


def dominant_len(lines):
    lens = [cjk_len(l) for l in lines if l and not is_note(l) and not is_prose(l)]
    lens = [n for n in lens if 2 <= n <= 14]
    if not lens:
        return None
    top, cnt = Counter(lens).most_common(1)[0]
    return top if cnt / len(lens) >= 0.4 else None


def heading_kind(line):
    t = (line or "").strip().rstrip("，,、；;")
    if not t or is_note(t):
        return None
    if ENUM_RE.match(t):
        return "enum"
    if BRACKET_RE.search(t) and cjk_len(t) <= 18 and not SENTENCE_RE.search(t):
        return "bracket"
    if "●" in t and any(s in t for s in RHYME_SYS):
        return "rhyme"
    return None


def is_bare_title(line, rest, L):
    """无标记小标题：只在「段首 + 后半段是格律诗行」时成立"""
    t = (line or "").strip()
    if not t or is_note(t) or heading_kind(t) or SENTENCE_RE.search(t):
        return False
    n = cjk_len(t)
    if n == 0 or n > 14 or (L is not None and n >= L):
        return False
    if L is None:
        return n <= 6
    return sum(1 for l in rest if cjk_len(l) in (5, 7) and not is_prose(l)) >= 1


def consume_headings(st, L, allow_bare):
    bare_ok = allow_bare and L is not None
    if len(st) == 1 and not is_note(st[0]):
        only = st[0]
        if heading_kind(only):
            return [only], 1
        if bare_ok and cjk_len(only) <= 14 and cjk_len(only) < L and not SENTENCE_RE.search(only):
            return [only], 1
        return [], 0
    heads, i = [], 0
    while i < len(st):
        line = st[i]
        if heading_kind(line):
            heads.append(line); i += 1
            if i < len(st) and cjk_len(st[i]) <= 6 and not is_note(st[i]) and not SENTENCE_RE.search(st[i]):
                heads.append(st[i]); i += 1
            continue
        if bare_ok and not heads and len(st) >= 2 and is_bare_title(line, st[1:], L):
            heads.append(line); i += 1
        break
    return heads, i


def parse_heading(raw_lines):
    label = title = rhyme = None
    for ln in [l.strip() for l in raw_lines]:
        if not ln:
            continue
        t = ln.rstrip("，,、；;")
        m = ENUM_RE.match(t)
        if m:
            label = label or m.group(1); continue
        m2 = ENUM_HEAD_RE.match(t)
        if m2:
            label = label or m2.group(1).strip()
            t = m2.group(2).strip()
            if not t:
                continue
        mb = BRACKET_RE.search(t)
        if mb:
            title = title or mb.group(1).strip(); continue
        if "●" in t:
            parts = [p.strip() for p in re.split(r"●", t) if p.strip()]
            if any(s in t for s in RHYME_SYS):
                rhyme = rhyme or t
                head = next((p for p in parts if not any(s in p for s in RHYME_SYS)), None)
                if head:
                    title = title or head
                continue
            title = title or t; continue
        if title is None:
            title = t
    if title:
        title = title.strip("，,、；;:：")
    return label, title, rhyme


def _consume_note(lines, i):
    kind = "preface" if re.match(r"^(小序|题记|序)", lines[i]) else "note"
    collected = []
    while i < len(lines):
        t = lines[i].strip()
        if not collected or is_prose(t) or is_note(t):
            collected.append(t); i += 1; continue
        break
    text = "\n".join(collected)
    text = re.sub(r"^(小序|题记|序|注|☆|★|※|▲)\s*[:：]?\s*", "", text).strip()
    return kind, text, i


def split_sections(stanzas, seq_count=None, poem_title=None):
    """返回 (sections, confidence)；sections=[{index,label,title,rhyme,preface,note,lines}]"""
    stanzas = [[l.strip() for l in st if l.strip()] for st in (stanzas or [])]
    stanzas = [st for st in stanzas if st]
    if not stanzas:
        return [], None
    if poem_title:                              # 正文里重复的《标题》行剔除
        clean = []
        for st in stanzas:
            st = [l for l in st
                  if BRACKET_RE.sub(lambda m: m.group(1), l).strip("《》〈〉") != poem_title.strip()]
            if st:
                clean.append(st)
        stanzas = clean or stanzas

    all_lines = [l for st in stanzas for l in st]
    L = dominant_len(all_lines)
    allow_bare = bool(seq_count)

    secs, pending, cur = [], [], None

    def open_section():
        nonlocal cur, pending
        if cur is not None:
            secs.append(cur)
        label, title, rhyme = parse_heading(pending)
        cur = {"index": len(secs) + 1, "label": label, "title": title,
               "rhyme": rhyme, "preface": None, "note": None, "lines": []}
        pending = []

    for st in stanzas:
        heads, i = consume_headings(st, L, allow_bare)
        if heads:
            pending.extend(heads)
            open_section()
        while i < len(st) and is_note(st[i]):
            if cur is None:
                open_section()
            kind, text, i = _consume_note(st, i)
            key = "preface" if kind == "preface" else "note"
            cur[key] = ((cur[key] + "\n") if cur[key] else "") + text
        rest = st[i:]
        if rest:
            if cur is None:
                open_section()
            cur["lines"].extend(rest)
    if cur is not None:
        secs.append(cur)

    secs = [s for s in secs if s["lines"]]
    for n, s in enumerate(secs, 1):
        s["index"] = n
    if len(secs) < 2:
        return [], None
    if seq_count and len(secs) == seq_count:
        return secs, "declared"
    strong = sum(1 for s in secs if s["label"] or s["title"] or s["rhyme"])
    if seq_count:
        return (secs, "heading") if strong >= 2 else ([], None)
    return (secs, "heading") if strong >= len(secs) - 1 else ([], None)


# ---------------------------------------------------------------- 解析单首
def parse_detail(url, raw, scraped_at, author_fallback=None):
    title = title_from_h3(raw)

    sig_html = block(raw, "signatureDiv")
    preface, preface_label = None, None
    if sig_html:
        lab = text_of(block(sig_html, "signature") or "")
        bod = text_of(block(sig_html, "signatureBox") or "")
        preface_label = (lab[0].rstrip(":：") if lab else "题记") or "题记"
        preface = "\n".join(bod).strip().lstrip(":：;； ").strip() or ("\n".join(lab).strip() or None)

    lines = text_of(block(raw, "mwebfont") or "")
    title_in_body = None
    if lines:
        m = re.search(r"[《巜〈]([^》巛〉]+)[》巛〉]", lines[0])
        if m:
            title_in_body = m.group(1).strip()
            lines = lines[1:]
    while lines and title and lines[0].strip("《》巜巛 ") == title.strip("《》巜巛 "):
        lines = lines[1:]
    # 标题正下方可能的标注行：'七言●古风' / '平水●十灰' —— 是元信息，不是诗句
    rhyme_sys = rhyme_bu = None
    form_annotated = None
    if lines:
        ann_form, ann_sys, ann_bu = parse_annotation(lines[0])
        if ann_form or ann_sys:
            form_annotated = ann_form
            rhyme_sys, rhyme_bu = ann_sys, (ann_bu or rhyme_bu)
            lines = lines[1:]

    notes, notes_label = None, None
    note_html = block(raw, "noteBox")
    if note_html:
        lab = text_of(block(note_html, "note") or "")
        con = text_of(block(note_html, "noteCon") or "")
        notes_label = (lab[0].rstrip(":：") if lab else "注释") or "注释"
        notes = "\n".join(con).strip() or None

    preface_pos = None
    if preface:
        isig, imweb = raw.find('class="signatureDiv"'), raw.find('class="mwebfont"')
        preface_pos = "after" if (isig > imweb >= 0) else "before"
    if not preface:
        for i, ln in enumerate(lines):
            if re.match(r"^(题记|小序|序|并序)\s*[:：]", ln):
                tail = [x for x in lines[i:] if x]
                if len(tail) <= 3:
                    preface = re.sub(r"^(题记|小序|序|并序)\s*[:：]\s*", "", "\n".join(tail)).strip()
                    preface_label, preface_pos = "题记", ("after" if i > 0 else "before")
                    lines = lines[:i]
                break

    stanzas = split_stanzas(lines)
    # 开头段落是「序：…」这类散文、后面才是诗句 —— 视为序（可能多行）
    if not preface and len(stanzas) >= 2:
        first = stanzas[0]
        joined = "".join(first)
        labelled = bool(re.match(r"^(序|题记|小序|并序)\s*[:：]", joined))
        prose_only = (len(first) <= 3 and all(is_prose(l) for l in first)
                      and sum(cjk_len(l) for l in first) > 30)
        rest = [l for st in stanzas[1:] for l in st]
        verse_ok = bool(rest) and sum(1 for l in rest if cjk_len(l) in (5, 7)) >= max(2, len(rest) * 0.5)
        if (labelled or prose_only) and verse_ok:
            label_m = re.match(r"^(序|题记|小序|并序)\s*[:：]\s*", joined)
            preface = (joined[label_m.end():] if label_m else joined).strip()
            preface_label, preface_pos = (label_m.group(1) if label_m else "序"), "before"
            stanzas = stanzas[1:]
            lines = [l for st in stanzas for l in st]

    body = [l for l in lines if l]
    pub = re.search(r"(20\d{2})年(\d{2})月(\d{2})日\s*(\d{1,2}):(\d{2})",
                    html.unescape(re.sub(r"<[^>]+>", " ", raw)))
    views = re.search(r"浏览[：:]\s*<span[^>]*>\s*(\d+)", raw)
    am = re.search(r"作者[：:]\s*(?:<[^>]+>\s*)*([\u4e00-\u9fffA-Za-z·.]{2,20})(?=\s*<)", raw)

    src_title = title or title_in_body
    main, segs, form, sequence, has_seq, sub = split_segments(src_title or "")
    form = form or form_annotated          # 标题里没写体裁，就用正文顶部的标注行
    genre, wordprint = guess_genre(body)
    column = column_from_crumb(raw)
    col_genre = ("旧体诗" if column and "旧体" in column
                 else "现代诗" if column and "现代诗" in column else None)

    sections, sec_conf = split_sections(stanzas, sequence, main)

    published_at = (f"{pub.group(1)}-{pub.group(2)}-{pub.group(3)}T"
                    f"{int(pub.group(4)):02d}:{pub.group(5)}:00+08:00") if pub else None

    return {
        "id": (re.search(r"/(\d+)\.shtml", url) or [None, None])[1],
        "schema_version": SCHEMA_VERSION,
        "url": url,
        "title": main,
        "title_raw": src_title,
        "title_segments": segs,
        "subtitle": "；".join(sub) if sub else None,
        "form": form,
        "form_inferred": wordprint,
        "rhyme_system": rhyme_sys,
        "rhyme_bu": rhyme_bu,
        "sequence_count": sequence,
        "has_preface_flag": has_seq,
        "preface": preface,
        "preface_label": preface_label if preface else None,
        "preface_position": preface_pos,
        "notes": notes,
        "notes_label": notes_label if notes else None,
        "sections": sections,                       # ← 二级标题结构
        "sections_confidence": sec_conf,
        "body": body,
        "stanzas": stanzas,
        "line_count": len(body),
        "line_lengths": sorted({cjk_len(l) for l in body}),
        "genre": col_genre or genre,
        "genre_source": "column" if col_genre else ("heuristic" if genre else None),
        "author": (am.group(1).strip() if am else author_fallback),
        "published_at": published_at,
        "views": int(views.group(1)) if views else None,
        "column": column,
        "scraped_at": scraped_at,
        "content_hash": hashlib.sha1(
            ("|".join([src_title or ""] + body + [preface or ""] + [notes or ""])).encode()
        ).hexdigest()[:16],
    }


def list_url(poet, page_index, article_id, uid, catalog_id, site_id=122):
    """注意：站点 PageIndex 是 0 基 —— PageIndex=0 才是第 1 页（最新），
    PageIndex=1 是第 2 页。踩过这个坑：从 1 开始会整整漏掉最新一页。"""
    q = {"SiteID": site_id, "poetname": poet, "articleID": article_id,
         "articleContributeUID": uid, "catalogID": catalog_id, "PageIndex": page_index}
    return LIST + "?" + urllib.parse.urlencode(q)


def date_of(url):
    m = re.search(r"/c/(\d{4}-\d{2}-\d{2})/", url)
    return m.group(1) if m else None


# ---------------------------------------------------------------- 主流程
def reparse_local(a, jp, scraped_at):
    """用本地留档的原始 HTML 重新解析，不联网。"""
    if not os.path.exists(jp):
        print("✗ 还没有 poems.json，先跑一次正常同步")
        return
    prev = json.load(open(jp, encoding="utf-8"))
    raw_dir = os.path.join(a.out, "raw")
    poems, missed, changed = [], [], 0
    for p in prev.get("poems", []):
        f = os.path.join(raw_dir, f"{p['id']}.html")
        if not os.path.exists(f):
            poems.append(p); missed.append(p["id"]); continue
        doc = open(f, encoding="utf-8", errors="ignore").read()
        fresh = parse_detail(p["url"], doc, scraped_at, author_fallback=p.get("author") or a.poet)
        fresh["list_title"] = p.get("list_title")
        if fresh["content_hash"] != p.get("content_hash"):
            changed += 1
        poems.append(fresh)
    poems.sort(key=lambda x: (x.get("published_at") or ""), reverse=True)
    report = {"mode": "reparse-local", "scraped_at": scraped_at, "reparsed": len(poems) - len(missed),
              "changed": changed, "no_raw": len(missed)}
    prev.update({"poems": poems, "count": len(poems), "scraped_at": scraped_at,
                 "sync_report": report,
                 "sync_state": {"last_published": max([(x.get("published_at") or "")[:10] for x in poems]) if poems else None,
                                "last_sync_at": scraped_at}})
    json.dump(prev, open(jp, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    with open(os.path.join(a.out, "poems.jsonl"), "w", encoding="utf-8") as f:
        for x in poems:
            f.write(json.dumps(x, ensure_ascii=False) + "\n")
    print(f"[done] 离线重解析 {len(poems) - len(missed)} 首，内容变化 {changed} 首"
          + (f"，缺原始页 {len(missed)} 首" if missed else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--poet", default="北彬")
    ap.add_argument("--article-id", default="20597947")
    ap.add_argument("--uid", default="396832")
    ap.add_argument("--catalog-id", default="15111")
    ap.add_argument("--out", default="poems")
    ap.add_argument("--mode", choices=["incremental", "full"], default="incremental")
    ap.add_argument("--reparse-local", action="store_true",
                    help="不联网：用 poems/raw/ 里的原始页面重新解析（改了解析规则时用，秒级）")
    ap.add_argument("--since", default=None, help="只回抓该日期(YYYY-MM-DD)之后发布的")
    ap.add_argument("--max-pages", type=int, default=30)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--delay", type=float, default=0.4)
    ap.add_argument("--no-raw", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()

    os.makedirs(a.out, exist_ok=True)
    if not a.no_raw:
        os.makedirs(os.path.join(a.out, "raw"), exist_ok=True)
    scraped_at = now_cst()
    jp = os.path.join(a.out, "poems.json")

    if a.reparse_local:
        reparse_local(a, jp, scraped_at)
        return

    store = {}
    if os.path.exists(jp) and a.mode == "incremental":
        try:
            prev = json.load(open(jp, encoding="utf-8"))
            store = {p["id"]: p for p in prev.get("poems", [])}
            print(f"[state] 已有 {len(store)} 首本地记录（增量模式）")
        except Exception:                                       # noqa: BLE001
            store = {}

    # 1) 列表：PageIndex 0 基，按发布时间倒序；增量模式遇到「更早于水位」就停
    watermark = None
    if store and a.mode == "incremental":
        dates = [ (p.get("published_at") or "")[:10] for p in store.values() ]
        dates = [d for d in dates if d]
        watermark = max(dates) if dates else None
        print(f"[state] 水位（本地最新发布时间）= {watermark or '无'}，"
              f"只拉这个时间点及之后的新作品")

    seen, items = set(), []
    for idx in range(0, a.max_pages):
        doc, _ = fetch(list_url(a.poet, idx, a.article_id, a.uid, a.catalog_id))
        found = re.findall(r'sr_dt_title">\s*<a href="([^"]+)"[^>]*>\s*[《巜]([^》巛]*)', doc)
        new = [(u, t) for u, t in found if u not in seen]
        if a.verbose:
            print(f"[list] PageIndex={idx}: {len(found)} 条, 新增 {len(new)}")
        if not new:
            break
        page_dates = []
        for u, t in new:
            d = date_of(u)
            page_dates.append(d)
            seen.add(u); items.append({"url": u, "list_title": t, "date": d})
        # 站点列表不是严格按发布时间倒序（首条可能比本页最大日期更旧），
        # 所以不能逐条比较早停；整页最新都早于水位时，才说明已经翻过界。
        page_max = max([d for d in page_dates if d], default=None)
        if (watermark and a.mode == "incremental" and not a.since
                and page_max and page_max < watermark):
            if a.verbose:
                print(f"[list] 本页最新 {page_max} 已早于水位 {watermark}，停止翻页")
            break
        time.sleep(a.delay)
    if a.limit:
        items = items[: a.limit]
    print(f"[list] 本次取到 {len(items)} 首（最新 {items[0]['date'] if items else '—'}）")

    # 2) 判定每首要做什么
    plan = []
    for it in items:
        pid = (re.search(r"/(\d+)\.shtml", it["url"]) or [None, None])[1]
        old = store.get(pid)
        if old is None:
            act = "new"
        elif a.mode == "full":
            act = "refetch"
        elif old.get("schema_version") != SCHEMA_VERSION:
            act = "refresh"          # 解析规则升级过，旧记录要重解析
        elif a.since and (old.get("published_at") or "") >= a.since:
            act = "since"
        else:
            act = "skip"             # 已同步过：不改稿场景下不再发请求
        plan.append((it, pid, act))
    todo = [p for p in plan if p[2] != "skip"]
    print(f"[plan] 需抓取 {len(todo)} 首 · 直接复用 {len(plan) - len(todo)} 首")

    # 3) 抓 + 解析
    poems, failed, added, updated = [], [], 0, 0
    for i, (it, pid, act) in enumerate(plan, 1):
        if act == "skip":
            rec = dict(store[pid]); rec["list_title"] = it["list_title"]
            poems.append(rec); continue
        try:
            doc, _ = fetch(it["url"])
            p = parse_detail(it["url"], doc, scraped_at, author_fallback=a.poet)
            p["list_title"] = it["list_title"]
            if not a.no_raw:
                with open(os.path.join(a.out, "raw", f"{p['id']}.html"), "w", encoding="utf-8") as f:
                    f.write(doc)
            old = store.get(pid)
            if old is None:
                added += 1; state = "新增"
            elif old.get("content_hash") != p["content_hash"]:
                updated += 1; state = "更新"
            else:
                state = "未变"
            poems.append(p)
            if a.verbose:
                secs = f"{len(p['sections'])}节" if p["sections"] else "—"
                tag = (p["preface_label"] or "序") if p["preface"] else "--"
                print(f"  {i:3d}/{len(plan)} [{state}] [{tag}] {p['title_raw']} | 行={p['line_count']} | {secs}")
        except Exception as e:                                  # noqa: BLE001
            failed.append({"url": it["url"], "error": str(e)})
            print(f"  !! 失败 {it['url']} {e}", file=sys.stderr)
        time.sleep(a.delay)

    # 增量模式只抓了新作品，本地其余记录要合并进来，不能被覆盖掉
    if a.mode == "incremental" and store:
        got = {p["id"] for p in poems}
        for pid, rec in store.items():
            if pid not in got:
                poems.append(rec)
        poems.sort(key=lambda p: (p.get("published_at") or ""), reverse=True)

    live = {p["id"] for p in poems}
    vanished = [pid for pid in store if pid not in live]

    report = {
        "mode": a.mode, "scraped_at": scraped_at,
        "listed": len(items), "fetched": len(todo), "reused": len(plan) - len(todo),
        "added": added, "updated": updated, "failed": len(failed),
        "vanished": vanished,
    }
    payload = {
        "source": "中国诗歌网", "poet": a.poet,
        "homepage": list_url(a.poet, 1, a.article_id, a.uid, a.catalog_id),
        "scraped_at": scraped_at, "count": len(poems),
        "sync_state": {"last_published": max([(p.get("published_at") or "")[:10] for p in poems]) if poems else None,
                       "last_sync_at": scraped_at},        # 每次定时/手动同步都会刷新
        "failed": failed, "sync_report": report, "poems": poems,
    }
    with open(jp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    with open(os.path.join(a.out, "poems.jsonl"), "w", encoding="utf-8") as f:
        for p in poems:
            f.write(json.dumps(p, ensure_ascii=False) + "\n")
    with open(os.path.join(a.out, "sync_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(f"\n[done] {len(poems)} 首 -> {jp}")
    print(f"       新增 {added} · 更新 {updated} · 复用 {report['reused']} · 失败 {len(failed)}"
          + (f" · 已消失 {len(vanished)}" if vanished else ""))
    print(f"[stat] 带序 {sum(1 for p in poems if p['preface'])} | "
          f"带注释 {sum(1 for p in poems if p['notes'])} | "
          f"带小节 {sum(1 for p in poems if p.get('sections'))} | "
          f"体裁可判 {sum(1 for p in poems if p['genre'])}")


if __name__ == "__main__":
    main()