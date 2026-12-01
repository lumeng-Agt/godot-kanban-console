"""Zero-MCP Universal CLI (`kanban-supervisor`) so ANY AI tool can act as the Console Supervisor.

Works out-of-the-box in DeepSeek Harness (`dsh`), OpenAI Codex, Claude Code, OpenCode,
Cursor, Aider, Kimi, Qwen, Antigravity, or any custom AI harness with shell execution —
no MCP server configuration required.
"""

from __future__ import annotations

import argparse
import http.client
import json
import logging
import os
import sys
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


def _configure_utf8_io() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception as exc:
            logger.debug("Stream reconfigure skipped: %s", exc)


def _try_web_api(
    path: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 3.0,
) -> Optional[Dict[str, Any]]:
    """Forward to live `kanban-web` (default 127.0.0.1:5001) when available so Web UI live logs sync."""
    if os.environ.get("KANBAN_NO_WEB_BRIDGE") == "1":
        return None
    port = int(os.environ.get("KANBAN_WEB_PORT", "5001"))
    host = os.environ.get("KANBAN_WEB_HOST", "127.0.0.1")
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        if payload is None:
            conn.request("GET", path)
        else:
            body = json.dumps(payload).encode("utf-8")
            conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = resp.read()
        if 200 <= resp.status < 300:
            return json.loads(raw.decode("utf-8"))
    except Exception as exc:
        logger.debug("Web API bridge unavailable: %s", exc)
    finally:
        conn.close()
    return None


def _wait_web_run(run_id: int, poll_interval: float = 2.0, max_wait_sec: int = 3600) -> Optional[Dict[str, Any]]:
    """Poll running `kanban-web` until `run_id` reaches a terminal status, avoiding HTTP request timeouts."""
    deadline = time.time() + max_wait_sec
    last_data: Optional[Dict[str, Any]] = None
    while time.time() < deadline:
        res = _try_web_api(f"/api/supervisor/runs?run_id={run_id}", None, timeout=5.0)
        if not res or not res.get("success"):
            break
        last_data = res
        run = res.get("run") or {}
        if run.get("status") in ("completed", "failed", "stopped"):
            return res
        time.sleep(poll_interval)
    return last_data


def _get_local_db():
    os.environ.setdefault("KANBAN_BACKEND", "sqlite")
    from kanban_mcp.core import KanbanDB
    from kanban_mcp.setup import auto_migrate

    db = KanbanDB()
    try:
        auto_migrate(db._backend)
    except Exception as exc:
        logger.debug("CLI auto_migrate warning: %s", exc)
    return db


