#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "========================================================"
echo "  Godot 4 多智能体协作控制台 (kanban-mcp 桌面增强版)"
echo "========================================================"

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/3] 正在创建 Python 虚拟环境..."
  python3 -m venv .venv
  source .venv/bin/activate
  echo "[2/3] 正在安装依赖..."
  pip install -e .
else
  source .venv/bin/activate
fi

export KANBAN_BACKEND=sqlite
export KANBAN_WEB_HOST=127.0.0.1
export KANBAN_WEB_PORT=5001

echo "[准备] 正在检查并同步本地 SQLite 数据库迁移..."
kanban-setup --backend sqlite --auto >/dev/null 2>&1 || true

URL="http://127.0.0.1:5001"
echo "[启动] 正在启动控制台并打开浏览器: ${URL}"

(
  sleep 1.5
  if command -v open >/dev/null 2>&1; then
    open "$URL" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" >/dev/null 2>&1 || true
  fi
) &

exec kanban-web --host 127.0.0.1 --port 5001
