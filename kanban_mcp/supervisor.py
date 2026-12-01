"""Tool-agnostic Supervisor (总控 AI) headless background dispatcher & end-to-end pipeline engine.

Supports ANY AI tool acting as the Supervisor (总控) or stage worker:
- External Supervisor: User talks directly to Codex, DeepSeek Harness (`dsh`), Claude Code,
  Cursor, OpenCode, Antigravity, Kimi, Aider, or any custom AI tool -> dispatches via
  `kanban-supervisor` CLI, HTTP API, or `kanban` MCP.
- Web Console Built-in Supervisor: User selects any AI engine (`Codex`, `DeepSeek Harness`,
  `Claude`, `Copilot`, `OpenCode`, or any custom CLI template) in the Web UI to analyze & split
  requirements into Kanban cards and drive `todo -> in_progress -> review -> done` silently.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from kanban_mcp.godot_console import (
    GODOT_PROMPTER_TRIGGER_RULE,
    STATUS_LABELS_ZH,
    detect_godot_project,
    get_role_for_status,
    load_console_config,
    push_notification,
    scan_godot_roles,
)

logger = logging.getLogger(__name__)
IS_WINDOWS = platform.system().lower() == "windows"

PIPELINE_STAGES = ("todo", "in_progress", "review")
MAX_REVIEW_RETRIES = 1
DEFAULT_STAGE_TIMEOUT_SEC = 900  # 15 minutes per agent stage

# Desktop IDE shells that do not provide a standalone non-interactive agent CLI binary
GUI_HOST_KEYWORDS = ("antigravity", "cursor", "windsurf", "trae")


def _which_executable(candidates: List[str]) -> Optional[str]:
    """Find an executable safely on Windows/Unix, preferring .exe/.cmd over .ps1 on Windows."""
    home = Path.home()
    extra_dirs: List[Path] = []
    if IS_WINDOWS:
        appdata = os.environ.get("APPDATA", "")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        extra_dirs.extend([
            home / ".local" / "bin",
            Path(appdata) / "npm" if appdata else home / "AppData" / "Roaming" / "npm",
            Path(localappdata) / "Programs" / "Microsoft VS Code" / "bin" / "copilot-shim"
            if localappdata else Path(),
        ])
    else:
        extra_dirs.extend([
            home / ".local" / "bin",
            Path("/usr/local/bin"),
            Path("/opt/homebrew/bin"),
        ])

    for cand in candidates:
        if not cand:
            continue
        p = Path(cand).expanduser()
        if p.is_absolute() and p.exists():
            return str(p)

        # On Windows, explicitly check .exe and .cmd before shutil.which might return .ps1
        if IS_WINDOWS and not p.suffix:
            for ext in (".exe", ".cmd", ".bat"):
                found = shutil.which(cand + ext)
                if found:
                    return found
                for d in extra_dirs:
                    if d and (d / (cand + ext)).exists():
                        return str(d / (cand + ext))
        else:
            found = shutil.which(cand)
            if found and not (IS_WINDOWS and found.lower().endswith(".ps1")):
                return found
            for d in extra_dirs:
                if d and (d / cand).exists():
                    return str(d / cand)

    return None


def detect_headless_runners() -> Dict[str, Dict[str, Any]]:
    """Detect locally installed AI CLI / Harness tools capable of silent background execution."""
    codex_bin = _which_executable(["codex.exe", "codex.cmd", "codex"])
    if not codex_bin and IS_WINDOWS:
        win_apps = Path("C:/Program Files/WindowsApps")
        try:
            matches = sorted(win_apps.glob("OpenAI.Codex*"))
            if matches:
                bundled = matches[-1] / "app" / "resources" / "codex.exe"
                if bundled.exists():
                    codex_bin = str(bundled)
        except Exception as exc:
            logger.debug("Probe WindowsApps Codex skipped: %s", exc)

    claude_bin = _which_executable(["claude.exe", "claude.cmd", "claude"])
    dsh_bin = _which_executable(["dsh.cmd", "dsh.exe", "dsh", "deepseek-harness"])
    copilot_bin = _which_executable(["copilot.exe", "copilot.cmd", "copilot"])

    runners: Dict[str, Dict[str, Any]] = {
        "codex": {
            "id": "codex",
            "label": "OpenAI Codex",
            "available": bool(codex_bin),
            "binary": codex_bin or "",
        },
        "deepseek": {
            "id": "deepseek",
            "label": "DeepSeek Harness (dsh)",
            "available": bool(dsh_bin),
            "binary": dsh_bin or "",
        },
        "claude": {
            "id": "claude",
            "label": "Claude Code",
            "available": bool(claude_bin),
            "binary": claude_bin or "",
        },
        "copilot": {
            "id": "copilot",
            "label": "GitHub Copilot CLI",
            "available": bool(copilot_bin),
            "binary": copilot_bin or "",
        },
    }

    # Optional additional popular AI CLI / Harness tools (auto-surfaced when installed)
    extra_specs = [
        ("opencode", "OpenCode CLI", ["opencode.exe", "opencode.cmd", "opencode"]),
        ("kimi", "Kimi CLI", ["kimi.exe", "kimi.cmd", "kimi"]),
        ("qwen", "Qwen Code CLI", ["qwen.exe", "qwen.cmd", "qwen"]),
        ("gemini", "Gemini CLI", ["gemini.exe", "gemini.cmd", "gemini"]),
        ("aider", "Aider CLI", ["aider.exe", "aider.cmd", "aider"]),
    ]
    for key, label, cands in extra_specs:
        found = _which_executable(cands)
        if found:
            runners[key] = {
                "id": key,
                "label": label,
                "available": True,
                "binary": found,
            }

    return runners


def _split_cli_tokens(raw_cmd: str) -> List[str]:
    try:
        tokens = shlex.split(raw_cmd, posix=not IS_WINDOWS)
        return [t.strip('"').strip("'") if IS_WINDOWS else t for t in tokens if t]
    except Exception:
        return raw_cmd.split()


def resolve_runner_for_app(
    desktop_app: str,
    runners: Optional[Dict[str, Dict[str, Any]]] = None,
    fallback_app: str = "",
) -> Dict[str, Any]:
    """Resolve a role card's or supervisor's `desktop_app` string to a concrete headless CLI runner."""
    runners = runners or detect_headless_runners()
    raw = (desktop_app or "").strip()
    low = raw.lower()

    def _first_available() -> Optional[Dict[str, Any]]:
        if fallback_app and fallback_app.lower() != low:
            fb_res = resolve_runner_for_app(fallback_app, runners=runners, fallback_app="")
            if fb_res.get("available"):
                return fb_res
        for key in ("codex", "deepseek", "claude", "copilot", "opencode", "kimi", "qwen", "gemini", "aider"):
            if runners.get(key, {}).get("available"):
                return runners[key]
        return None

    # 1. Match known AI CLI / Harness families
    matched_builtin_key: Optional[str] = None
    if "codex" in low or "openai" in low:
        matched_builtin_key = "codex"
    elif "deepseek" in low or low == "dsh" or low.startswith("dsh "):
        matched_builtin_key = "deepseek"
    elif "claude" in low or "anthropic" in low:
        matched_builtin_key = "claude"
    elif "copilot" in low:
        matched_builtin_key = "copilot"
    elif "opencode" in low:
        matched_builtin_key = "opencode"
    elif "kimi" in low:
        matched_builtin_key = "kimi"
    elif "qwen" in low:
        matched_builtin_key = "qwen"
    elif low == "gemini" or "gemini-cli" in low or "gemini cli" in low:
        matched_builtin_key = "gemini"
    elif "aider" in low:
        matched_builtin_key = "aider"

    if matched_builtin_key:
        r = runners.get(matched_builtin_key)
        if r and r.get("available"):
            return {**r, "requested_app": raw, "delegated": False}
        return {
            "id": matched_builtin_key,
            "label": (r or {}).get("label") or raw,
            "available": False,
            "binary": "",
            "requested_app": raw,
            "delegated": False,
            "note": f"本机未检测到 `{raw}` 的命令行可执行程序，请确认已安装或在角色卡片中更换工具。",
        }

    # 2. Pure GUI IDE host or empty -> delegate to user's preferred supervisor/fallback engine
    if not low or any(k in low for k in GUI_HOST_KEYWORDS):
        fb = _first_available()
        if fb:
            return {
                **fb,
                "requested_app": raw or "自动匹配引擎",
                "delegated": True,
                "note": (
                    f"角色填为纯桌面宿主 `{raw}`，后台静默流水线自动调用本机 {fb['label']} 代执行"
                    if raw
                    else f"未指定工具，自动选用本机 {fb['label']} 静默执行"
                ),
            }
        return {
            "id": "none",
            "label": "未检测到可用后台 AI 工具",
            "available": False,
            "binary": "",
            "requested_app": raw,
            "delegated": False,
        }

    # 3. Arbitrary custom CLI / Harness command or template (e.g. `my-harness run --file {prompt_file}`)
    parts = _split_cli_tokens(raw)
    if parts:
        custom_bin = _which_executable([parts[0]])
        if custom_bin:
            return {
                "id": "custom",
                "label": f"自定义工具 ({Path(parts[0]).name})",
                "available": True,
                "binary": custom_bin,
                "extra_args": parts[1:],
                "requested_app": raw,
                "delegated": False,
            }

    return {
        "id": "custom_missing",
        "label": raw,
        "available": False,
        "binary": "",
        "requested_app": raw,
        "delegated": False,
        "note": f"未在系统 PATH 中找到自定义 AI 工具 `{parts[0] if parts else raw}`，请填写可执行命令名或绝对路径。",
    }


def _build_command_and_stdin(
    runner: Dict[str, Any],
    prompt_text: str,
    prompt_file: Path,
    project_dir: str,
    model_note: str = "",
) -> Tuple[List[str], Optional[str]]:
    """Construct subprocess argv and optional UTF-8 stdin payload for any AI CLI / Harness."""
    rid = runner["id"]
    binary = runner["binary"]
    model = (model_note or "").strip()

    # On Windows, .cmd / .bat scripts must be invoked via cmd.exe /c for clean argument handling
    prefix = (
        ["cmd.exe", "/d", "/s", "/c", binary]
        if (IS_WINDOWS and binary.lower().endswith((".cmd", ".bat")))
        else [binary]
    )

    if rid == "codex":
        cmd = [
            *prefix,
            "exec",
            "-C",
            project_dir,
            "--skip-git-repo-check",
            "-s",
            "workspace-write",
        ]
        if model:
            cmd.extend(["-m", model])
        cmd.append("-")  # Read full prompt from UTF-8 stdin
        return cmd, prompt_text

    if rid == "claude":
        cmd = [
            *prefix,
            "-p",
            "--permission-mode",
            "bypassPermissions",
        ]
        if model:
            cmd.extend(["--model", model])
        return cmd, prompt_text

    if rid == "deepseek":
        short_instruction = (
            f"请立即读取任务指令文件 `{prompt_file.as_posix()}`，"
            f"严格按照其中的要求在当前项目目录 `{project_dir}` 完成任务，并在最后输出中文结果。"
        )
        cmd = [*prefix, "--profile", "headless", short_instruction]
        return cmd, None

    if rid == "copilot":
        short_instruction = (
            f"Read `{prompt_file.as_posix()}` and complete all instructions in `{project_dir}`."
        )
        cmd = [*prefix, "-p", short_instruction]
        return cmd, None

    if rid == "opencode":
        short_instruction = (
            f"Read `{prompt_file.as_posix()}` and complete all instructions in `{project_dir}`."
        )
        cmd = [*prefix, "run"]
        if model:
            cmd.extend(["-m", model])
        cmd.append(short_instruction)
        return cmd, None

    if rid in ("kimi", "qwen", "gemini"):
        short_instruction = (
            f"请读取 `{prompt_file.as_posix()}` 并按其中要求在 `{project_dir}` 完成全部任务。"
        )
        cmd = [*prefix, "-p", short_instruction]
        return cmd, prompt_text

    if rid == "aider":
        cmd = [*prefix, "--yes-always", "--message-file", str(prompt_file)]
        if model:
            cmd.extend(["--model", model])
        return cmd, None

    # Custom CLI / Harness template support:
    # Supports `{prompt_file}`, `{prompt}`, `{project_dir}`, `{model}` placeholders in extra_args!
    extra = list(runner.get("extra_args") or [])
    has_placeholder = any(
        ph in arg
        for arg in extra
        for ph in ("{prompt_file}", "{prompt}", "{project_dir}", "{model}")
    )
    if has_placeholder:
        rendered_args = [
            arg.replace("{prompt_file}", prompt_file.as_posix())
            .replace("{project_dir}", project_dir)
            .replace("{model}", model)
            .replace("{prompt}", prompt_text)
            for arg in extra
        ]
        use_stdin = None if any("{prompt}" in a or "{prompt_file}" in a for a in extra) else prompt_text
        return [*prefix, *rendered_args], use_stdin

    # Default custom CLI convention: pass prompt_file path as final arg AND pipe prompt_text to stdin
    return [*prefix, *extra, str(prompt_file)], prompt_text


def build_supervisor_plan_prompt(
    requirement: str,
    project_dir: str,
    godot_version: str,
    roles_summary: List[Dict[str, Any]],
) -> str:
    """Build prompt for ANY chosen Supervisor AI (`Codex`, `DeepSeek Harness`, `Claude`, custom CLI) to decompose a requirement into Kanban cards."""
    roles_lines = "\n".join(
        f"- 状态列 `{r['bound_status']}` ({r['bound_status_zh']}) -> 角色：{r['title_zh']} | 执行工具：{r.get('desktop_app') or '自动匹配'}"
        for r in roles_summary
        if r.get("bound_status") in PIPELINE_STAGES
    ) or "- 默认三阶段流水线：todo (架构设计) -> in_progress (核心开发) -> review (质量审查)"

    return f"""# 角色身份：Godot {godot_version} 多智能体看板【总控 AI（Supervisor）】