def cmd_status(_args: argparse.Namespace) -> int:
    bridged = _try_web_api("/api/godot/state", None)
    if bridged and bridged.get("success"):
        roles_compact = [
            {
                "id": r["id"],
                "title_zh": r["title_zh"],
                "bound_status": r["bound_status"],
                "bound_status_zh": r["bound_status_zh"],
                "desktop_app": r["desktop_app"],
                "model_note": r["model_note"],
                "exclusive_godot_mcp": r["exclusive_godot_mcp"],
            }
            for r in (bridged.get("roles") or [])
            if r.get("bound_status")
        ]
        out = {
            "success": True,
            "web_online": True,
            "config": bridged.get("config"),
            "project_info": bridged.get("project_info"),
            "headless_runners": bridged.get("headless_runners"),
            "active_column_roles": roles_compact,
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    from kanban_mcp.godot_console import detect_godot_project, load_console_config, scan_godot_roles
    from kanban_mcp.supervisor import detect_headless_runners

    cfg = load_console_config()
    roles = scan_godot_roles()
    out = {
        "success": True,
        "web_online": False,
        "config": cfg,
        "project_info": detect_godot_project(cfg.get("godot_project_dir", "")),
        "headless_runners": detect_headless_runners(),
        "active_column_roles": [
            {
                "id": r["id"],
                "title_zh": r["title_zh"],
                "bound_status": r["bound_status"],
                "bound_status_zh": r["bound_status_zh"],
                "desktop_app": r["desktop_app"],
                "model_note": r["model_note"],
                "exclusive_godot_mcp": r["exclusive_godot_mcp"],
            }
            for r in roles
            if r.get("bound_status")
        ],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_dispatch(args: argparse.Namespace) -> int:
    if os.environ.get("KANBAN_SUPERVISOR_SUBTASK") == "1":
        err = {
            "success": False,
            "error": "当前进程处于总控派发的子任务环境（KANBAN_SUPERVISOR_SUBTASK=1），禁止递归调用 dispatch。",
        }
        print(json.dumps(err, ensure_ascii=False, indent=2))
        return 1

    payload = {
        "requirement": args.requirement,
        "title": args.title or "",
        "project_dir": args.project_dir or "",
        "start_stage": args.start_stage or "todo",
        "initial_decision": args.decision or "",
        "supervisor_app": args.supervisor_app or "",
        "supervisor_model": args.supervisor_model or "",
        "use_configured_supervisor": bool(args.use_configured_supervisor),
        "wait": False,
    }

    bridged = _try_web_api("/api/supervisor/dispatch", payload, timeout=5.0)
    if bridged and bridged.get("success"):
        run_id = int(bridged["run_id"])
        if args.wait:
            final_res = _wait_web_run(run_id)
            if final_res and final_res.get("run"):
                bridged["run"] = final_res["run"]
                bridged["item_id"] = final_res["run"].get("item_id") or bridged.get("item_id")
                bridged["item_ids"] = final_res["run"].get("created_item_ids") or bridged.get("item_ids", [])
                print(json.dumps(bridged, ensure_ascii=False, indent=2))
                return 0 if final_res["run"].get("status") == "completed" else 1
        print(json.dumps(bridged, ensure_ascii=False, indent=2))
        return 0

    from kanban_mcp.supervisor import SUPERVISOR

    db = _get_local_db()
    try:
        res = SUPERVISOR.dispatch_requirement(
            db=db,
            requirement=args.requirement,
            title=args.title or "",
            project_dir=args.project_dir or "",
            start_stage=args.start_stage or "todo",
            initial_decision=args.decision or "",
            supervisor_app=args.supervisor_app or "",
            supervisor_model=args.supervisor_model or "",
            use_configured_supervisor=bool(args.use_configured_supervisor),
            wait=bool(args.wait),
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if not res.get("success"):
            return 1
        if args.wait and (res.get("run") or {}).get("status") != "completed":
            return 1
        return 0
    finally:
        db._backend.close()


def cmd_card(args: argparse.Namespace) -> int:
    auto_pipe = not args.single_stage
    payload = {
        "item_id": int(args.item_id),
        "auto_pipeline": auto_pipe,
        "wait": False,
    }
    bridged = _try_web_api("/api/supervisor/dispatch", payload, timeout=5.0)
    if bridged and bridged.get("success"):
        run_id = int(bridged["run_id"])
        if args.wait:
            final_res = _wait_web_run(run_id)
            if final_res and final_res.get("run"):
                bridged["run"] = final_res["run"]
        print(json.dumps(bridged, ensure_ascii=False, indent=2))
        return 0

    from kanban_mcp.supervisor import SUPERVISOR

    db = _get_local_db()
    try:
        res = SUPERVISOR.start_card_pipeline(
            db=db,
            item_id=int(args.item_id),
            auto_pipeline=auto_pipe,
            wait=bool(args.wait),
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("success") else 1
    finally:
        db._backend.close()


def cmd_runs(args: argparse.Namespace) -> int:
    q = f"?run_id={args.run_id or 0}&item_id={args.item_id or 0}"
    bridged = _try_web_api(f"/api/supervisor/runs{q}", None)
    if bridged is not None:
        print(json.dumps(bridged, ensure_ascii=False, indent=2))
        return 0 if bridged.get("success") else 1

    from kanban_mcp.supervisor import SUPERVISOR

    if args.run_id:
        run = SUPERVISOR.get_run(args.run_id)
        out = {"success": bool(run), "run": run}
    else:
        out = {"success": True, "runs": SUPERVISOR.list_runs(limit=15, item_id=args.item_id or None)}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("success") else 1


def cmd_stop(args: argparse.Namespace) -> int:
    bridged = _try_web_api("/api/supervisor/stop", {"run_id": int(args.run_id)})
    if bridged is not None:
        print(json.dumps(bridged, ensure_ascii=False, indent=2))
        return 0 if bridged.get("success") else 1

    from kanban_mcp.supervisor import SUPERVISOR

    res = SUPERVISOR.stop_run(int(args.run_id))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("success") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kanban-supervisor",
        description="Godot 多智能体看板通用总控命令行（免 MCP，支持 Codex / DeepSeek Harness / Claude / 任意 AI 工具接管看板）",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_status = sub.add_parser("status", help="查看看板项目、各列绑定的 AI 工具与本机可用后台引擎")
    p_status.set_defaults(func=cmd_status)

    p_disp = sub.add_parser("dispatch", help="创建任务卡片并按看板绑定的 AI 工具静默跑完设计->开发->审查")
    p_disp.add_argument("requirement", help="完整需求描述（简体中文）")
    p_disp.add_argument("--title", default="", help="可选：简明卡片标题")
    p_disp.add_argument("--project-dir", default="", help="可选：Godot 项目路径（默认读取控制台当前绑定项目）")
    p_disp.add_argument("--start-stage", default="todo", choices=["todo", "in_progress", "review"], help="起始看板列（若总控已完成设计可传 in_progress）")
    p_disp.add_argument("--decision", default="", help="可选：总控预先制定的架构方案摘要")
    p_disp.add_argument("--supervisor-app", default="", help="可选：额外指定由某 AI 工具（如 Codex / DeepSeek Harness / 自定义命令）先做自动拆卡")
    p_disp.add_argument("--supervisor-model", default="", help="可选：拆卡总控模型参数")
    p_disp.add_argument("--use-configured-supervisor", action="store_true", help="使用网页控制台保存的默认总控 AI 先拆卡")
    p_disp.add_argument("--wait", action="store_true", help="阻塞等待直到全流程完成并输出最终验收结果")
    p_disp.set_defaults(func=cmd_dispatch)

    p_card = sub.add_parser("card", help="对已有看板卡片启动后台多工具自动流转")
    p_card.add_argument("item_id", type=int, help="看板卡片 ID")
    p_card.add_argument("--single-stage", action="store_true", help="仅执行当前所在列的一步角色，不跨列连续跑完")
    p_card.add_argument("--wait", action="store_true", help="等待执行完成")
    p_card.set_defaults(func=cmd_card)

    p_runs = sub.add_parser("runs", help="查看后台流水线实时状态与执行日志")
    p_runs.add_argument("--run-id", type=int, default=0, help="指定运行 ID")
    p_runs.add_argument("--item-id", type=int, default=0, help="按卡片 ID 筛选")
    p_runs.set_defaults(func=cmd_runs)

    p_stop = sub.add_parser("stop", help="停止指定的后台流水线任务")
    p_stop.add_argument("run_id", type=int, help="要停止的运行 ID")
    p_stop.set_defaults(func=cmd_stop)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    _configure_utf8_io()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
