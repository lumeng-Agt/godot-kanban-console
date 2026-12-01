"""Unit tests for Godot 4 Multi-Agent Console incremental features:
1. File anti-conflict locks (`lock_files`, `unlock_files`, `list_locked_files`, `.tscn`/`.tres`/`.uid` link auto-lock, timeout auto-release, Web force unlock)
2. GodotPrompter integration & role-to-column binding (max-1 exclusive Godot MCP, kickoff prompt generation, JSON/TOML MCP config snippets)
3. Desktop window wakeup module (default OFF, graceful degradation without crash, Web notification queue)
"""

from __future__ import annotations

import json
import time
from unittest.mock import patch

import pytest

from kanban_mcp.core import KanbanDB, KanbanMCPServer
from kanban_mcp.db.sqlite_backend import SQLiteBackend
from kanban_mcp.godot_console import (
    generate_mcp_configs,
    get_notifications_since,
    load_console_config,
    prepare_godot_prompter,
    save_console_config,
    scan_godot_roles,
)
from kanban_mcp.setup import auto_migrate
from kanban_mcp.window_wakeup import wake_desktop_window


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Provide an isolated SQLite DB, config file, and fake GodotPrompter home."""
    db_file = tmp_path / "test_kanban.db"
    cfg_file = tmp_path / "godot_console_config.json"
    gp_home = tmp_path / ".godot-prompter"
    (gp_home / "agents").mkdir(parents=True)
    (gp_home / "skills" / "godot-architecture").mkdir(parents=True)
    (gp_home / "skills" / "godot-architecture" / "SKILL.md").write_text(
        "---\nname: godot-architecture\n---\nArchitecture skill body\n",
        encoding="utf-8",
    )

    for role_id, desc in [
        ("godot-game-architect", "Architect role body from GodotPrompter"),
        ("godot-game-dev", "Developer role body from GodotPrompter"),
        ("godot-code-reviewer", "Reviewer role body from GodotPrompter"),
    ]:
        (gp_home / "agents" / f"{role_id}.md").write_text(
            f"---\nname: {role_id}\n---\n{desc}\n",
            encoding="utf-8",
        )

    godot_proj = tmp_path / "sample-godot-game"
    godot_proj.mkdir()
    (godot_proj / "project.godot").write_text(
        '[application]\nconfig/name="太空地铁模拟"\nconfig/features=PackedStringArray("4.4", "Forward Plus")\n',
        encoding="utf-8",
    )

    monkeypatch.setenv("KANBAN_BACKEND", "sqlite")
    monkeypatch.setenv("KANBAN_SQLITE_PATH", str(db_file))
    monkeypatch.setenv("KANBAN_GODOT_CONFIG_PATH", str(cfg_file))
    monkeypatch.setenv("GODOT_PROMPTER_HOME", str(gp_home))

    backend = SQLiteBackend(db_path=str(db_file))
    auto_migrate(backend)
    db = KanbanDB(backend=backend)
    yield {
        "tmp_path": tmp_path,
        "db": db,
        "backend": backend,
        "godot_proj": godot_proj,
        "gp_home": gp_home,
        "cfg_file": cfg_file,
    }
    backend.close()


class TestSceneFileLocks:
    """Test `.tscn` / `.tres` / `.uid` advisory locks, MCP tools, expiry, and Web force unlock."""

    def test_lock_conflict_and_unlock_lifecycle(self, isolated_env):
        db = isolated_env["db"]
        proj_dir = str(isolated_env["godot_proj"])
        pid = db.ensure_project(proj_dir, "太空地铁模拟")

        card1 = db.create_item(pid, "feature", "设计地铁站主场景", status_name="in_progress")
        card2 = db.create_item(pid, "issue", "修复站台灯光闪烁", status_name="in_progress")

        # Role A locks `res://scenes/station_main.tscn`
        res_ok = db.lock_files(
            project_id=pid,
            file_paths=["res://scenes/station_main.tscn", "resources/theme.tres"],
            role_id="godot-game-dev",
            item_id=card1,
            timeout_minutes=30,
        )
        assert res_ok["success"] is True
        assert res_ok["conflict"] is False
        assert len(res_ok["locked_files"]) == 2

        # Role B tries to lock the same normalized path `scenes/station_main.tscn` -> conflict!
        res_conflict = db.lock_files(
            project_id=pid,
            file_paths=["scenes/station_main.tscn"],
            role_id="godot-ui-designer",
            item_id=card2,
        )
        assert res_conflict["success"] is False
        assert res_conflict["conflict"] is True
        assert "godot-game-dev" in res_conflict["error"]
        assert f"#{card1}" in res_conflict["error"]
        assert len(res_conflict["conflicts"]) == 1

        # Listing locked files returns both locks with card metadata
        listed = db.list_locked_files(pid)
        assert len(listed) == 2
        locked_paths = {entry["file_path"] for entry in listed}
        assert locked_paths == {"scenes/station_main.tscn", "resources/theme.tres"}

        # Non-owner cannot unlock without force=True
        denied = db.unlock_files(
            project_id=pid,
            file_paths=["scenes/station_main.tscn"],
            role_id="godot-ui-designer",
            force=False,
        )
        assert denied["unlocked_count"] == 0
        assert len(db.list_locked_files(pid)) == 2

        # Owner unlocks cleanly
        released = db.unlock_files(
            project_id=pid,
            role_id="godot-game-dev",
            item_id=card1,
        )
        assert released["success"] is True
        assert released["unlocked_count"] == 2
        assert len(db.list_locked_files(pid)) == 0

    def test_link_file_auto_locks_tscn_and_blocks_conflicting_card(self, isolated_env):
        db = isolated_env["db"]
        pid = db.ensure_project(str(isolated_env["godot_proj"]), "太空地铁模拟")
        card1 = db.create_item(pid, "feature", "搭建列车编组界面", status_name="in_progress")
        card2 = db.create_item(pid, "todo", "调整列车 HUD 字体", status_name="todo")

        link1 = db.link_file(card1, "res://ui/train_hud.tscn")
        assert link1["success"] is True
        assert len(db.list_locked_files(pid)) == 1

        # Second card attempting to link the same `.tscn` is rejected with clear conflict details
        link2 = db.link_file(card2, "ui/train_hud.tscn")
        assert link2["success"] is False
        assert link2.get("conflict") is True
        assert f"#{card1}" in link2["error"]

        # Completing card1 (`done`) auto-releases its scene locks
        db.set_status(card1, "done")
        assert len(db.list_locked_files(pid)) == 0

    def test_expired_locks_auto_release(self, isolated_env):
        db = isolated_env["db"]
        pid = db.ensure_project(str(isolated_env["godot_proj"]), "太空地铁模拟")
        card1 = db.create_item(pid, "feature", "旧任务持锁超时")
        card2 = db.create_item(pid, "feature", "新任务接手场景")

        db.lock_files(pid, ["scenes/world.tscn"], role_id="godot-game-dev", item_id=card1)
        # Simulate lock expiration in the database
        with db._db_cursor(commit=True) as cur:
            cur.execute(
                db._sql("UPDATE file_locks SET expires_at_ts = %s WHERE project_id = %s"),
                (time.time() - 5.0, pid),
            )

        # Another role can immediately lock `scenes/world.tscn` after timeout
        reacquired = db.lock_files(
            pid,
            ["scenes/world.tscn"],
            role_id="godot-code-reviewer",
            item_id=card2,
        )
        assert reacquired["success"] is True
        assert reacquired["role_id"] == "godot-code-reviewer"
        assert reacquired["locked_files"] == ["scenes/world.tscn"]

    def test_mcp_server_registers_and_executes_lock_tools(self, isolated_env):
        server = KanbanMCPServer()
        assert "lock_files" in server.tools
        assert "unlock_files" in server.tools
        assert "list_locked_files" in server.tools

        proj_dir = str(isolated_env["godot_proj"])
        server.tools["set_current_project"]["function"](project_dir=proj_dir)
        created = server.tools["new_item"]["function"](
            item_type="feature",
            title="MCP 锁工具端到端测试",
        )
        item_id = created["item"]["id"]

        lock_res = server.tools["lock_files"]["function"](
            file_paths="scenes/level_01.tscn, resources/player_stats.tres",
            role_id="godot-game-dev",
            item_id=item_id,
        )
        assert lock_res["success"] is True
        assert len(lock_res["locked_files"]) == 2

        list_res = server.tools["list_locked_files"]["function"]()
        assert list_res["count"] == 2

        unlock_res = server.tools["unlock_files"]["function"](
            role_id="godot-game-dev",
            item_id=item_id,
        )
        assert unlock_res["unlocked_count"] == 2
        server.db._backend.close()


class TestGodotRoleConsoleAndWebEndpoints:
    """Test role binding, max-1 exclusive MCP enforcement, kickoff prompt, MCP snippets, and Flask APIs."""

    def test_exclusive_godot_mcp_enforces_at_most_one_role(self, isolated_env):
        cfg = save_console_config({
            "godot_project_dir": str(isolated_env["godot_proj"]),
            "roles": [
                {
                    "id": "godot-game-architect",
                    "bound_status": "todo",
                    "desktop_app": "Antigravity",
                    "model_note": "Gemini",
                    "window_keyword": "Antigravity",
                    "exclusive_godot_mcp": True,
                },
                {
                    "id": "godot-game-dev",
                    "bound_status": "in_progress",
                    "desktop_app": "Codex",
                    "model_note": "GPT-5",
                    "window_keyword": "Codex",
                    "exclusive_godot_mcp": True,  # Second True should be normalized away
                },
            ],
        })
        roles = scan_godot_roles()
        exclusive_holders = [r["id"] for r in roles if r["exclusive_godot_mcp"]]
        assert len(exclusive_holders) == 1
        assert cfg["exclusive_mcp_role"] == exclusive_holders[0]

    def test_prepare_godot_prompter_links_skills_and_writes_docs(self, isolated_env):
        db = isolated_env["db"]
        proj_path = isolated_env["godot_proj"]

        res = prepare_godot_prompter(str(proj_path), db=db)
        assert res["success"] is True
        assert (proj_path / ".agents" / "skills" / "godot-prompter").exists()
        assert (proj_path / "AGENTS.md").exists()
        assert (proj_path / "GEMINI.md").exists()
        agents_md = (proj_path / "AGENTS.md").read_text(encoding="utf-8")
        assert "Godot 4.4" in agents_md
        assert "Invoke the matching godot-prompter:* skill" in agents_md

        # Kickoff prompt includes GodotPrompter body + kanban-mcp file lock & advance rules
        dev_role = next(r for r in res["roles"] if r["id"] == "godot-game-dev")
        assert "Developer role body from GodotPrompter" in dev_role["kickoff_prompt"]
        assert "lock_files" in dev_role["kickoff_prompt"]
        assert "advance_status" in dev_role["kickoff_prompt"]

        # MCP config snippets contain JSON + TOML with absolute SQLite path
        snippets = generate_mcp_configs(db=db, godot_project_dir=str(proj_path))
        parsed_json = json.loads(snippets["json"])
        assert "kanban" in parsed_json["mcpServers"]
        assert parsed_json["mcpServers"]["kanban"]["env"]["KANBAN_BACKEND"] == "sqlite"
        assert "[mcp_servers.kanban]" in snippets["toml"]

    def test_default_auto_wakeup_off_and_graceful_window_fallback(self, isolated_env):
        cfg = load_console_config()
        assert cfg["auto_wakeup_enabled"] is False

        # Non-existent window keyword must never raise an exception
        wake_res = wake_desktop_window("__NON_EXISTENT_WINDOW_KEYWORD_99999__")
        assert wake_res["ok"] is False
        assert wake_res["fallback"] is True
        assert wake_res.get("message")

    def test_web_console_routes_and_force_unlock(self, isolated_env):
        import kanban_mcp.web as web_mod

        db = isolated_env["db"]
        proj_dir = str(isolated_env["godot_proj"])
        pid = db.ensure_project(proj_dir, "太空地铁模拟")
        card_id = db.create_item(pid, "feature", "玩家列车调度面板", status_name="todo")
        db.lock_files(pid, ["scenes/dispatch.tscn"], role_id="godot-game-dev", item_id=card_id)

        with patch.object(web_mod, "db", db):
            client = web_mod.app.test_client()

            # 1. Chinese board renders Godot Role Console + file lock badge
            resp = client.get(f"/?project={pid}")
            assert resp.status_code == 200
            html = resp.data.decode("utf-8")
            assert "Godot 角色控制台" in html
            assert "dispatch.tscn" in html

            # 2. `/api/godot/state` returns roles, config, locks, and MCP snippets
            state_resp = client.get(f"/api/godot/state?project={pid}")
            assert state_resp.status_code == 200
            state_data = state_resp.get_json()
            assert state_data["success"] is True
            assert state_data["config"]["auto_wakeup_enabled"] is False
            assert len(state_data["locks"]) == 1

            # 3. Force unlock from Web UI `/api/locks/unlock`
            unlock_resp = client.post(
                "/api/locks/unlock",
                json={"project_id": pid, "file_paths": ["scenes/dispatch.tscn"]},
            )
            assert unlock_resp.status_code == 200
            assert unlock_resp.get_json()["unlocked_count"] == 1
            assert len(db.list_locked_files(pid)) == 0

            # 4. Status transition queues notification banner safely without crashing
            seq_before, _ = get_notifications_since(0)
            move_resp = client.post(
                f"/api/items/{card_id}/status",
                json={"status": "in_progress"},
            )
            assert move_resp.status_code == 200
            notif_resp = client.get(f"/api/godot/notifications?after_seq={seq_before}")
            assert notif_resp.status_code == 200
            events = notif_resp.get_json()["notifications"]
            assert any(ev.get("item_id") == card_id and ev.get("new_status") == "in_progress" for ev in events)


class TestSupervisorAutoDispatchPipeline:
    """Test Mode A+1 Supervisor silent background pipeline, review auto-retry, MCP tools, and Web APIs."""

    def test_end_to_end_pipeline_todo_to_done(self, isolated_env):
        from kanban_mcp.supervisor import SupervisorOrchestrator

        db = isolated_env["db"]
        proj_dir = str(isolated_env["godot_proj"])
        save_console_config({"godot_project_dir": proj_dir})

        sup = SupervisorOrchestrator()
        invoked_stages = []

        def fake_runner(runner, prompt_text, prompt_file, p_dir, model_note):
            assert prompt_file.exists()
            if "todo 阶段" in prompt_text:
                invoked_stages.append("todo")
                return 0, "## 架构设计结论\n新增 StationBroadcast.gd 挂载于主站台节点。"
            if "in_progress 阶段" in prompt_text:
                invoked_stages.append("in_progress")
                assert "StationBroadcast.gd" in prompt_text  # Developer receives Architect's decision!
                return 0, "## 开发改动摘要\n已实现 scripts/station_broadcast.gd 并完成信号绑定。"
            invoked_stages.append("review")
            assert "station_broadcast.gd" in prompt_text  # Reviewer receives Developer's summary!
            return 0, "代码结构清晰，无空指针隐患。\n[VERDICT: PASS]"

        res = sup.dispatch_requirement(
            db=db,
            requirement="为地铁站增加列车进站语音与文字广播提示",
            title="列车进站广播系统",
            project_dir=proj_dir,
            wait=True,
            command_runner_override=fake_runner,
        )
        assert res["success"] is True
        run = sup.get_run(res["run_id"])
        assert run["status"] == "completed"
        assert invoked_stages == ["todo", "in_progress", "review"]

        final_card = db.get_item(res["item_id"])
        assert final_card["status_name"] == "done"
        assert len(db.get_item_decisions(res["item_id"])) >= 1

    def test_review_reject_triggers_auto_fix_round(self, isolated_env):
        from kanban_mcp.supervisor import SupervisorOrchestrator

        db = isolated_env["db"]
        proj_dir = str(isolated_env["godot_proj"])
        save_console_config({"godot_project_dir": proj_dir})

        sup = SupervisorOrchestrator()
        calls = []

        def fake_runner_with_one_reject(runner, prompt_text, prompt_file, p_dir, model_note):
            if "todo 阶段" in prompt_text:
                calls.append("todo")
                return 0, "## 架构设计结论\n设计客流热力图层。"
            if "in_progress 阶段" in prompt_text:
                calls.append("in_progress")
                return 0, f"## 开发改动摘要\n第 {calls.count('in_progress')} 次提交热力图脚本。"
            calls.append("review")
            if calls.count("review") == 1:
                return 0, "发现 _ready 中未判空节点引用。\n[VERDICT: REJECT]"
            return 0, "判空已修复，验证通过。\n[VERDICT: PASS]"

        res = sup.dispatch_requirement(
            db=db,
            requirement="实现站台客流热力图渲染",
            project_dir=proj_dir,
            wait=True,
            command_runner_override=fake_runner_with_one_reject,
        )
        assert res["success"] is True
        assert calls == ["todo", "in_progress", "review", "in_progress", "review"]
        assert db.get_item(res["item_id"])["status_name"] == "done"

    def test_supervisor_mcp_tools_and_web_routes(self, isolated_env):
        import kanban_mcp.web as web_mod

        server = KanbanMCPServer()
        for tool_name in (
            "get_godot_console_roles",
            "dispatch_requirement_pipeline",
            "dispatch_card_pipeline",
            "get_supervisor_runs",
        ):
            assert tool_name in server.tools

        roles_info = server.tools["get_godot_console_roles"]["function"]()
        assert roles_info["success"] is True
        assert "headless_runners" in roles_info
        server.db._backend.close()

        db = isolated_env["db"]
        pid = db.ensure_project(str(isolated_env["godot_proj"]), "太空地铁模拟")
        with patch.object(web_mod, "db", db):
            client = web_mod.app.test_client()
            resp = client.get(f"/?project={pid}")
            assert resp.status_code == 200
            assert "总控自动派单" in resp.data.decode("utf-8")

            runs_resp = client.get("/api/supervisor/runs")
            assert runs_resp.status_code == 200
            assert runs_resp.get_json()["success"] is True


    def test_any_ai_tool_as_supervisor_planner_multi_card(self, isolated_env):
        """Verify Codex / DeepSeek Harness / custom CLI can act as Supervisor planner to split & run cards."""
        from kanban_mcp.supervisor import SupervisorOrchestrator, _build_command_and_stdin, resolve_runner_for_app

        db = isolated_env["db"]
        proj_dir = str(isolated_env["godot_proj"])
        save_console_config({"godot_project_dir": proj_dir, "supervisor_app": "DeepSeek Harness"})

        # Verify custom CLI placeholder template resolution
        fake_custom_runner = {
            "id": "custom",
            "label": "自定义工具 (my-harness)",
            "available": True,
            "binary": "my-harness",
            "extra_args": ["run", "--task", "{prompt_file}", "--cwd", "{project_dir}"],
        }
        cmd, stdin_txt = _build_command_and_stdin(
            fake_custom_runner,
            "hello prompt",
            isolated_env["godot_proj"] / "task.md",
            proj_dir,
            "v1",
        )
        assert "run" in cmd and "--task" in cmd
        assert stdin_txt is None

        sup = SupervisorOrchestrator()
        invocations = []

        def fake_multi_tool_runner(runner, prompt_text, prompt_file, p_dir, model_note):
            if "总控拆卡与统筹规划" in prompt_text:
                invocations.append(("planner", runner.get("requested_app") or runner.get("id")))
                plan_json = json.dumps(
                    {
                        "cards": [
                            {
                                "title": "发车时刻表数据层",
                                "description": "新增列车时刻表资源结构",
                                "initial_decision": "使用 Resource 子类存储时刻表",
                            },
                            {
                                "title": "站台倒计时电子屏 UI",
                                "description": "在站台顶部显示下一班车倒计时",
                                "initial_decision": "通过信号订阅时刻表更新",
                            },
                        ]
                    },
                    ensure_ascii=False,
                )
                return 0, f"已分析项目结构，拆分为两张无冲突卡片：\n```json\n{plan_json}\n```"
            if "todo 阶段" in prompt_text:
                invocations.append(("todo", prompt_file.name))
                return 0, "## 架构设计结论\n按总控边界细化节点树。"
            if "in_progress 阶段" in prompt_text:
                invocations.append(("in_progress", prompt_file.name))
                return 0, "## 开发改动摘要\n已完成脚本编写。"
            invocations.append(("review", prompt_file.name))
            return 0, "[VERDICT: PASS]"

        res = sup.dispatch_requirement(
            db=db,
            requirement="实现地铁发车时刻表与站台倒计时电子屏",
            project_dir=proj_dir,
            use_configured_supervisor=True,
            wait=True,
            command_runner_override=fake_multi_tool_runner,
        )
        assert res["success"] is True
        run = sup.get_run(res["run_id"])
        assert run["status"] == "completed"
        assert len(run["created_item_ids"]) == 2
        assert invocations[0][0] == "planner"
        for cid in run["created_item_ids"]:
            assert db.get_item(cid)["status_name"] == "done"

    def test_subtask_recursion_guard_and_zero_mcp_cli(self, isolated_env, monkeypatch, capsys):
        """Verify KANBAN_SUPERVISOR_SUBTASK=1 blocks infinite recursion and kanban-supervisor CLI works."""
        from kanban_mcp.supervisor import SUPERVISOR
        from kanban_mcp.supervisor_cli import main as cli_main

        db = isolated_env["db"]
        proj_dir = str(isolated_env["godot_proj"])
        prepare_godot_prompter(proj_dir, db=db)

        # Tool-agnostic docs written to AGENTS.md, CLAUDE.md, GEMINI.md, and .agents/skills
        for doc_name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
            content = (isolated_env["godot_proj"] / doc_name).read_text(encoding="utf-8")
            assert "Multi-Agent Kanban Supervisor (All AI Tools)" in content
            assert "DeepSeek Harness" in content
            assert "Codex" in content
        assert (isolated_env["godot_proj"] / ".agents" / "skills" / "godot-kanban-supervisor" / "SKILL.md").exists()

        # Zero-MCP CLI `status` works without web server
        monkeypatch.setenv("KANBAN_NO_WEB_BRIDGE", "1")
        rc = cli_main(["status"])
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["success"] is True
        assert "headless_runners" in out

        # Anti-recursion guard blocks worker from re-dispatching
        monkeypatch.setenv("KANBAN_SUPERVISOR_SUBTASK", "1")
        blocked = SUPERVISOR.dispatch_requirement(db=db, requirement="递归测试", project_dir=proj_dir)
        assert blocked["success"] is False
        assert "KANBAN_SUPERVISOR_SUBTASK" in blocked["error"]
        rc_cli = cli_main(["dispatch", "递归测试"])
        assert rc_cli == 1
        capsys.readouterr()
