#!/bin/bash
# 双击运行：增量更新诗歌库
#   1) 去中国诗歌网拉「新发布的诗」（按发布时间，读到上次同步过的就停）
#   2) 重新生成清单页原型
#   3) 用浏览器打开
# 不需要服务器、不需要联网部署，只用到 macOS 自带的 python3。
set -u
cd "$(dirname "$0")" || exit 1
PAGE="北彬诗歌集.html"

echo "==============================================="
echo " 诗歌库 · 增量更新（只抓新发布的诗）"
echo "==============================================="
echo

if ! command -v python3 >/dev/null 2>&1; then
  echo "✗ 没找到 python3。"
  echo "  在「终端」里执行下面这行装上即可（约 1 分钟）："
  echo "      xcode-select --install"
  echo
  read -n 1 -s -r -p "按任意键关闭…"; exit 1
fi

python3 zgshige_sync.py "$@"
if [ $? -ne 0 ]; then
  echo
  echo "✗ 抓取失败，原型没有重新生成。上面是错误信息。"
  read -n 1 -s -r -p "按任意键关闭…"; exit 1
fi

echo
python3 build_prototype.py
if [ $? -ne 0 ]; then
  echo
  echo "✗ 生成原型失败。"
  read -n 1 -s -r -p "按任意键关闭…"; exit 1
fi

[ "${NO_OPEN:-0}" = "1" ] || open "$PAGE"

echo
echo "✓ 完成：$PAGE 已重新生成。"
[ "${NO_PAUSE:-0}" = "1" ] || read -n 1 -s -r -p "按任意键关闭…"