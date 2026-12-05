#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 poems/poems.json 注入原型模板，生成自包含 HTML 原型。"""
import json, os, re, html as H, sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "poems", "poems.json")
OUT = os.path.join(HERE, "北彬诗歌集.html")
INDEX = os.path.join(HERE, "index.html")   # 静态托管（GitHub Pages 等）根路径用

def block(raw, cls):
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

NODE_MAP = [("signatureDiv", "序 / 题记节点"), ("mwebfont", "正文节点"), ("noteBox", "注释节点")]

def snippet(pid):
    """取原始页面里的三个节点，作为"原文对照"用"""
    p = os.path.join(HERE, "poems", "raw", f"{pid}.html")
    if not os.path.exists(p):
        return []
    raw = open(p, encoding="utf-8", errors="ignore").read()
    out = []
    for cls, label in NODE_MAP:
        b = block(raw, cls)
        if b is None:
            continue
        h = '<div class="' + cls + '">' + b + "</div>"
        h = re.sub(r"<br\s*/?>", "<br>\n", h, flags=re.I)
        h = re.sub(r"[ \t]+", " ", h).strip()
        out.append({"node": cls, "label": label, "html": h[:900]})
    return out

def _short_rhyme(sec):
    """'秋行鹧鸪山●平水●四支' -> '平水●四支'（去掉已作为标题的部分）"""
    r = sec.get("rhyme") or ""
    t = (sec.get("title") or "").strip()
    if r and t and r.startswith(t):
        r = r[len(t):].lstrip("●")
    return r or None


def main():
    data = json.load(open(SRC, encoding="utf-8"))
    rows = []
    for p in data["poems"]:
        rows.append({
            "id": p["id"], "url": p["url"], "title": p["title"], "title_raw": p["title_raw"],
            "segs": p["title_segments"], "sub": p["subtitle"],
            "form": p["form"] or p["form_inferred"], "rhyme": (p["rhyme_system"] or "") + ("·" + p["rhyme_bu"] if p["rhyme_bu"] else ""),
            "seq": p["sequence_count"],
            # 「近体/古体」是按句长推断的旧体诗，归并到旧体诗，避免分类里漏掉
            "genre": ("旧体诗" if (p["genre"] or "") in ("旧体诗", "近体/古体") else (p["genre"] or None)),
            "preface": p["preface"], "preface_label": p["preface_label"], "preface_pos": p["preface_position"],
            "notes": p["notes"], "body": p["body"], "stanzas": p["stanzas"],
            "lines": p["line_count"], "date": (p["published_at"] or "")[:16].replace("T", " "),
            "views": p["views"] if p["views"] is not None else 0,
            "column": p["column"], "raw": snippet(p["id"]),
            "sections": [
                dict(sec, rhyme_short=_short_rhyme(sec)) for sec in (p.get("sections") or [])
            ],
            "sec_conf": p.get("sections_confidence"),
            "schema_v": p.get("schema_version"),
        })
    stats = {
        "total": len(rows),
        "preface": sum(1 for r in rows if r["preface"]),
        "notes": sum(1 for r in rows if r["notes"]),
        "series": sum(1 for r in rows if r["seq"]),
        "gu": sum(1 for r in rows if (r["genre"] or "") == "旧体诗"),
        "xd": sum(1 for r in rows if (r["genre"] or "") == "现代诗"),
        "rhyme": sum(1 for r in rows if r["rhyme"]),
        "form": sum(1 for r in rows if r["form"]),
        "pre_before": sum(1 for r in rows if r["preface"] and r["preface_pos"] != "after"),
        "pre_after": sum(1 for r in rows if r["preface"] and r["preface_pos"] == "after"),
        "no_genre": sum(1 for r in rows if not r["genre"]),
        "sections": sum(1 for r in rows if r["sections"]),
        "sec_declared": sum(1 for r in rows if r["sec_conf"] == "declared"),
        "sec_heading": sum(1 for r in rows if r["sec_conf"] == "heading"),
        "synced": (data["scraped_at"] or "").replace("T", " ")[:16],
        "lastPublished": (data.get("sync_state") or {}).get("last_published"),
        "report": data.get("sync_report") or {},
        "poet": data["poet"],
    }
    tpl = open(os.path.join(HERE, "tpl.html"), encoding="utf-8").read()
    out = (tpl.replace("/*__POEMS__*/[]", json.dumps(rows, ensure_ascii=False))
              .replace("/*__STATS__*/{}", json.dumps(stats, ensure_ascii=False)))
    open(OUT, "w", encoding="utf-8").write(out)
    # 托管平台上直接访问根路径就是它，链接更好发
    open(INDEX, "w", encoding="utf-8").write(out)
    print(f"built {OUT}  rows={len(rows)}  stats={stats}")

if __name__ == "__main__":
    main()