@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================================
echo   Godot 4 多智能体协作控制台 (kanban-mcp 桌面增强版)
echo ========================================================

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] 正在创建 Python 虚拟环境...
    python -m venv .venv
    if errorlevel 1 (
        echo [错误] 未检测到 Python 3.10+，请先安装 Python 并勾选 Add to PATH。
        pause
        exit /b 1
    )
    echo [2/3] 正在安装依赖...
    call ".venv\Scripts\activate.bat"
    pip install -e .
) else (
    call ".venv\Scripts\activate.bat"
)

set KANBAN_BACKEND=sqlite
set KANBAN_WEB_HOST=127.0.0.1
set KANBAN_WEB_PORT=5001

echo [准备] 正在检查并同步本地 SQLite 数据库迁移...
".venv\Scripts\kanban-setup.exe" --backend sqlite --auto >nul 2>&1

echo [启动] 正在打开浏览器并启动控制台: http://127.0.0.1:5001
start "" powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Milliseconds 1500; Start-Process 'http://127.0.0.1:5001'"

".venv\Scripts\kanban-web.exe" --host 127.0.0.1 --port 5001
pause
