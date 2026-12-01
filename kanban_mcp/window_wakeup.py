"""Lightweight cross-platform desktop AI window wakeup module (opt-in, default off).

Supports:
- Windows: Win32 user32 EnumWindows / ShowWindow / SetForegroundWindow + clipboard paste & Enter
- macOS: osascript / AppleScript System Events frontmost activation + pbcopy & Cmd+V + Return
- Linux: wmctrl / xdotool when installed

Robustness guarantee:
Never raises unhandled exceptions or crashes; always returns a structured dict
with `ok: bool`, `fallback: bool`, and human-friendly Simplified Chinese message
so the Web UI can play an audio chime + banner notification whenever OS permissions
or window matching prevent automatic keystroke delivery.
"""

from __future__ import annotations

import logging
import platform
import shutil
import subprocess
from typing import Any, Dict

logger = logging.getLogger(__name__)

DEFAULT_WAKEUP_PROMPT = "查收新任务"


def wake_desktop_window(
    window_keyword: str,
    prompt_text: str = DEFAULT_WAKEUP_PROMPT,
    send_enter: bool = True,
) -> Dict[str, Any]:
    """Attempt to bring a desktop AI window matching `window_keyword` to front and paste `prompt_text`."""
    keyword = (window_keyword or "").strip()
    text = (prompt_text or DEFAULT_WAKEUP_PROMPT).strip()

    if not keyword:
        return {
            "ok": False,
            "fallback": True,
            "reason": "empty_keyword",
            "message": "该角色尚未填写「桌面窗口标题关键字」，请在页面通知横幅查看提醒并手动切换窗口。",
        }

    sys_name = platform.system().lower()
    try:
        if sys_name == "windows":
            return _wake_windows(keyword, text, send_enter=send_enter)
        if sys_name == "darwin":
            return _wake_macos(keyword, text, send_enter=send_enter)
        if sys_name == "linux":
            return _wake_linux(keyword, text, send_enter=send_enter)
        return {
            "ok": False,
            "fallback": True,
            "reason": "unsupported_os",
            "message": f"当前系统 ({sys_name}) 暂不支持自动窗口按键注入，请手动切换到「{keyword}」粘贴“{text}”。",
        }
    except Exception as exc:
        logger.warning("Window wakeup fallback for %r: %s", keyword, exc)
        return {
            "ok": False,
            "fallback": True,
            "reason": "exception",
            "message": f"自动唤醒「{keyword}」窗口受限（{exc}），请手动切换到对应桌面端查收新任务。",
        }


