"""GodotPrompter integration, role-to-column binding, kickoff prompt generator,
MCP config snippet builder, and wakeup event queue for Kanban MCP Console."""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

logger = logging.getLogger(__name__)
GODOT_PROMPTER_REPO = "https://github.com/jame581/GodotPrompter.git"
GODOT_PROMPTER_TRIGGER_RULE = (
    "Invoke the matching godot-prompter:* skill before building a new Godot system; "
    "to change or extend an existing one, follow the project's code."
)

IS_WINDOWS = platform.system().lower() == "windows"

STATUS_LABELS_ZH: Dict[str, str] = {
    "": "不绑定状态列",
    "backlog": "待规划池 (backlog)",
    "todo": "待设计 / 待办 (todo)",
    "in_progress": "开发中 (in_progress)",
    "review": "待审查 (review)",
    "done": "已完成 (done)",
    "closed": "已归档 (closed)",
}

# Localized friendly names & default Kanban column bindings for GodotPrompter's 9 specialist roles
GODOT_ROLE_PRESETS: Dict[str, Dict[str, Any]] = {
    "godot-game-architect": {
        "title_zh": "游戏系统架构师",
        "summary_zh": "负责拆解功能需求、设计场景树层级、信号拓扑与架构选型，产出设计决策并推进卡片至开发列。",
        "default_status": "todo",
        "default_app": "Antigravity",
        "default_window": "Antigravity",
        "default_mcp": False,
    },
    "godot-game-dev": {
        "title_zh": "核心玩法开发工程师",
        "summary_zh": "基于架构方案与领域技能实现 GDScript / C# 核心逻辑与场景节点修改，完成后推进至审查列。",
        "default_status": "in_progress",
        "default_app": "Codex",
        "default_window": "Codex",
        "default_mcp": True,
    },
    "godot-code-reviewer": {
        "title_zh": "代码质量审查员",
        "summary_zh": "对照 Godot 4 最佳实践清单检查节点生命周期、信号解耦、性能与常见陷阱，通过后移入已完成。",
        "default_status": "review",
        "default_app": "Claude",
        "default_window": "Claude",
        "default_mcp": False,
    },
    "godot-ui-designer": {
        "title_zh": "界面与交互设计师",
        "summary_zh": "专注 Control 容器树布局、响应式分辨率适配、Theme 样式主题与多语言本地化界面。",
        "default_status": "",
        "default_app": "Antigravity",
        "default_window": "Antigravity",
        "default_mcp": False,
    },
    "godot-animator": {
        "title_zh": "动画与骨骼专家",
        "summary_zh": "设计 AnimationPlayer / AnimationTree 混合树、状态机、骨骼重定向及 3D IK 逆向运动学。",
        "default_status": "",
        "default_app": "",
        "default_window": "",
        "default_mcp": False,
    },
    "godot-shader-author": {
        "title_zh": "着色器与视效专家",
        "summary_zh": "编写 2D / 3D 着色器、粒子特效、屏幕后处理及 Compositor 自定义渲染管线效果。",
        "default_status": "",
        "default_app": "",
        "default_window": "",
        "default_mcp": False,
    },
    "godot-csharp-engineer": {
        "title_zh": "C# / .NET 专项工程师",
        "summary_zh": "专注 GodotSharp (.NET) 强类型架构、[Signal] 事件委托、零 GC 分配优化与跨语言互操作。",
        "default_status": "",
        "default_app": "",
        "default_window": "",
        "default_mcp": False,
    },
    "godot-performance-profiler": {
        "title_zh": "性能诊断与优化师",
        "summary_zh": "分析掉帧、卡顿、Draw Call 峰值、物理耗时与内存占用，给出可落地的性能优化方案。",
        "default_status": "",
        "default_app": "",
        "default_window": "",
        "default_mcp": False,
    },
    "godot-tools-engineer": {
        "title_zh": "编辑器插件工程师",
        "summary_zh": "开发 EditorPlugin 扩展插件、自定义检视器面板、Gizmo 辅助手柄与 @tool 工具脚本。",
        "default_status": "",
        "default_app": "",
        "default_window": "",
        "default_mcp": False,
    },
}

_PRIORITY_ORDER = list(GODOT_ROLE_PRESETS.keys())

# Thread-safe in-memory notification ring buffer for Web UI banner + sound alerts
_NOTIFICATIONS_LOCK = threading.Lock()
_NOTIFICATIONS: List[Dict[str, Any]] = []
_NOTIFICATION_SEQ = 0


def push_notification(event: Dict[str, Any]) -> Dict[str, Any]:
    """Push a status-transition / wakeup notification for Web UI banner polling."""
    global _NOTIFICATION_SEQ
    with _NOTIFICATIONS_LOCK:
        _NOTIFICATION_SEQ += 1
        record = {
            "seq": _NOTIFICATION_SEQ,
            "ts": time.strftime("%H:%M:%S"),
            **event,
        }
        _NOTIFICATIONS.append(record)
        if len(_NOTIFICATIONS) > 100:
            del _NOTIFICATIONS[:-60]
        return record


