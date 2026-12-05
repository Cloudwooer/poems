#!/bin/bash
# 双击运行：把本地改动推送到 GitHub（之后会自动部署）
# 需要一次性输入 GitHub 令牌；用完请到 GitHub 删除那枚令牌。
set -u
cd "$(dirname "$0")" || exit 1
REPO="https://github.com/Cloudwooer/poems.git"

echo "==============================================="
echo " 推送诗集到 GitHub"
echo "==============================================="
echo
echo "还没生成令牌？先打开这个页面（浏览器）："
echo "    https://github.com/settings/tokens/new"
echo "    勾选 repo 和 workflow，有效期 7 天，生成后复制 ghp_... 开头的那串"
echo
read -r -s -p "把令牌粘贴到这里（输入不会显示），然后按回车：" TOKEN
echo

if [ -z "${TOKEN:-}" ]; then
  echo "✗ 没有输入令牌，已取消。"
  read -n 1 -s -r -p "按任意键关闭…"; exit 1
fi

# 清掉钥匙串里可能残留的旧令牌，避免再次失败
git config --local --unset credential.helper 2>/dev/null
printf "protocol=https\nhost=github.com\n\n" | git credential-osxkeychain erase 2>/dev/null

echo
echo "正在推送……"
if git push "https://Cloudwooer:${TOKEN}@github.com/Cloudwooer/poems.git" main; then
  echo
  echo "✓ 推送成功！GitHub Actions 会自动重新部署，约 1~2 分钟后生效："
  echo "    https://cloudwooer.github.io/poems/"
  echo
  echo "⚠ 请马上到 https://github.com/settings/tokens 把刚才那枚令牌删掉。"
else
  echo
  echo "✗ 推送失败。常见原因："
  echo "   1) 令牌没勾 repo / workflow，或已过期"
  echo "   2) 令牌复制时多了空格"
  echo "   3) 网络问题，重试一次"
fi

unset TOKEN
echo
read -n 1 -s -r -p "按任意键关闭…"