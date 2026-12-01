# 🎮 Godot 4 多智能体协作看板控制台 (`godot-kanban-console`)

面向桌面端与本地 AI 编程工具的 **Godot 4 多智能体可视化协作看板与总控自动派发控制台**（全简体中文界面）。

本项目基于开源项目 [`multidimensionalcats/kanban-mcp`](https://github.com/multidimensionalcats/kanban-mcp)（MIT License）增量二次开发，完整保留原有 40+ MCP 工具与 SQLite / MySQL 存储迁移架构，并深度融合 [`GodotPrompter`](https://github.com/jame581/GodotPrompter) 的 9 大专业角色与 59 项 Godot 4 领域技能。

---

## ✨ 核心特性

1. **🤖 GodotPrompter 一键集成与角色绑定面板**
   - 一键克隆/更新 `GodotPrompter` 至 `~/.godot-prompter`，自动将技能库软链（Windows 无管理员权限时自动降级为目录联接或复制）至 `<Godot项目>/.agents/skills/godot-prompter`，并增量生成 `AGENTS.md` / `GEMINI.md` 规范。
   - 自动扫描 9 个 Godot 专家角色（系统架构师、核心玩法开发、代码审查员、UI 设计师、着色器专家、C# 工程师等），自由绑定到看板状态列（`todo` / `in_progress` / `review`）及对应 AI 软件与模型。
   - **独占 Godot MCP 写权限单选保护**：前后端强制最多允许 1 个角色勾选独占场景写权限。
   - 一键复制各角色的完整开场提示词，以及带当前虚拟环境绝对路径的 JSON / TOML MCP 配置。

2. **👑 零绑定的通用总控 AI 自动派单（A + 1 静默一条龙模式）**
   - 支持在任意 AI 软件（**Antigravity、OpenAI Codex、Claude Code、DeepSeek Harness `dsh`、Cursor、OpenCode** 等）或网页顶部输入框直接下达一句功能需求。
   - 总控自动读取看板绑定的角色与工具，在后台**静默无窗**调动各 AI 工具跑完 `todo（架构设计）→ in_progress（核心开发）→ review（质量审查）→ done（已完成）` 全流程，不抢占鼠标与键盘焦点；审查不通过时支持自动打回返修。
   - 内置免 MCP 通用命令行工具 `kanban-supervisor`，任何支持终端命令的 AI 工具无需配置 MCP 即可直接担任总控。

3. **🔒 `.tscn` / `.tres` / `.uid` 场景文件防冲突锁**
   - 新增带超时自动释放（默认 30 分钟）的文件防冲突锁表及 3 个 MCP 工具：`lock_files`、`unlock_files`、`list_locked_files`。
   - 多角色尝试并发锁定或关联同一 `.tscn` / `.tres` 场景资源时自动拦截并提示持锁角色与卡片编号；网页卡片实时展示锁徽章并支持一键强制解锁。

4. **🔔 可选桌面窗口自动唤醒（默认关闭，平滑降级）**
   - 支持按窗口标题关键字唤醒对应桌面端窗口（Windows Win32 / PowerShell，macOS AppleScript，Linux `xdotool`）；当窗口未打开或无系统权限时绝不报错崩溃，平滑降级为网页通知横幅与提示音。

---

## 🚀 快速启动（傻瓜式一键运行）

环境要求：**Python 3.10+**、**Git**。

### Windows
直接双击运行根目录下的 **`start.bat`**（或在终端执行）：
```bat
start.bat
```

### macOS / Linux
```bash
chmod +x start.sh
./start.sh
```

脚本会自动创建 `.venv` 虚拟环境、安装依赖、完成本地 SQLite 数据库初始化迁移，并在后台启动控制台且打开浏览器访问：
- **默认地址**：`http://127.0.0.1:5001`

---

## 🛠️ 挂载到桌面端 AI 软件（MCP 配置）

启动网页控制台后，点击顶部 **「一键复制 MCP 配置」** 即可自动生成你本机绝对路径的配置片段：

### 通用 JSON 格式（Claude / Antigravity / Cursor 等）
```json
{
  "mcpServers": {
    "kanban": {
      "command": "/path/to/godot-kanban-console/.venv/bin/kanban-mcp",
      "args": [],
      "env": {
        "KANBAN_BACKEND": "sqlite"
      }
    }
  }
}
```

### TOML 格式（OpenAI Codex `~/.codex/config.toml`）
```toml
[mcp_servers.kanban]
command = "/path/to/godot-kanban-console/.venv/bin/kanban-mcp"
args = []

[mcp_servers.kanban.env]
KANBAN_BACKEND = "sqlite"
```

### 免 MCP 命令行总控（通杀任意 AI 工具）
```bash
# 查看当前看板角色与本机可用后台 AI 工具
kanban-supervisor status

# 一键派发需求并后台跑完 设计 -> 开发 -> 审查 全流程
kanban-supervisor dispatch "为游戏增加存档与读档界面" --title "存档读档系统" --wait
```

---

## 🧪 运行测试

```bash
pytest -q
```

---

## 📄 开源协议与致谢

- **License**: [MIT License](LICENSE)
- **Upstream Base**: [`multidimensionalcats/kanban-mcp`](https://github.com/multidimensionalcats/kanban-mcp)
- **Godot Specialist Prompts & Skills**: [`jame581/GodotPrompter`](https://github.com/jame581/GodotPrompter)