def get_notifications_since(after_seq: int = 0) -> Tuple[int, List[Dict[str, Any]]]:
    with _NOTIFICATIONS_LOCK:
        items = [n for n in _NOTIFICATIONS if n["seq"] > after_seq]
        return _NOTIFICATION_SEQ, items


def get_godot_prompter_home() -> Path:
    override = os.environ.get("GODOT_PROMPTER_HOME")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".godot-prompter"


def get_console_config_path() -> Path:
    override = os.environ.get("KANBAN_GODOT_CONFIG_PATH")
    if override:
        return Path(override).expanduser()
    from kanban_mcp.core import get_config_dir
    cfg_dir = get_config_dir()
    cfg_dir.mkdir(parents=True, exist_ok=True)
    return cfg_dir / "godot_console_config.json"


def _default_config() -> Dict[str, Any]:
    return {
        "godot_project_dir": "",
        "godot_version": "4.4",
        "auto_wakeup_enabled": False,  # Strictly disabled by default
        "exclusive_mcp_role": "godot-game-dev",
        "supervisor_app": "",  # "" = direct column pipeline, or "Codex" / "DeepSeek Harness" / "Claude" / any custom CLI
        "supervisor_model": "",
        "roles": {},
    }


def load_console_config() -> Dict[str, Any]:
    cfg_path = get_console_config_path()
    base = _default_config()
    if cfg_path.exists():
        try:
            saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                base.update(saved)
        except Exception as exc:
            logger.debug("Load console config fallback: %s", exc)
    return base


