#!/usr/bin/env bash
# 把项目源码打包成可分发压缩包（不含运行数据、虚拟环境与构建产物）。
#
# 用法：
#   bash pack.sh                 # → dist/shaanxi_unicom_iptv_relay-<tag>-src.tar.gz
#   bash pack.sh -o /tmp/out     # 指定输出目录
#
# 排除：.venv/ data/ dist/ build/ .git/ __pycache__/ *.pyc .env
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(pwd)"

OUT="dist"
while [ $# -gt 0 ]; do
    case "$1" in
        -o|--output) OUT="${2:?缺少输出目录}"; shift 2 ;;
        -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
        *) echo "未知参数：$1（可用 -o/--output DIR）" >&2; exit 2 ;;
    esac
done

VERSION="$(git describe --tags --abbrev=0 2>/dev/null || echo dev)"
NAME="shaanxi_unicom_iptv_relay-${VERSION}-src"
mkdir -p "$OUT"

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
DEST="$STAGE/$NAME"
mkdir -p "$DEST"

# 先用 tar 复制一份干净源码到临时目录（排除列表见文件头）
tar -C "$ROOT" \
    --exclude='./.venv' \
    --exclude='./data' \
    --exclude='./dist' \
    --exclude='./build' \
    --exclude='./.git' \
    --exclude='./.env' \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='*.pyo' \
    --exclude='*.spec' \
    -cf - . | tar -C "$DEST" -xf -

# 运行期数据（SQLite 等）不入包，但保留空 data 目录占位，与 git 仓库一致
mkdir -p "$DEST/data"
: > "$DEST/data/.gitkeep"

ARCHIVE="$OUT/$NAME.tar.gz"
rm -f "$ARCHIVE"
tar -czf "$ARCHIVE" -C "$STAGE" "$NAME"

if command -v sha256sum >/dev/null 2>&1; then
    HASH="$(sha256sum "$ARCHIVE" | cut -d' ' -f1)"
elif command -v shasum >/dev/null 2>&1; then
    HASH="$(shasum -a 256 "$ARCHIVE" | cut -d' ' -f1)"
else
    HASH="(无 sha256 工具)"
fi

echo "==> 压缩包：$ARCHIVE（$(du -h "$ARCHIVE" | cut -f1)）"
echo "==> 文件数：$(tar -tzf "$ARCHIVE" | grep -cv '/$')"
echo "==> SHA256：$HASH"