def _wake_windows(keyword: str, text: str, send_enter: bool = True) -> Dict[str, Any]:
    """Activate matching top-level window on Windows via PowerShell + user32 + SendKeys."""
    safe_kw = keyword.replace("'", "''")
    safe_txt = text.replace("'", "''")
    enter_stmt = "[System.Windows.Forms.SendKeys]::SendWait('{ENTER}')" if send_enter else ""

    ps_script = f"""
$ErrorActionPreference = 'Stop'
$kw = '{safe_kw}'
$msg = '{safe_txt}'

$procs = Get-Process | Where-Object {{
    $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -and ($_.MainWindowTitle -like "*$kw*" -or $_.ProcessName -like "*$kw*")
}} | Select-Object -First 1

if (-not $procs) {{
    Write-Output "NOT_FOUND"
    exit 0
}}

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WinActivator {{
    [DllImport("user32.dll")]
    public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")]
    public static extern bool IsIconic(IntPtr hWnd);
}}
"@

Add-Type -AssemblyName System.Windows.Forms
$hwnd = $procs.MainWindowHandle
if ([WinActivator]::IsIconic($hwnd)) {{
    [WinActivator]::ShowWindowAsync($hwnd, 9) | Out-Null
    Start-Sleep -Milliseconds 180
}}
$focused = [WinActivator]::SetForegroundWindow($hwnd)
Set-Clipboard -Value $msg
Start-Sleep -Milliseconds 220
[System.Windows.Forms.SendKeys]::SendWait('^v')
Start-Sleep -Milliseconds 120
{enter_stmt}
Write-Output ("OK:" + $procs.MainWindowTitle)
"""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    ps_bin = shutil.which("powershell") or "powershell.exe"
    proc = subprocess.run(
        [ps_bin, "-NoProfile", "-STA", "-Command", ps_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5.0,
        creationflags=creationflags,
    )
    out = (proc.stdout or "").strip()
    if proc.returncode == 0 and out.startswith("OK:"):
        win_title = out[3:].strip()
        return {
            "ok": True,
            "fallback": False,
            "window_title": win_title,
            "message": f"已唤醒桌面窗口「{win_title}」并自动发送“{text}”！",
        }
    if "NOT_FOUND" in out:
        return {
            "ok": False,
            "fallback": True,
            "reason": "window_not_found",
            "message": f"未找到标题含「{keyword}」的打开窗口，请先打开对应桌面端软件并手动输入“{text}”。",
        }
    return {
        "ok": False,
        "fallback": True,
        "reason": "permission_or_focus",
        "message": f"系统前台窗口焦点受限，已为您准备指令“{text}”，请切换到「{keyword}」窗口粘贴发送。",
    }


def _wake_macos(keyword: str, text: str, send_enter: bool = True) -> Dict[str, Any]:
    """Activate matching app/window on macOS via AppleScript + pbcopy."""
    pbcopy_bin = shutil.which("pbcopy") or "/usr/bin/pbcopy"
    subprocess.run(
        [pbcopy_bin],
        input=text,
        text=True,
        encoding="utf-8",
        timeout=2.0,
        check=False,
    )
    safe_kw = keyword.replace('"', '\\"')
    enter_line = "key code 36" if send_enter else ""
    applescript = f'''
tell application "System Events"
    set matchedProc to first application process whose (background only is false) and (name contains "{safe_kw}" or (exists (windows whose name contains "{safe_kw}")))
    set procName to name of matchedProc
    set frontmost of matchedProc to true
    delay 0.25
    keystroke "v" using command down
    delay 0.1
    {enter_line}
    return "OK:" & procName
end tell
'''
    osa_bin = shutil.which("osascript") or "/usr/bin/osascript"
    proc = subprocess.run(
        [osa_bin, "-e", applescript],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5.0,
    )
    out = (proc.stdout or "").strip()
    if proc.returncode == 0 and out.startswith("OK:"):
        return {
            "ok": True,
            "fallback": False,
            "window_title": out[3:].strip(),
            "message": f"已唤醒 macOS 应用「{out[3:].strip()}」并发送“{text}”！",
        }
    return {
        "ok": False,
        "fallback": True,
        "reason": "macos_accessibility_or_not_found",
        "message": (
            f"未能自动操控「{keyword}」窗口（指令“{text}”已复制到剪贴板）。"
            "若在 macOS 使用自动唤醒，请在「系统设置 → 隐私与安全性 → 辅助功能」授权终端应用。"
        ),
    }


def _wake_linux(keyword: str, text: str, send_enter: bool = True) -> Dict[str, Any]:
    """Activate window on Linux X11 if wmctrl/xdotool are available."""
    xdotool = shutil.which("xdotool")
    if not xdotool:
        return {
            "ok": False,
            "fallback": True,
            "reason": "missing_xdotool",
            "message": f"未检测到 xdotool，请手动切换到「{keyword}」窗口发送“{text}”。",
        }
    proc = subprocess.run(
        [xdotool, "search", "--name", keyword],
        capture_output=True,
        text=True,
        timeout=3.0,
    )
    win_ids = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    if not win_ids:
        return {
            "ok": False,
            "fallback": True,
            "reason": "window_not_found",
            "message": f"未找到标题含「{keyword}」的窗口，请手动切换到对应桌面端软件。",
        }
    wid = win_ids[-1]
    subprocess.run([xdotool, "windowactivate", "--sync", wid, "type", "--clearmodifiers", text], timeout=4.0, check=False)
    if send_enter:
        subprocess.run([xdotool, "key", "--window", wid, "Return"], timeout=2.0, check=False)
    return {
        "ok": True,
        "fallback": False,
        "window_title": keyword,
        "message": f"已唤醒窗口「{keyword}」并发送“{text}”！",
    }