> **【子任务防递归声明】**：你正在执行「总控拆卡与统筹规划」步骤，请只阅读项目目录并按下方要求输出 JSON 拆卡结果，**切勿**自行修改业务代码或再次调用 `kanban-supervisor dispatch`！

- **目标 Godot 项目目录**：`{project_dir}`
- **当前看板流水线已绑定的下游执行团队**：
{roles_lines}

## 用户原始需求
{requirement}

## 你的总控统筹职责
1. 快速浏览项目根目录（如 `project.godot`、`scenes/`、`scripts/` 结构），理解现有代码组织方式。
2. 判断该需求应该作为 **1 张独立任务卡** 交付，还是拆分为 **2～3 张互不争抢同一个 `.tscn` 场景文件的子任务卡** 顺序交付（遵循最小拆卡原则：中小型功能保持 1 张卡最稳妥；只有跨越多个独立子系统的大需求才拆为 2～3 张卡）。
3. 为每张卡片拟定：
   - `title`：简明中文标题（不超过 40 字）
   - `description`：给下游设计/开发/审查角色看的完整中文需求说明与验收标准
   - `initial_decision`：你作为总控给出的关键技术边界与现有代码复用提示（1～3 句话）

## 输出格式要求（严格输出 JSON 代码块）
请在回复末尾输出如下格式的 JSON（不要遗漏字段）：
```json
{{
  "cards": [
    {{
      "title": "卡片简明标题",
      "description": "完整功能需求描述与验收标准",
      "initial_decision": "总控技术约束与复用提示"
    }}
  ]
}}
```
"""


def parse_supervisor_plan_output(raw_output: str, fallback_requirement: str, fallback_title: str = "") -> List[Dict[str, str]]:
    """Extract structured card definitions from any Supervisor AI's stdout; gracefully fall back to 1 card if unstructured."""
    text = (raw_output or "").strip()
    candidates: List[str] = []

    for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE):
        candidates.append(m.group(1))

    brace_match = re.search(r"(\{\s*\"cards\"\s*:\s*\[.*\]\s*\})", text, flags=re.DOTALL)
    if brace_match:
        candidates.append(brace_match.group(1))

    for cand in reversed(candidates):
        try:
            obj = json.loads(cand)
            cards_raw = obj.get("cards") if isinstance(obj, dict) else None
            if isinstance(cards_raw, list) and cards_raw:
                parsed: List[Dict[str, str]] = []
                for c in cards_raw[:4]:
                    if not isinstance(c, dict):
                        continue
                    t = str(c.get("title") or "").strip()
                    d = str(c.get("description") or fallback_requirement).strip()
                    dec = str(c.get("initial_decision") or "").strip()
                    if t or d:
                        parsed.append({
                            "title": (t or d.splitlines()[0][:50]),
                            "description": d,
                            "initial_decision": dec,
                        })
                if parsed:
                    return parsed
        except Exception as exc:
            logger.debug("Parse planner JSON candidate skipped: %s", exc)

    first_line = fallback_requirement.splitlines()[0].strip()
    default_title = (fallback_title or "").strip() or (first_line[:60] + ("..." if len(first_line) > 60 else ""))
    cleaned_note = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", text).strip()
    return [
        {
            "title": default_title,
            "description": fallback_requirement,
            "initial_decision": cleaned_note[-400:] if cleaned_note else "",
        }
    ]