def save_console_config(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Persist console settings while enforcing at most 1 exclusive Godot MCP role."""
    cfg = load_console_config()

    if "godot_project_dir" in payload:
        raw_dir = str(payload.get("godot_project_dir") or "").strip().strip('"').strip("'")
        cfg["godot_project_dir"] = raw_dir
        det = detect_godot_project(raw_dir)
        if det.get("detected_version"):
            cfg["godot_version"] = det["detected_version"]

    if "godot_version" in payload and payload.get("godot_version"):
        cfg["godot_version"] = str(payload["godot_version"]).strip()

    if "auto_wakeup_enabled" in payload:
        cfg["auto_wakeup_enabled"] = bool(payload["auto_wakeup_enabled"])

    if "supervisor_app" in payload:
        cfg["supervisor_app"] = str(payload.get("supervisor_app") or "").strip()

    if "supervisor_model" in payload:
        cfg["supervisor_model"] = str(payload.get("supervisor_model") or "").strip()

    roles_in = payload.get("roles")
    exclusive_winner: Optional[str] = None
    if "exclusive_mcp_role" in payload:
        val = str(payload.get("exclusive_mcp_role") or "").strip()
        exclusive_winner = val or None
    else:
        exclusive_winner = cfg.get("exclusive_mcp_role")

    if isinstance(roles_in, list):
        roles_map: Dict[str, Dict[str, Any]] = {}
        explicit_checked: Optional[str] = None
        for entry in roles_in:
            if not isinstance(entry, dict):
                continue
            rid = str(entry.get("id") or "").strip()
            if not rid:
                continue
            is_ex = bool(entry.get("exclusive_godot_mcp", False))
            if is_ex and explicit_checked is None:
                explicit_checked = rid
            roles_map[rid] = {
                "bound_status": str(entry.get("bound_status") or "").strip(),
                "desktop_app": str(entry.get("desktop_app") or "").strip(),
                "model_note": str(entry.get("model_note") or "").strip(),
                "window_keyword": str(entry.get("window_keyword") or "").strip(),
                "exclusive_godot_mcp": False,  # normalized below
            }
        if "exclusive_mcp_role" not in payload:
            exclusive_winner = explicit_checked
        if exclusive_winner and exclusive_winner in roles_map:
            roles_map[exclusive_winner]["exclusive_godot_mcp"] = True
        else:
            exclusive_winner = None
        cfg["roles"] = roles_map
    elif isinstance(roles_in, dict):
        roles_map = {}
        explicit_checked = None
        for rid, entry in roles_in.items():
            if not isinstance(entry, dict):
                continue
            if entry.get("exclusive_godot_mcp") and explicit_checked is None:
                explicit_checked = rid
            roles_map[rid] = {
                "bound_status": str(entry.get("bound_status") or "").strip(),
                "desktop_app": str(entry.get("desktop_app") or "").strip(),
                "model_note": str(entry.get("model_note") or "").strip(),
                "window_keyword": str(entry.get("window_keyword") or "").strip(),
                "exclusive_godot_mcp": False,
            }
        if "exclusive_mcp_role" not in payload:
            exclusive_winner = explicit_checked
        if exclusive_winner and exclusive_winner in roles_map:
            roles_map[exclusive_winner]["exclusive_godot_mcp"] = True
        else:
            exclusive_winner = None
        cfg["roles"] = roles_map

    cfg["exclusive_mcp_role"] = exclusive_winner
    cfg_path = get_console_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


def detect_godot_project(project_dir_str: str) -> Dict[str, Any]:
    raw = (project_dir_str or "").strip().strip('"').strip("'")
    if not raw:
        return {
            "valid": False,
            "has_project_godot": False,
            "detected_version": None,
            "project_name": None,
            "message": "尚未填写 Godot 4 项目目录",
        }
    p = Path(raw).expanduser()
    if not p.exists() or not p.is_dir():
        return {
            "valid": False,
            "has_project_godot": False,
            "detected_version": None,
            "project_name": None,
            "message": "目录不存在，请检查路径或通过浏览按钮选择",
        }
    proj_file = p / "project.godot"
    if not proj_file.exists():
        return {
            "valid": True,
            "has_project_godot": False,
            "detected_version": None,
            "project_name": p.name,
            "message": "目录有效（未检测到 project.godot，仍可挂载技能库与看板项目）",
        }

    detected_ver = None
    proj_name = p.name
    try:
        txt = proj_file.read_text(encoding="utf-8", errors="ignore")
        m_ver = re.search(r'config/features=PackedStringArray\(([^)]+)\)', txt)
        if m_ver:
            v = re.search(r'"(4\.\d+)"', m_ver.group(1))
            if v:
                detected_ver = v.group(1)
        m_name = re.search(r'config/name="([^"]+)"', txt)
        if m_name:
            proj_name = m_name.group(1)
    except Exception as exc:
        logger.debug("Parse project.godot metadata skipped: %s", exc)

    skills_linked = (p / ".agents" / "skills" / "godot-prompter").exists()
    return {
        "valid": True,
        "has_project_godot": True,
        "detected_version": detected_ver,
        "project_name": proj_name,
        "skills_linked": skills_linked,
        "message": f"已识别 Godot 项目《{proj_name}》" + (f"（Godot {detected_ver}）" if detected_ver else ""),
    }


def _split_frontmatter(md_text: str) -> Tuple[Dict[str, Any], str]:
    txt = md_text.lstrip("\ufeff")
    if not txt.startswith("---"):
        return {}, txt.strip()
    parts = txt.split("---", 2)
    if len(parts) < 3:
        return {}, txt.strip()
    try:
        meta = yaml.safe_load(parts[1]) or {}
        if not isinstance(meta, dict):
            meta = {}
    except Exception:
        meta = {}
    return meta, parts[2].strip()


def _link_or_copy_skills(skills_src: Path, skills_dst: Path) -> Tuple[bool, str]:
    """Link `~/.godot-prompter/skills` to `<godot-project>/.agents/skills/godot-prompter`.

    Fallback chain on Windows without symlink privileges:
    1. os.symlink
    2. Windows directory junction (`mklink /J`)
    3. Full directory copy (`shutil.copytree`)
    """
    skills_dst.parent.mkdir(parents=True, exist_ok=True)

    cmd_bin = shutil.which("cmd") or "cmd.exe"
    if skills_dst.exists() or skills_dst.is_symlink():
        try:
            if skills_dst.resolve() == skills_src.resolve():
                return True, "项目内 .agents/skills/godot-prompter 软链已就绪"
        except Exception as exc:
            logger.debug("Resolve existing skills link: %s", exc)
        # Clean up existing link/junction/dir before re-linking
        try:
            if skills_dst.is_symlink():
                skills_dst.unlink()
            elif IS_WINDOWS and skills_dst.is_dir():
                subprocess.run(
                    [cmd_bin, "/c", "rmdir", str(skills_dst)],
                    capture_output=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if skills_dst.exists():
                    shutil.rmtree(skills_dst, ignore_errors=True)
            elif skills_dst.is_dir():
                shutil.rmtree(skills_dst, ignore_errors=True)
            else:
                skills_dst.unlink(missing_ok=True)
        except Exception as exc:
            logger.debug("Clean existing skills dir: %s", exc)

    # 1. Try native symlink
    try:
        os.symlink(str(skills_src), str(skills_dst), target_is_directory=True)
        return True, "已软链至项目 .agents/skills/godot-prompter"
    except OSError:
        pass

    # 2. Windows directory junction (works without Admin / Developer Mode)
    if IS_WINDOWS:
        proc = subprocess.run(
            [cmd_bin, "/c", "mklink", "/J", str(skills_dst), str(skills_src)],
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0 and skills_dst.exists():
            return True, "已通过目录联接挂载至项目 .agents/skills/godot-prompter"

    # 3. Copy fallback
    try:
        shutil.copytree(skills_src, skills_dst, dirs_exist_ok=True)
        return True, "已复制技能库至项目 .agents/skills/godot-prompter"
    except Exception as exc:
        return False, f"挂载技能目录失败：{exc}"


def get_supervisor_cli_command() -> str:
    """Resolve absolute command for the zero-MCP `kanban-supervisor` CLI."""
    exe_dir = Path(sys.executable).resolve().parent
    script_name = "kanban-supervisor.exe" if IS_WINDOWS else "kanban-supervisor"
    cand = exe_dir / script_name
    if cand.exists():
        return str(cand)
    found = shutil.which("kanban-supervisor")
    if found:
        return found
    return f'"{Path(sys.executable).resolve()}" -m kanban_mcp.supervisor_cli'


def build_universal_supervisor_prompt(
    project_dir: str = "",
    godot_version: str = "4.4",
    supervisor_cli_cmd: str = "",
) -> str:
    """Build a 100% tool-agnostic Supervisor instruction usable in ANY AI tool (Codex, DeepSeek Harness, Claude, Cursor, Antigravity, Kimi, OpenCode, etc.)."""
    cfg = load_console_config()
    proj = (project_dir or cfg.get("godot_project_dir") or "<你的Godot项目路径>").strip()
    ver = (godot_version or cfg.get("godot_version") or "4.4").strip()
    cli_cmd = supervisor_cli_cmd or get_supervisor_cli_command()
    cli_quoted = f'"{cli_cmd}"' if (" " in cli_cmd and not cli_cmd.startswith('"')) else cli_cmd

    return f"""# Godot {ver} 多智能体看板 — 通用总控 AI（Supervisor）接管规范

> **适用范围（零工具绑定）**：无论你当前是 **Codex**、**DeepSeek Harness (`dsh`)**、**Claude Code**、**Cursor**、**OpenCode**、**Antigravity** 还是任何其他 AI 工具，只要人类用户直接向你提出 Godot 游戏功能需求、重构或 Bug 修复指令，你即担任 **总控 AI（Supervisor）**。
> **防递归保护**：若环境变量 `KANBAN_SUPERVISOR_SUBTASK=1`，或收到的指令以 `# 总控派发任务单` 开头，说明你是被总控在后台唤起的单阶段执行角色，请只完成当前阶段任务，**严禁**再次触发总控派单！

## 一、双通道接管方式（任选其一，无需前置配置即可工作）

- **方式 A（命令行直连 — 通杀 DeepSeek Harness / Codex / 任意支持终端命令的 AI 工具，免配 MCP）**：
  1. 查看看板各列绑定的角色与 AI 工具：
     `{cli_quoted} status`
  2. 一键创建任务卡并静默调动看板里配好的各个 AI 工具跑完「架构设计 (`todo`) → 核心开发 (`in_progress`) → 质量审查 (`review`) → 已完成 (`done`)」全流程：
     `{cli_quoted} dispatch "<完整需求描述>" --title "<简明卡片标题>" --project-dir "{proj}" --wait`
     *(若任务耗时较长，可去掉 `--wait` 立即拿到 `run_id`，再用 `{cli_quoted} runs --run-id <run_id>` 轮询进度)*

- **方式 B（MCP 工具直连 — 若当前环境已挂载 `kanban` MCP）**：
  1. 调用 `get_godot_console_roles()` 读取各状态列绑定的软件；
  2. 调用 `dispatch_requirement_pipeline(requirement="...", title="...", start_stage="todo", wait=False)` 启动后台流水线；
  3. 调用 `get_supervisor_runs(run_id=...)` 跟踪直到 `completed`。

## 二、智能协作与拆卡准则（A+1 静默一条龙模式）

1. **自我角色协同**：先查看 `todo`（架构设计列）绑定的软件。如果 `todo` 列绑定的恰好就是**你当前所在的 AI 工具**（或者你想作为总控亲自把控架构），
   请先结合 `{proj}/.agents/skills/godot-prompter` 制定节点树、信号连接与改动文件方案，然后用 `--start-stage in_progress --decision "<你的架构方案>"`
   （或 MCP `start_stage="in_progress", initial_decision="..."`）把编码与审查交给后台工具自动跑完；否则直接从 `todo` 全流程派发。
2. **大需求无冲突拆卡**：如果用户提的是包含多个独立子系统的大需求，请拆成 2～3 张互不争抢同一个 `.tscn` 场景文件的任务卡依次派发。
3. **最终中文验收汇报**：全部卡片流转至 `done` 后，用简体中文向用户汇报：创建了哪些卡片、分别调动了看板上哪些 AI 工具完成了设计/开发/审查、修改了哪些文件、如何在 Godot 中运行验收。
"""


def sync_global_supervisor_skills(project_dir: str = "", godot_version: str = "4.4") -> List[str]:
    """Sync universal `godot-kanban-supervisor` SKILL.md to local AI tools (~/.dsh, ~/.codex, ~/.claude, ~/.gemini) when present."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return []

    prompt_body = build_universal_supervisor_prompt(project_dir=project_dir, godot_version=godot_version)
    skill_md = (
        "---\n"
        "name: godot-kanban-supervisor\n"
        "description: 通用 Godot 多智能体看板总控技能（支持 Codex、DeepSeek Harness/dsh、Claude、Antigravity 等任意 AI 工具自动拆卡并静默调度看板已绑定的 AI 工具完成开发与审查）\n"
        "---\n\n"
        + prompt_body
    )

    synced: List[str] = []
    home = Path.home()
    candidate_roots = [
        home / ".dsh" / "skills",
        home / ".codex" / "skills",
        home / ".claude" / "skills",
        home / ".gemini" / "config" / "skills",
    ]
    for root in candidate_roots:
        if root.parent.exists():
            try:
                target = root / "godot-kanban-supervisor" / "SKILL.md"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(skill_md, encoding="utf-8")
                synced.append(str(target))
            except Exception as exc:
                logger.debug("Sync global skill skipped for %s: %s", root, exc)
    return synced


def _upsert_project_agent_docs(project_dir: Path, godot_version: str) -> None:
    """Incrementally ensure AGENTS.md, CLAUDE.md, GEMINI.md, and .agents skills/rules have GodotPrompter + tool-agnostic Supervisor specs."""
    gp_block = (
        f"## GodotPrompter\n\n"
        f"- **Target Godot Version:** Godot {godot_version}\n"
        f"- **Skill Routing Rule:** {GODOT_PROMPTER_TRIGGER_RULE}\n"
        f"- **Workspace Skills Path:** `.agents/skills/godot-prompter`\n"
    )
    cli_cmd = get_supervisor_cli_command()
    cli_quoted = f'"{cli_cmd}"' if (" " in cli_cmd and not cli_cmd.startswith('"')) else cli_cmd
    sup_block = (
        f"## Multi-Agent Kanban Supervisor (All AI Tools)\n\n"
        f"- **Tool-Agnostic Supervisor:** Any AI tool opened directly by the user in this project "
        f"(`Codex`, `DeepSeek Harness / dsh`, `Claude Code`, `Cursor`, `OpenCode`, `Antigravity`, etc.) "
        f"can act as the **Supervisor (总控 AI)**.\n"
        f"- **Subtask Recursion Guard:** If `KANBAN_SUPERVISOR_SUBTASK=1` is set in the environment "
        f"or your prompt starts with `# 总控派发任务单`, you are executing a single assigned Kanban stage — "
        f"complete ONLY that stage and NEVER invoke supervisor dispatch again.\n"
        f"- **Zero-MCP CLI Dispatch (works in every AI tool):**\n"
        f"  - Inspect bound roles & tools: `{cli_quoted} status`\n"
        f"  - Dispatch requirement end-to-end (`todo -> in_progress -> review -> done`): "
        f"`{cli_quoted} dispatch \"<需求描述>\" --title \"<标题>\" --project-dir \"{project_dir}\" --wait`\n"
        f"- **MCP Dispatch (if `kanban` MCP is loaded):** Call `get_godot_console_roles()` "
        f"and `dispatch_requirement_pipeline(...)`.\n"
        f"- **Full Specification:** `.agents/skills/godot-kanban-supervisor/SKILL.md`\n"
    )

    gp_pattern = re.compile(r"^##\s+GodotPrompter\b.*?(?=^##\s+|\Z)", re.MULTILINE | re.DOTALL)
    sup_pattern = re.compile(r"^##\s+Multi-Agent Kanban Supervisor\b.*?(?=^##\s+|\Z)", re.MULTILINE | re.DOTALL)

    for fname in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        fpath = project_dir / fname
        if not fpath.exists():
            fpath.write_text(f"# Agent Instructions\n\n{gp_block}\n{sup_block}", encoding="utf-8")
        else:
            existing = fpath.read_text(encoding="utf-8", errors="replace")
            if gp_pattern.search(existing):
                updated = gp_pattern.sub(gp_block.rstrip() + "\n\n", existing)
            else:
                updated = existing.rstrip() + "\n\n" + gp_block
            if sup_pattern.search(updated):
                updated = sup_pattern.sub(sup_block.rstrip() + "\n\n", updated)
            else:
                updated = updated.rstrip() + "\n\n" + sup_block
            fpath.write_text(updated.rstrip() + "\n", encoding="utf-8")

    # Also write workspace-local universal skill & rule file (zero hardcoded tool names)
    full_prompt = build_universal_supervisor_prompt(str(project_dir), godot_version, cli_cmd)
    ws_skill = project_dir / ".agents" / "skills" / "godot-kanban-supervisor" / "SKILL.md"
    ws_skill.parent.mkdir(parents=True, exist_ok=True)
    ws_skill.write_text(
        "---\n"
        "name: godot-kanban-supervisor\n"
        "description: 通用 Godot 多智能体看板总控技能（适用于 Codex、DeepSeek Harness、Claude、Antigravity 等任意 AI 工具）\n"
        "---\n\n"
        + full_prompt,
        encoding="utf-8",
    )

    ws_rule = project_dir / ".agents" / "rules" / "godot-supervisor.md"
    ws_rule.parent.mkdir(parents=True, exist_ok=True)
    ws_rule.write_text(
        "---\n"
        "description: 当用户提出 Godot 游戏开发需求时，当前对话所使用的任意 AI 工具作为总控自动调度看板绑定的工具静默完成\n"
        "---\n\n"
        + full_prompt,
        encoding="utf-8",
    )

    sync_global_supervisor_skills(str(project_dir), godot_version)


def prepare_godot_prompter(godot_project_dir: str = "", db=None) -> Dict[str, Any]:
    """One-click clone/update GodotPrompter & link skills into `<godot-project>/.agents/skills/godot-prompter`."""
    gp_home = get_godot_prompter_home()
    git_bin = shutil.which("git")
    messages: List[str] = []

    if (gp_home / ".git").exists() and git_bin:
        proc = subprocess.run(
            [git_bin, "pull", "--ff-only"],
            cwd=str(gp_home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            messages.append("已更新 ~/.godot-prompter 到最新版本")
        else:
            messages.append("已就绪本地 ~/.godot-prompter 仓库")
    elif not (gp_home / "agents").exists():
        if not git_bin:
            return {
                "success": False,
                "error": "未检测到 Git，请先安装 Git 后再点击一键准备 GodotPrompter。",
            }
        if gp_home.exists():
            shutil.rmtree(gp_home, ignore_errors=True)
        proc = subprocess.run(
            [git_bin, "clone", "--depth", "1", GODOT_PROMPTER_REPO, str(gp_home)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0 or not (gp_home / "skills").exists():
            return {
                "success": False,
                "error": f"克隆 GodotPrompter 失败：{(proc.stderr or proc.stdout)[:220]}",
            }
        messages.append("已克隆 GodotPrompter 仓库至 ~/.godot-prompter")
    else:
        messages.append("已检测到 ~/.godot-prompter 仓库")

    clean_proj = (godot_project_dir or "").strip().strip('"').strip("'")
    cfg = save_console_config({"godot_project_dir": clean_proj} if clean_proj else {})
    project_id = None

    if clean_proj:
        proj_path = Path(clean_proj).expanduser()
        if not proj_path.exists():
            try:
                proj_path.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                return {"success": False, "error": f"无法创建或访问项目目录：{exc}"}

        ok_link, link_msg = _link_or_copy_skills(
            gp_home / "skills",
            proj_path / ".agents" / "skills" / "godot-prompter",
        )
        messages.append(link_msg)
        if not ok_link:
            return {"success": False, "error": link_msg}

        det = detect_godot_project(str(proj_path))
        ver = det.get("detected_version") or cfg.get("godot_version") or "4.4"
        _upsert_project_agent_docs(proj_path, ver)
        messages.append(f"已更新项目 AGENTS.md / GEMINI.md（Godot {ver}）")

        if db is not None:
            proj_display_name = det.get("project_name") or proj_path.name
            project_id = db.ensure_project(str(proj_path), proj_display_name)
            messages.append(f"已将《{proj_display_name}》注册到看板项目列表")

    roles = scan_godot_roles()
    return {
        "success": True,
        "message": "；".join(messages) + f"（共扫描到 {len(roles)} 个专业角色）。",
        "project_id": project_id,
        "config": load_console_config(),
        "project_info": detect_godot_project(clean_proj),
        "roles": roles,
    }


def scan_godot_roles() -> List[Dict[str, Any]]:
    """Scan `~/.godot-prompter/agents/*.md` and hydrate with user bindings & kickoff prompts."""
    cfg = load_console_config()
    saved_roles: Dict[str, Dict[str, Any]] = cfg.get("roles") or {}
    exclusive_role = cfg.get("exclusive_mcp_role")
    project_dir = cfg.get("godot_project_dir") or ""
    godot_version = cfg.get("godot_version") or "4.4"

    gp_agents_dir = get_godot_prompter_home() / "agents"
    md_files: Dict[str, Path] = {}
    if gp_agents_dir.exists():
        for f in sorted(gp_agents_dir.glob("*.md")):
            md_files[f.stem] = f

    ordered_ids: List[str] = []
    if md_files:
        for pid in _PRIORITY_ORDER:
            if pid in md_files:
                ordered_ids.append(pid)
        for stem in sorted(md_files.keys()):
            if stem not in ordered_ids:
                ordered_ids.append(stem)
    else:
        ordered_ids = list(_PRIORITY_ORDER)

    # First Time Default Seeding if user hasn't saved roles yet
    has_saved = len(saved_roles) > 0
    roles_out: List[Dict[str, Any]] = []

    for rid in ordered_ids:
        preset = GODOT_ROLE_PRESETS.get(rid, {
            "title_zh": f"Godot 专家（{rid}）",
            "summary_zh": "从 ~/.godot-prompter/agents 扫描加载的专项角色。",
            "default_status": "",
            "default_app": "",
            "default_window": "",
            "default_mcp": False,
        })
        saved = saved_roles.get(rid, {})

        md_path = md_files.get(rid)
        agent_body = ""
        if md_path and md_path.exists():
            _, agent_body = _split_frontmatter(md_path.read_text(encoding="utf-8", errors="replace"))

        bound_status = saved.get("bound_status") if has_saved else preset["default_status"]
        desktop_app = saved.get("desktop_app") if has_saved else preset["default_app"]
        model_note = saved.get("model_note", "")
        window_keyword = saved.get("window_keyword") if has_saved else preset["default_window"]
        is_exclusive = (rid == exclusive_role) if has_saved else bool(preset.get("default_mcp"))

        kickoff = build_role_kickoff_prompt(
            role_id=rid,
            title_zh=preset["title_zh"],
            agent_body=agent_body,
            bound_status=bound_status or "",
            project_dir=project_dir,
            godot_version=godot_version,
            exclusive_godot_mcp=is_exclusive,
        )

        roles_out.append({
            "id": rid,
            "title_zh": preset["title_zh"],
            "summary_zh": preset["summary_zh"],
            "bound_status": bound_status or "",
            "bound_status_zh": STATUS_LABELS_ZH.get(bound_status or "", bound_status or "不绑定状态列"),
            "desktop_app": desktop_app or "",
            "model_note": model_note or "",
            "window_keyword": window_keyword or "",
            "exclusive_godot_mcp": is_exclusive,
            "source_installed": bool(md_path and md_path.exists()),
            "kickoff_prompt": kickoff,
        })

    return roles_out


def get_role_for_status(status_name: str) -> Optional[Dict[str, Any]]:
    """Find the first Godot role bound to `status_name`."""
    if not status_name:
        return None
    for role in scan_godot_roles():
        if role.get("bound_status") == status_name:
            return role
    return None


def build_role_kickoff_prompt(
    role_id: str,
    title_zh: str,
    agent_body: str,
    bound_status: str,
    project_dir: str,
    godot_version: str,
    exclusive_godot_mcp: bool,
) -> str:
    """Assemble `~/.godot-prompter/agents/<role>.md` body + kanban-mcp workflow & file-lock rules."""
    proj_display = project_dir or "<你的Godot项目绝对路径>"
    col_code = bound_status or "todo"
    col_zh = STATUS_LABELS_ZH.get(col_code, col_code)

    mcp_perm_rule = (
        "- **Godot MCP 独占写权限**：你已被授予本团队**唯一独占的 Godot MCP 场景写权限**。"
        "即便如此，修改任何 `.tscn` / `.tres` / `.uid` 文件前，仍必须先调用 `lock_files` 加锁，完成后调用 `unlock_files` 释放锁。"
        if exclusive_godot_mcp
        else "- **场景防冲突限制**：你**不持有**独占 Godot MCP 场景写权限，请勿直接并发通过外部 Godot MCP 覆写他人正在编辑的 `.tscn` 场景。"
        "如任务确需读写 `.tscn` / `.tres` / `.uid` 或共享脚本，必须先调用 `lock_files` 确认无锁冲突后再修改。"
    )

    body_section = (
        agent_body.strip()
        if agent_body.strip()
        else f"You are `{role_id}` ({title_zh}), a specialized Godot {godot_version} game development agent."
    )

    return f"""# 角色身份：{title_zh} (`{role_id}`)

你正在参与一个 **Godot {godot_version}** 多智能体看板协作项目。
- **当前 Godot 项目目录**：`{proj_display}`
- **你负责监听与认领的看板状态列**：`{col_code}`（{col_zh}）
- **技能触发准则**：{GODOT_PROMPTER_TRIGGER_RULE}（项目内技能路径：`.agents/skills/godot-prompter`）
{mcp_perm_rule}

---

## 一、专业领域职责与规范（来自 GodotPrompter `{role_id}`）

{body_section}

---

## 二、`kanban-mcp` 多智能体领单、防冲突锁与流转铁律

请全程使用已挂载的 `kanban` MCP 工具协同工作，严格按以下 5 步闭环执行：

1. **绑定当前项目上下文**：
   对话开始时立即调用 `set_current_project(project_dir="{proj_display}")`。
2. **认领你名下的任务卡片**：
   调用 `list_items(status="{col_code}")` 查看待处理卡片；选中优先级最高的卡片后，调用 `get_item(item_id)`、`get_item_decisions(item_id)` 和 `list_locked_files()` 了解上下文与当前文件占用情况。
3. **修改文件前强制加锁（防止 `.tscn` / `.tres` 并发损坏）**：
   - 在准备修改任何 `.tscn`、`.tres`、`.uid` 或核心脚本前，**必须先调用**：
     `lock_files(file_paths="相对路径1,相对路径2", role_id="{role_id}", item_id=卡片ID)`
   - 若 `lock_files` 返回 `conflict: true`，**严禁强行修改该文件**！请先处理其他无冲突卡片或在更新中说明等待解锁。
   - 同时调用 `link_file(item_id=卡片ID, file_path="相对路径")` 关联你改动的文件。
4. **沉淀设计决策与工作进展**：
   - 关键架构/技术取舍调用 `add_decision(item_id=卡片ID, choice="...", rationale="...")`；
   - 改动与自测结论调用 `add_update(content="【{title_zh}】...", item_ids="卡片ID")`（全程使用简体中文）。
5. **解锁文件并推进状态列**：
   - 完成当前环节工作后，先调用 `unlock_files(role_id="{role_id}", item_id=卡片ID)` 释放你持有的文件锁；
   - 再调用 `advance_status(item_id=卡片ID)`（或按需 `set_status`）将卡片推进到下一角色列！

---

### 立即开始与唤醒约定
- 现在请立即调用 `set_current_project` 与 `list_items(status="{col_code}")` 检查是否有待处理任务，若有请直接开始处理，若暂时为空请回复“【{title_zh}】已就绪，正在待命监听 `{col_code}` 列”。
- 后续每当我向你发送 **“查收新任务”** 时，请自动重新调用 `list_items(status="{col_code}")` 领取新流转过来的卡片并按上述闭环完成工作。
"""


def generate_mcp_configs(db=None, godot_project_dir: str = "") -> Dict[str, str]:
    """Generate copy-pasteable JSON & TOML `kanban-mcp` snippets using current venv's absolute path."""
    exe_dir = Path(sys.executable).resolve().parent
    candidates = [
        exe_dir / ("kanban-mcp.exe" if IS_WINDOWS else "kanban-mcp"),
        shutil.which("kanban-mcp") or "",
    ]
    kanban_cmd = next((str(Path(c)) for c in candidates if c and Path(c).exists()), "kanban-mcp")

    sqlite_path = ""
    if db is not None and getattr(db._backend, "backend_type", "") == "sqlite":
        sqlite_path = str(getattr(db._backend, "_db_path", "") or "")
    if not sqlite_path or sqlite_path == ":memory:":
        from kanban_mcp.db.sqlite_backend import _get_default_db_path
        sqlite_path = os.environ.get("KANBAN_SQLITE_PATH", _get_default_db_path())

    cfg = load_console_config()
    proj_dir = (godot_project_dir or cfg.get("godot_project_dir") or "").strip()

    env_vars: Dict[str, str] = {
        "KANBAN_BACKEND": "sqlite",
        "KANBAN_SQLITE_PATH": sqlite_path,
    }
    if proj_dir:
        env_vars["KANBAN_PROJECT_DIR"] = proj_dir

    json_obj = {
        "mcpServers": {
            "kanban": {
                "command": kanban_cmd,
                "args": [],
                "env": env_vars,
            }
        }
    }
    json_text = json.dumps(json_obj, ensure_ascii=False, indent=2)

    # Escape backslashes for TOML string literals (Codex ~/.codex/config.toml)
    def _toml_str(val: str) -> str:
        return '"' + val.replace("\\", "\\\\").replace('"', '\\"') + '"'

    toml_lines = [
        "[mcp_servers.kanban]",
        f"command = {_toml_str(kanban_cmd)}",
        "args = []",
        "",
        "[mcp_servers.kanban.env]",
        f'KANBAN_BACKEND = {_toml_str("sqlite")}',
        f"KANBAN_SQLITE_PATH = {_toml_str(sqlite_path)}",
    ]
    if proj_dir:
        toml_lines.append(f"KANBAN_PROJECT_DIR = {_toml_str(proj_dir)}")
    toml_text = "\n".join(toml_lines)

    sup_cli = get_supervisor_cli_command()
    sup_cli_quoted = f'"{sup_cli}"' if (" " in sup_cli and not sup_cli.startswith('"')) else sup_cli
    cli_snippet = (
        f"# 1. 查看看板绑定的角色与本机可用 AI 工具\n"
        f"{sup_cli_quoted} status\n\n"
        f"# 2. 任意 AI 工具（如 DeepSeek Harness / Codex / OpenCode / 自定义 Harness）免配 MCP 直接派单\n"
        f'{sup_cli_quoted} dispatch "在这里填需求描述" --title "任务标题" --wait'
    )
    universal_prompt = build_universal_supervisor_prompt(
        project_dir=proj_dir,
        godot_version=cfg.get("godot_version") or "4.4",
        supervisor_cli_cmd=sup_cli,
    )

    return {
        "command_path": kanban_cmd,
        "supervisor_cli_path": sup_cli,
        "sqlite_path": sqlite_path,
        "json": json_text,
        "toml": toml_text,
        "cli": cli_snippet,
        "supervisor_prompt": universal_prompt,
    }


def list_browse_dirs(path_str: Optional[str] = None) -> Dict[str, Any]:
    """Safe directory browser for picking a local Godot 4 project folder in Web UI."""
    if not path_str or not path_str.strip():
        if IS_WINDOWS:
            drives = []
            for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
                dp = Path(f"{letter}:\\")
                if dp.exists():
                    drives.append({"name": f"{letter}:\\", "path": str(dp), "has_godot": False})
            return {"current": "", "parent": None, "entries": drives}
        target = Path.home()
    else:
        target = Path(path_str.strip().strip('"')).expanduser()
        if not target.exists() or not target.is_dir():
            target = Path.home()

    entries: List[Dict[str, Any]] = []
    try:
        for child in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if not child.is_dir():
                continue
            if child.name.startswith(".") or child.name.startswith("$"):
                continue
            entries.append({
                "name": child.name,
                "path": str(child),
                "has_godot": (child / "project.godot").exists(),
            })
    except PermissionError:
        pass

    parent = str(target.parent) if target.parent != target else ("" if IS_WINDOWS else None)
    return {
        "current": str(target),
        "parent": parent,
        "has_project_godot": (target / "project.godot").exists(),
        "entries": entries[:200],
    }