def build_stage_task_prompt(
    role: Dict[str, Any],
    item: Dict[str, Any],
    decisions: List[Dict[str, Any]],
    recent_updates: List[Dict[str, Any]],
    project_dir: str,
    godot_version: str,
    stage: str,
) -> str:
    """Build a complete, self-contained task prompt for a specific Kanban card & pipeline stage."""
    role_id = role["id"]
    title_zh = role["title_zh"]
    exclusive_mcp = bool(role.get("exclusive_godot_mcp"))

    gp_home_md = Path(os.environ.get("GODOT_PROMPTER_HOME", str(Path.home() / ".godot-prompter"))) / "agents" / f"{role_id}.md"
    specialist_body = ""
    if gp_home_md.exists():
        raw_md = gp_home_md.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
        parts = raw_md.split("---", 2)
        specialist_body = parts[2].strip() if (raw_md.startswith("---") and len(parts) >= 3) else raw_md.strip()
    if not specialist_body:
        specialist_body = role.get("summary_zh", f"Godot {godot_version} specialist ({role_id})")

    decisions_md = "\n".join(
        f"- **决策 #{d['id']}**：{d['choice']}" + (f"（理由：{d['rationale']}）" if d.get("rationale") else "")
        for d in decisions
    ) or "（暂无前置架构决策）"

    updates_md = "\n".join(
        f"- [{u.get('created_at', '')}] {u.get('content', '')}"
        for u in recent_updates[:8]
    ) or "（暂无前置进展记录）"

    if stage == "todo":
        stage_goal = (
            "### 本阶段核心目标：【架构与技术方案设计（todo 阶段）】\n"
            "1. 先检查项目目录中的 `project.godot`、现有目录结构与相关脚本/场景，遵循现有代码风格。\n"
            "2. 结合 `.agents/skills/godot-prompter` 下匹配的领域技能，给出清晰的 **节点树结构、信号连接方案、脚本职责划分与需要新增/修改的文件路径清单**。\n"
            "3. **注意**：本阶段只输出技术方案与架构决策（如已连接 `kanban` MCP 可调用 `add_decision` 记录核心方案），**不要直接大面积改写业务代码**，交由下一阶段开发工程师落地。\n"
            "4. 请在回复末尾用中文输出 `## 架构设计结论` 小结。"
        )
    elif stage == "in_progress":
        stage_goal = (
            "### 本阶段核心目标：【功能编码与场景落地（in_progress 阶段）】\n"
            "1. 仔细阅读上方「前置架构决策」与「历史进展记录」（如果之前审查被打回，优先修复审查指出的问题！）。\n"
            "2. 如连接了 `kanban` MCP，修改 `.tscn` / `.tres` / `.uid` 前请调用 `lock_files` 加锁并 `link_file` 关联改动文件。\n"
            "3. 直接在项目目录中编写或修改对应的 GDScript (`.gd`) / `.tscn` / `.tres` 文件，确保类型注解、信号连接、节点路径与 Godot "
            f"{godot_version} 语法完全合法，严禁破坏项目原有可运行功能。\n"
            "4. 请在回复末尾用中文输出 `## 开发改动摘要`（列出新增/修改的文件路径与关键实现点）。"
        )
    else:  # review
        stage_goal = (
            "### 本阶段核心目标：【代码质量与 Godot 规范审查（review 阶段）】\n"
            "1. 对照上方需求描述、架构决策与开发改动摘要，实际读取项目中被新增/修改的 `.gd` / `.tscn` / `.tres` 文件进行严格审查。\n"
            "2. 重点检查：Godot 4 语法与 API 兼容性、空引用/生命周期风险（`_ready` / `@onready`）、信号解耦、性能隐患与资源引用完整性。\n"
            "3. 如果只是轻微无害建议或代码质量合格，请在回复最后一行明确输出：`[VERDICT: PASS]` 并附上中文审查总结；\n"
            "   **仅当存在会导致运行报错、场景损坏或需求漏做的严重缺陷时**，不要自行乱改架构，请在最后一行明确输出：`[VERDICT: REJECT]` 并列出必须修复的具体文件与行号原因！"
        )

    mcp_note = (
        "你持有本团队唯一的「独占 Godot MCP 写权限」。"
        if exclusive_mcp
        else "你不持有独占 Godot MCP 写权限，请通过文件系统安全读写代码，切勿并发覆写其他任务锁定的 `.tscn`。"
    )

    return f"""# 总控派发任务单 — 卡片 #{item['id']}：《{item['title']}》

> **【子任务执行模式声明】**：你是被总控（Supervisor）唤起处理 `{stage}` 单阶段任务的专项角色（`KANBAN_SUPERVISOR_SUBTASK=1`）。请只完成本阶段工作，**严禁**再次调用 `kanban-supervisor dispatch` 或 `dispatch_requirement_pipeline`！

- **执行角色**：{title_zh} (`{role_id}`)
- **Godot 项目目录**：`{project_dir}`（引擎版本：Godot {godot_version}）
- **技能触发规则**：{GODOT_PROMPTER_TRIGGER_RULE}
- **权限说明**：{mcp_note}

---

## 一、需求详情（卡片 #{item['id']}）
- **标题**：{item['title']}
- **详细需求描述**：
{item.get('description') or item['title']}

### 前置架构决策
{decisions_md}

### 历史进展与反馈记录
{updates_md}

---

## 二、阶段执行要求
{stage_goal}

> **重要提示**：当前为后台全自动流水线模式（无需向人类提问等待确认）。遇到合理的技术细节请直接按 Godot {godot_version} 最佳实践自主拍板完成；总控引擎会在你退出后自动同步看板进度并推进状态列。

---

## 三、GodotPrompter `{role_id}` 专家规范参考
{specialist_body}
"""


class SupervisorOrchestrator:
    """Manages tool-agnostic background multi-agent runs across Kanban columns."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._runs: Dict[int, Dict[str, Any]] = {}
        self._procs: Dict[int, subprocess.Popen] = {}
        self._stop_flags: Dict[int, bool] = {}

    def _append_log(self, run_id: int, message: str) -> None:
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {message}"
        with self._lock:
            run = self._runs.get(run_id)
            if run is not None:
                run["logs"].append(line)
                if len(run["logs"]) > 300:
                    del run["logs"][:-220]
                run["updated_at"] = ts

    def list_runs(self, limit: int = 15, item_id: Optional[int] = None) -> List[Dict[str, Any]]:
        with self._lock:
            vals = list(self._runs.values())
            if item_id:
                vals = [r for r in vals if r.get("item_id") == int(item_id)]
            vals.sort(key=lambda r: r["run_id"], reverse=True)
            return [json.loads(json.dumps(r, ensure_ascii=False)) for r in vals[:limit]]

    def get_run(self, run_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            r = self._runs.get(int(run_id))
            return json.loads(json.dumps(r, ensure_ascii=False)) if r else None

    def stop_run(self, run_id: int) -> Dict[str, Any]:
        rid = int(run_id)
        with self._lock:
            run = self._runs.get(rid)
            if not run:
                return {"success": False, "error": f"未找到运行任务 #{rid}"}
            self._stop_flags[rid] = True
            proc = self._procs.get(rid)

        if proc and proc.poll() is None:
            try:
                if IS_WINDOWS:
                    taskkill_bin = shutil.which("taskkill") or "taskkill.exe"
                    subprocess.run(
                        [taskkill_bin, "/F", "/T", "/PID", str(proc.pid)],
                        capture_output=True,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                else:
                    proc.terminate()
            except Exception as exc:
                logger.debug("Stop subprocess warning: %s", exc)

        self._append_log(rid, "⏹ 已收到人工停止指令，正在中止当前后台智能体进程...")
        with self._lock:
            if rid in self._runs and self._runs[rid]["status"] in ("queued", "running"):
                self._runs[rid]["status"] = "stopped"
        return {"success": True, "run_id": rid}

    def start_card_pipeline(
        self,
        db,
        item_id: int,
        auto_pipeline: bool = True,
        wait: bool = False,
        stage_timeout_sec: int = DEFAULT_STAGE_TIMEOUT_SEC,
        command_runner_override=None,
    ) -> Dict[str, Any]:
        """Dispatch a Kanban card to the board's configured AI tools in the background."""
        if os.environ.get("KANBAN_SUPERVISOR_SUBTASK") == "1" and command_runner_override is None:
            return {
                "success": False,
                "error": "检测到当前处于总控派发的后台子任务进程中（KANBAN_SUPERVISOR_SUBTASK=1），已拦截递归派单。",
            }

        item = db.get_item(int(item_id))
        if not item:
            return {"success": False, "error": f"任务卡片 #{item_id} 不存在"}

        project = db.get_project_by_id(item["project_id"])
        cfg = load_console_config()
        project_dir = (
            (project.get("directory_path") if project else "")
            or cfg.get("godot_project_dir")
            or os.getcwd()
        )
        det = detect_godot_project(project_dir)
        godot_version = det.get("detected_version") or cfg.get("godot_version") or "4.4"

        with self._lock:
            for existing in self._runs.values():
                if existing["item_id"] == int(item_id) and existing["status"] in ("queued", "running"):
                    return {
                        "success": True,
                        "already_running": True,
                        "run_id": existing["run_id"],
                        "run": json.loads(json.dumps(existing, ensure_ascii=False)),
                    }

            self._seq += 1
            run_id = self._seq
            self._stop_flags[run_id] = False
            run_record = {
                "run_id": run_id,
                "item_id": int(item_id),
                "item_title": item["title"],
                "project_id": item["project_id"],
                "project_dir": project_dir,
                "godot_version": godot_version,
                "auto_pipeline": bool(auto_pipeline),
                "status": "queued",
                "current_stage": item.get("status_name") or item.get("status", "todo"),
                "current_role_zh": "",
                "current_tool": "",
                "started_at": time.strftime("%H:%M:%S"),
                "updated_at": time.strftime("%H:%M:%S"),
                "finished_at": None,
                "stage_results": [],
                "logs": [
                    f"[{time.strftime('%H:%M:%S')}] 👑 总控流水线已接管卡片 #{item_id}《{item['title']}》，按看板绑定的各列 AI 工具启动后台执行..."
                ],
                "final_summary": "",
                "error": None,
            }
            self._runs[run_id] = run_record

        worker = threading.Thread(
            target=self._execute_pipeline_worker,
            args=(run_id, db, int(item_id), project_dir, godot_version, auto_pipeline, stage_timeout_sec, command_runner_override),
            daemon=True,
            name=f"supervisor-run-{run_id}",
        )
        worker.start()

        if wait:
            worker.join(timeout=stage_timeout_sec * 4)

        return {
            "success": True,
            "run_id": run_id,
            "run": self.get_run(run_id),
        }

    def dispatch_requirement(
        self,
        db,
        requirement: str,
        title: str = "",
        project_dir: str = "",
        start_stage: str = "todo",
        initial_decision: str = "",
        supervisor_app: str = "",
        supervisor_model: str = "",
        use_configured_supervisor: bool = False,
        wait: bool = False,
        command_runner_override=None,
    ) -> Dict[str, Any]:
        """Tool-agnostic Supervisor entrypoint.

        - When `supervisor_app` is provided (or `use_configured_supervisor=True` and a Supervisor AI is
          selected in Web Console settings, e.g. `Codex`, `DeepSeek Harness`, `Claude`, or any custom CLI),
          that chosen AI tool first analyzes the Godot project & decomposes the requirement into 1..4
          structured Kanban cards, then runs them across the board's configured worker tools!
        - When `supervisor_app` is empty (e.g. an external AI tool like Codex or DeepSeek Harness is ALREADY
          acting as Supervisor and dispatching a card), directly creates the card and runs the pipeline.
        """
        if os.environ.get("KANBAN_SUPERVISOR_SUBTASK") == "1" and command_runner_override is None:
            return {
                "success": False,
                "error": "检测到当前处于总控派发的后台子任务进程中（KANBAN_SUPERVISOR_SUBTASK=1），已拦截递归派单。",
            }

        req_text = (requirement or "").strip()
        if not req_text:
            return {"success": False, "error": "需求内容不能为空"}

        cfg = load_console_config()
        target_dir = (project_dir or cfg.get("godot_project_dir") or "").strip()
        if not target_dir or not os.path.isdir(target_dir):
            with db._db_cursor(dictionary=True) as cursor:
                cursor.execute("SELECT id, name, directory_path FROM projects ORDER BY name LIMIT 1")
                row = cursor.fetchone()
                if row and row.get("directory_path"):
                    target_dir = row["directory_path"]
                else:
                    return {
                        "success": False,
                        "error": "尚未配置本地 Godot 4 项目目录，请先在「Godot 角色控制台」选择项目路径。",
                    }

        det = detect_godot_project(target_dir)
        godot_version = det.get("detected_version") or cfg.get("godot_version") or "4.4"
        proj_name = det.get("project_name") or Path(target_dir).name
        project_id = db.ensure_project(target_dir, proj_name)
        valid_stage = start_stage if start_stage in ("todo", "in_progress", "review") else "todo"

        chosen_sup = (supervisor_app or "").strip()
        chosen_sup_model = (supervisor_model or "").strip()
        if not chosen_sup and use_configured_supervisor:
            chosen_sup = (cfg.get("supervisor_app") or "").strip()
            chosen_sup_model = chosen_sup_model or (cfg.get("supervisor_model") or "").strip()

        if chosen_sup and chosen_sup.lower() not in ("direct", "none", "off"):
            return self._dispatch_with_supervisor_planner(
                db=db,
                project_id=project_id,
                project_dir=target_dir,
                godot_version=godot_version,
                requirement=req_text,
                fallback_title=title,
                start_stage=valid_stage,
                extra_decision=initial_decision,
                supervisor_app=chosen_sup,
                supervisor_model=chosen_sup_model,
                wait=wait,
                command_runner_override=command_runner_override,
            )

        clean_title = (title or "").strip()
        if not clean_title:
            first_line = req_text.splitlines()[0].strip()
            clean_title = first_line[:60] + ("..." if len(first_line) > 60 else "")

        item_id = db.create_item(
            project_id=project_id,
            type_name="feature",
            title=clean_title,
            description=req_text,
            priority=2,
            status_name=valid_stage,
        )

        if initial_decision.strip():
            db.add_decision(
                item_id=item_id,
                choice=initial_decision.strip(),
                rationale="由总控 AI 在派单阶段预先制定的架构约束",
            )

        db.add_update(
            project_id=project_id,
            content=f"【总控派单】已接收需求并创建任务卡片 #{item_id}：《{clean_title}》，启动后台一条龙自动派发。",
            item_ids=[item_id],
        )

        res = self.start_card_pipeline(
            db=db,
            item_id=item_id,
            auto_pipeline=True,
            wait=wait,
            command_runner_override=command_runner_override,
        )
        res["item_id"] = item_id
        res["item_ids"] = [item_id]
        res["project_id"] = project_id
        return res

    def _dispatch_with_supervisor_planner(
        self,
        db,
        project_id: str,
        project_dir: str,
        godot_version: str,
        requirement: str,
        fallback_title: str,
        start_stage: str,
        extra_decision: str,
        supervisor_app: str,
        supervisor_model: str,
        wait: bool,
        command_runner_override=None,
    ) -> Dict[str, Any]:
        """Run any user-selected AI tool (`Codex`, `DeepSeek Harness`, `Claude`, custom CLI) as the Supervisor planner, then drive created cards sequentially."""
        runners_map = detect_headless_runners()
        sup_runner = resolve_runner_for_app(supervisor_app, runners=runners_map)
        if not sup_runner.get("available") and command_runner_override is None:
            return {
                "success": False,
                "error": sup_runner.get("note") or f"所选总控 AI 工具 `{supervisor_app}` 未在本机检测到可执行命令。",
            }

        sup_label = sup_runner.get("label") or supervisor_app
        with self._lock:
            self._seq += 1
            plan_run_id = self._seq
            self._stop_flags[plan_run_id] = False
            self._runs[plan_run_id] = {
                "run_id": plan_run_id,
                "item_id": 0,
                "item_title": (fallback_title or requirement.splitlines()[0][:45]),
                "project_id": project_id,
                "project_dir": project_dir,
                "godot_version": godot_version,
                "auto_pipeline": True,
                "status": "queued",
                "current_stage": "planning",
                "current_role_zh": "总控统筹拆卡",
                "current_tool": sup_label,
                "started_at": time.strftime("%H:%M:%S"),
                "updated_at": time.strftime("%H:%M:%S"),
                "finished_at": None,
                "stage_results": [],
                "logs": [
                    f"[{time.strftime('%H:%M:%S')}] 👑 已启动总控 AI「{sup_label}」阅读项目结构并统筹拆解需求..."
                ],
                "final_summary": "",
                "error": None,
                "created_item_ids": [],
            }

        def _planner_and_pipeline_worker() -> None:
            with self._lock:
                self._runs[plan_run_id]["status"] = "running"
            try:
                roles = scan_godot_roles()
                plan_prompt = build_supervisor_plan_prompt(
                    requirement=requirement,
                    project_dir=project_dir,
                    godot_version=godot_version,
                    roles_summary=roles,
                )
                dispatch_dir = Path(project_dir) / ".agents" / "dispatch"
                dispatch_dir.mkdir(parents=True, exist_ok=True)
                plan_file = dispatch_dir / f"supervisor_plan_{plan_run_id}.md"
                plan_file.write_text(plan_prompt, encoding="utf-8")

                rc, out_text = self._run_single_agent(
                    run_id=plan_run_id,
                    runner=sup_runner,
                    prompt_text=plan_prompt,
                    prompt_file=plan_file,
                    project_dir=project_dir,
                    model_note=supervisor_model,
                    timeout_sec=DEFAULT_STAGE_TIMEOUT_SEC,
                    command_runner_override=command_runner_override,
                )
                if self._stop_flags.get(plan_run_id):
                    return
                if rc != 0:
                    raise RuntimeError(f"总控 AI ({sup_label}) 拆卡进程返回异常退出码 {rc}：{(out_text or '')[-300:]}")

                planned_cards = parse_supervisor_plan_output(out_text, requirement, fallback_title)
                created_ids: List[int] = []
                for idx, card_spec in enumerate(planned_cards, start=1):
                    cid = db.create_item(
                        project_id=project_id,
                        type_name="feature",
                        title=card_spec["title"],
                        description=card_spec["description"],
                        priority=2,
                        status_name=start_stage,
                    )
                    combined_dec = "\n".join(filter(None, [extra_decision.strip(), card_spec.get("initial_decision", "").strip()]))
                    if combined_dec:
                        db.add_decision(
                            item_id=cid,
                            choice=combined_dec,
                            rationale=f"由总控 AI（{sup_label}）统筹拆卡时制定",
                        )
                    db.add_update(
                        project_id=project_id,
                        content=f"【总控 AI · {sup_label}】完成需求拆解（第 {idx}/{len(planned_cards)} 张卡）：《{card_spec['title']}》",
                        item_ids=[cid],
                    )
                    created_ids.append(cid)

                with self._lock:
                    self._runs[plan_run_id]["created_item_ids"] = list(created_ids)
                    self._runs[plan_run_id]["item_id"] = created_ids[0]
                    self._runs[plan_run_id]["item_title"] = planned_cards[0]["title"]

                self._append_log(
                    plan_run_id,
                    f"✓ 总控 AI「{sup_label}」已生成 {len(created_ids)} 张任务卡（#{', #'.join(map(str, created_ids))}），开始按看板绑定工具依次跑通流水线...",
                )

                # Execute each planned card sequentially in this same tracked run so `.tscn` locks never collide
                for cid in created_ids:
                    if self._stop_flags.get(plan_run_id):
                        return
                    with self._lock:
                        self._runs[plan_run_id]["item_id"] = cid
                        cur_it = db.get_item(cid)
                        if cur_it:
                            self._runs[plan_run_id]["item_title"] = cur_it["title"]
                    self._execute_card_stages_inline(
                        run_id=plan_run_id,
                        db=db,
                        item_id=cid,
                        project_dir=project_dir,
                        godot_version=godot_version,
                        auto_pipeline=True,
                        stage_timeout_sec=DEFAULT_STAGE_TIMEOUT_SEC,
                        command_runner_override=command_runner_override,
                    )

                with self._lock:
                    run_obj = self._runs[plan_run_id]
                    run_obj["status"] = "completed"
                    run_obj["current_stage"] = "done"
                    run_obj["finished_at"] = time.strftime("%H:%M:%S")
                    summaries = [
                        f"【卡片 #{sr.get('item_id', '')} · {sr['role_zh']}】{sr['summary'][:220]}"
                        for sr in run_obj["stage_results"]
                        if sr.get("summary")
                    ]
                    run_obj["final_summary"] = "\n\n".join(summaries) or "总控拆卡与全阶段流水线执行完毕。"

                push_notification({
                    "kind": "supervisor_done",
                    "ok": True,
                    "fallback": False,
                    "item_id": created_ids[-1],
                    "role_zh": f"总控 AI ({sup_label})",
                    "message": f"🎉 总控「{sup_label}」已完成全部 {len(created_ids)} 张任务卡的设计、编码与审查，请验收！",
                })
            except Exception as exc:
                logger.warning("Supervisor planner run #%s failed: %s", plan_run_id, exc)
                self._append_log(plan_run_id, f"❌ 总控流水线中断：{exc}")
                with self._lock:
                    if plan_run_id in self._runs:
                        self._runs[plan_run_id]["status"] = "failed"
                        self._runs[plan_run_id]["error"] = str(exc)
                        self._runs[plan_run_id]["finished_at"] = time.strftime("%H:%M:%S")
                push_notification({
                    "kind": "supervisor_error",
                    "ok": False,
                    "fallback": True,
                    "item_id": self._runs.get(plan_run_id, {}).get("item_id") or 0,
                    "role_zh": f"总控 AI ({sup_label})",
                    "message": f"⚠️ 总控后台流水线暂停：{exc}",
                })

        worker = threading.Thread(
            target=_planner_and_pipeline_worker,
            daemon=True,
            name=f"supervisor-planner-{plan_run_id}",
        )
        worker.start()

        if wait:
            worker.join(timeout=DEFAULT_STAGE_TIMEOUT_SEC * 6)

        snap = self.get_run(plan_run_id) or {}
        return {
            "success": True,
            "run_id": plan_run_id,
            "item_id": snap.get("item_id", 0),
            "item_ids": snap.get("created_item_ids", []),
            "project_id": project_id,
            "supervisor_tool": sup_label,
            "run": snap,
        }

    def _execute_pipeline_worker(
        self,
        run_id: int,
        db,
        item_id: int,
        project_dir: str,
        godot_version: str,
        auto_pipeline: bool,
        stage_timeout_sec: int,
        command_runner_override=None,
    ) -> None:
        with self._lock:
            self._runs[run_id]["status"] = "running"

        try:
            item = db.get_item(item_id)
            if not item:
                raise RuntimeError(f"卡片 #{item_id} 已不存在")

            self._execute_card_stages_inline(
                run_id=run_id,
                db=db,
                item_id=item_id,
                project_dir=project_dir,
                godot_version=godot_version,
                auto_pipeline=auto_pipeline,
                stage_timeout_sec=stage_timeout_sec,
                command_runner_override=command_runner_override,
            )

            if self._stop_flags.get(run_id):
                return

            final_item = db.get_item(item_id)
            final_st = (final_item.get("status_name") or final_item.get("status", "done")) if final_item else "done"
            with self._lock:
                run_obj = self._runs[run_id]
                run_obj["status"] = "completed"
                run_obj["current_stage"] = final_st
                run_obj["finished_at"] = time.strftime("%H:%M:%S")
                summaries = [
                    f"【{sr['role_zh']}】{sr['summary'][:240]}"
                    for sr in run_obj["stage_results"]
                    if sr.get("summary")
                ]
                run_obj["final_summary"] = "\n\n".join(summaries) or "全部阶段已静默执行完毕。"

            push_notification({
                "kind": "supervisor_done",
                "ok": True,
                "fallback": False,
                "item_id": item_id,
                "role_zh": "总控流水线",
                "message": f"🎉 卡片 #{item_id}《{item['title']}》后台一条龙执行完毕（当前状态：{STATUS_LABELS_ZH.get(final_st, final_st)}），请验收！",
            })

        except Exception as exc:
            logger.warning("Supervisor pipeline run #%s failed: %s", run_id, exc)
            self._append_log(run_id, f"❌ 流水线中断：{exc}")
            with self._lock:
                if run_id in self._runs:
                    self._runs[run_id]["status"] = "failed"
                    self._runs[run_id]["error"] = str(exc)
                    self._runs[run_id]["finished_at"] = time.strftime("%H:%M:%S")
            push_notification({
                "kind": "supervisor_error",
                "ok": False,
                "fallback": True,
                "item_id": item_id,
                "role_zh": "总控流水线",
                "message": f"⚠️ 卡片 #{item_id} 后台流水线遇到问题已暂停：{exc}",
            })

    def _execute_card_stages_inline(
        self,
        run_id: int,
        db,
        item_id: int,
        project_dir: str,
        godot_version: str,
        auto_pipeline: bool,
        stage_timeout_sec: int,
        command_runner_override=None,
    ) -> None:
        """Drive a single card through `todo -> in_progress -> review -> done`."""
        review_reject_count = 0
        runners_map = detect_headless_runners()
        cfg = load_console_config()
        fallback_sup_app = (cfg.get("supervisor_app") or "").strip()

        item = db.get_item(item_id)
        if not item:
            raise RuntimeError(f"卡片 #{item_id} 已不存在")
        if (item.get("status_name") or item.get("status")) == "backlog":
            db.set_status(item_id, "todo")
            item = db.get_item(item_id)

        max_steps = 6
        step_num = 0

        while step_num < max_steps:
            if self._stop_flags.get(run_id):
                self._append_log(run_id, "⏹ 流水线已按指令停止。")
                return

            item = db.get_item(item_id)
            if not item:
                raise RuntimeError(f"卡片 #{item_id} 已删除")

            stage = item.get("status_name") or item.get("status")
            if stage in ("done", "closed"):
                self._append_log(run_id, f"✅ 卡片 #{item_id} 已到达「{STATUS_LABELS_ZH.get(stage, stage)}」状态！")
                break

            if stage not in PIPELINE_STAGES:
                self._append_log(run_id, f"ℹ️ 当前状态列 `{stage}` 不在自动流水线范围内，停止流转。")
                break

            step_num += 1
            role = get_role_for_status(stage)
            if not role:
                next_st = self._next_stage_after(stage)
                self._append_log(run_id, f"⏭ 状态列 `{stage}` 未绑定角色，自动推进至 `{next_st}`。")
                db.set_status(item_id, next_st)
                if not auto_pipeline:
                    break
                continue

            runner = resolve_runner_for_app(
                role.get("desktop_app", ""),
                runners=runners_map,
                fallback_app=fallback_sup_app,
            )
            if not runner.get("available") and command_runner_override is None:
                err_msg = runner.get("note") or f"角色「{role['title_zh']}」绑定的工具 `{role.get('desktop_app')}` 未在本机检测到可执行程序。"
                self._append_log(run_id, f"❌ {err_msg}")
                raise RuntimeError(err_msg)

            tool_display = runner.get("label") or role.get("desktop_app") or "AI 引擎"
            with self._lock:
                self._runs[run_id]["current_stage"] = stage
                self._runs[run_id]["current_role_zh"] = role["title_zh"]
                self._runs[run_id]["current_tool"] = tool_display

            if runner.get("note"):
                self._append_log(run_id, f"💡 {runner['note']}")

            self._append_log(
                run_id,
                f"🚀 卡片 #{item_id} · 阶段 [{STATUS_LABELS_ZH.get(stage, stage)}]：正在后台调动「{role['title_zh']}」({tool_display})...",
            )
            push_notification({
                "kind": "supervisor_stage",
                "ok": True,
                "fallback": False,
                "item_id": item_id,
                "role_id": role["id"],
                "role_zh": role["title_zh"],
                "message": f"👑 总控后台派单：卡片 #{item_id} 正在由「{role['title_zh']}」({tool_display}) 静默执行...",
            })

            linked_files = db.get_item_files(item_id)
            scene_files = [
                f["file_path"]
                for f in linked_files
                if str(f.get("file_path", "")).lower().endswith((".tscn", ".tres", ".uid"))
            ]
            if scene_files:
                lock_res = db.lock_files(
                    project_id=item["project_id"],
                    file_paths=scene_files,
                    role_id=role["id"],
                    item_id=item_id,
                )
                if lock_res.get("conflict"):
                    raise RuntimeError(lock_res.get("error") or "检测到场景文件锁冲突，总控已暂停该卡片以避免覆盖。")

            decisions = db.get_item_decisions(item_id)
            all_updates = db.get_updates(item["project_id"], limit=30)
            card_updates = [
                u for u in all_updates
                if not u.get("item_ids") or item_id in (u.get("item_ids") or [])
            ]

            prompt_text = build_stage_task_prompt(
                role=role,
                item=item,
                decisions=decisions,
                recent_updates=card_updates,
                project_dir=project_dir,
                godot_version=godot_version,
                stage=stage,
            )

            dispatch_dir = Path(project_dir) / ".agents" / "dispatch"
            dispatch_dir.mkdir(parents=True, exist_ok=True)
            prompt_file = dispatch_dir / f"card_{item_id}_{stage}_{role['id']}.md"
            prompt_file.write_text(prompt_text, encoding="utf-8")

            updates_before = db.get_updates(item["project_id"], limit=1)
            last_update_id_before = updates_before[0]["id"] if updates_before else 0

            rc, output_text = self._run_single_agent(
                run_id=run_id,
                runner=runner,
                prompt_text=prompt_text,
                prompt_file=prompt_file,
                project_dir=project_dir,
                model_note=role.get("model_note", ""),
                timeout_sec=stage_timeout_sec,
                command_runner_override=command_runner_override,
            )

            if self._stop_flags.get(run_id):
                return

            db.unlock_files(
                project_id=item["project_id"],
                role_id=role["id"],
                item_id=item_id,
                force=True,
            )

            if rc != 0:
                tail = (output_text or "").strip()[-400:]
                raise RuntimeError(
                    f"「{role['title_zh']}」({tool_display}) 后台进程退出码异常 (code={rc})：{tail or '无输出'}"
                )

            summary_snippet = self._clean_agent_output(output_text)

            updates_after = db.get_updates(item["project_id"], limit=1)
            last_update_id_after = updates_after[0]["id"] if updates_after else 0
            if last_update_id_after == last_update_id_before and summary_snippet:
                db.add_update(
                    project_id=item["project_id"],
                    content=f"【{role['title_zh']} ({tool_display}) · 后台自动完成】\n{summary_snippet[:1200]}",
                    item_ids=[item_id],
                )
            if stage == "todo" and summary_snippet and len(db.get_item_decisions(item_id)) == len(decisions):
                db.add_decision(
                    item_id=item_id,
                    choice=f"{role['title_zh']}架构方案：{summary_snippet[:280]}",
                    rationale="总控流水线自动沉淀的阶段方案摘要",
                )

            with self._lock:
                self._runs[run_id]["stage_results"].append({
                    "item_id": item_id,
                    "stage": stage,
                    "role_id": role["id"],
                    "role_zh": role["title_zh"],
                    "tool": tool_display,
                    "summary": summary_snippet[:800],
                })

            refreshed_item = db.get_item(item_id)
            current_after_agent = (refreshed_item.get("status_name") or refreshed_item.get("status")) if refreshed_item else stage

            if stage == "review" and re.search(r"\[VERDICT:\s*REJECT\]", output_text or "", re.IGNORECASE):
                if review_reject_count < MAX_REVIEW_RETRIES:
                    review_reject_count += 1
                    self._append_log(
                        run_id,
                        f"⚠️ 代码质量审查发现需修复问题，总控自动将卡片 #{item_id} 打回 `开发中 (in_progress)` 进行第 {review_reject_count} 轮自动返修！",
                    )
                    db.set_status(item_id, "in_progress")
                    if not auto_pipeline:
                        break
                    continue
                else:
                    self._append_log(run_id, "⚠️ 审查仍存在待确认项，保留在 `review` 列供人工核验。")
                    break

            if current_after_agent == stage:
                next_st = self._next_stage_after(stage)
                db.set_status(item_id, next_st)
                self._append_log(
                    run_id,
                    f"✓ 「{role['title_zh']}」已完成，卡片 #{item_id} 自动流转：`{stage}` → `{next_st}`",
                )
            else:
                self._append_log(
                    run_id,
                    f"✓ 「{role['title_zh']}」已通过 MCP 将卡片流转至 `{current_after_agent}`",
                )

            if not auto_pipeline:
                break

    def _run_single_agent(
        self,
        run_id: int,
        runner: Dict[str, Any],
        prompt_text: str,
        prompt_file: Path,
        project_dir: str,
        model_note: str,
        timeout_sec: int,
        command_runner_override=None,
    ) -> Tuple[int, str]:
        """Run one headless CLI invocation without opening any visible console window."""
        if command_runner_override is not None:
            return command_runner_override(runner, prompt_text, prompt_file, project_dir, model_note)

        cmd, stdin_payload = _build_command_and_stdin(
            runner=runner,
            prompt_text=prompt_text,
            prompt_file=prompt_file,
            project_dir=project_dir,
            model_note=model_note,
        )

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        # Anti-recursion guard: prevent spawned worker agents from acting as top-level Supervisor again
        env["KANBAN_SUPERVISOR_SUBTASK"] = "1"
        env["KANBAN_AGENT_ROLE"] = "worker"

        proc = subprocess.Popen(
            cmd,
            cwd=project_dir if os.path.isdir(project_dir) else None,
            stdin=subprocess.PIPE if stdin_payload is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        with self._lock:
            self._procs[run_id] = proc

        collected: List[str] = []
        try:
            if stdin_payload is not None and proc.stdin is not None:
                try:
                    proc.stdin.write(stdin_payload)
                    proc.stdin.close()
                except Exception as exc:
                    logger.debug("Subprocess stdin write closed early: %s", exc)

            start_ts = time.time()
            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    line = raw_line.rstrip("\r\n")
                    collected.append(line)
                    stripped = line.strip()
                    if stripped and len(stripped) <= 180:
                        self._append_log(run_id, f"  │ {stripped}")
                    if time.time() - start_ts > timeout_sec:
                        proc.kill()
                        raise TimeoutError(f"单阶段执行超过 {timeout_sec} 秒超时上限")

            proc.wait(timeout=15)
            return proc.returncode or 0, "\n".join(collected)
        finally:
            with self._lock:
                self._procs.pop(run_id, None)

    @staticmethod
    def _next_stage_after(stage: str) -> str:
        order = ["backlog", "todo", "in_progress", "review", "done"]
        if stage in order:
            idx = order.index(stage)
            if idx + 1 < len(order):
                return order[idx + 1]
        return "done"

    @staticmethod
    def _clean_agent_output(text: str) -> str:
        if not text:
            return ""
        cleaned = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", text).strip()
        if len(cleaned) > 1600:
            return cleaned[-1600:]
        return cleaned


# Singleton orchestrator shared across Flask Web UI, CLI, and MCP tools
SUPERVISOR = SupervisorOrchestrator()
