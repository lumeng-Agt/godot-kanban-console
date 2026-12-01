/**
 * Godot 4 Desktop AI Multi-Agent Console Extension for kanban-mcp
 * Incremental frontend controller (Simplified Chinese):
 * 1. GodotPrompter one-click setup, role-to-column binding, exclusive MCP radio, kickoff prompt & MCP config copy
 * 2. .tscn / .tres / .uid file-lock badges & one-click force unlock
 * 3. Optional desktop window wakeup + audio/banner graceful fallback
 */

const godotConsoleState = {
    config: {
        godot_project_dir: '',
        godot_version: '4.4',
        auto_wakeup_enabled: false,
        exclusive_mcp_role: 'godot-game-dev',
        supervisor_app: '',
    },
    roles: [],
    mcpConfigs: { json: '', toml: '', cli: '', supervisor_prompt: '' },
    locks: [],
    statusOptions: {},
    lastNotificationSeq: 0,
    browsingPath: '',
    browsingParent: null,
};

function playNotificationChime() {
    try {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) return;
        const ctx = new AudioCtx();
        const now = ctx.currentTime;

        const playTone = (freq, startOffset, duration) => {
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.type = 'sine';
            osc.frequency.setValueAtTime(freq, now + startOffset);
            gain.gain.setValueAtTime(0.12, now + startOffset);
            gain.gain.exponentialRampToValueAtTime(0.001, now + startOffset + duration);
            osc.connect(gain);
            gain.connect(ctx.destination);
            osc.start(now + startOffset);
            osc.stop(now + startOffset + duration);
        };
        playTone(587.33, 0, 0.16);
        playTone(880.0, 0.15, 0.24);
    } catch (_) {
        // Ignore audio autoplay block
    }
}

async function copyTextToClipboard(text, successMsg) {
    try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(text);
        } else {
            const ta = document.createElement('textarea');
            ta.value = text;
            ta.style.position = 'fixed';
            ta.style.opacity = '0';
            document.body.appendChild(ta);
            ta.select();
            document.execCommand('copy');
            ta.remove();
        }
        if (typeof showToast === 'function') {
            showToast(successMsg || '已复制到剪贴板！', 'success');
        }
        return true;
    } catch (err) {
        if (typeof showToast === 'function') {
            showToast('复制失败，请手动选中复制', 'error');
        }
        return false;
    }
}

function showWakeupBanner(text, playSound = true) {
    const banner = document.getElementById('wakeup-banner');
    const msgEl = document.getElementById('wakeup-banner-text');
    if (!banner || !msgEl) return;
    msgEl.textContent = text;
    banner.classList.add('show');
    if (playSound) {
        playNotificationChime();
    }
}

function dismissWakeupBanner() {
    const banner = document.getElementById('wakeup-banner');
    if (banner) banner.classList.remove('show');
}

function toggleGodotConsolePanel(forceOpen = null) {
    const drawer = document.getElementById('godot-console-drawer');
    if (!drawer) return;
    const willOpen = forceOpen !== null ? forceOpen : !drawer.classList.contains('open');
    drawer.classList.toggle('open', willOpen);
    localStorage.setItem('godotConsoleOpen', willOpen ? '1' : '0');
}

async function loadGodotConsoleState() {
    try {
        const projQuery = typeof PROJECT_ID !== 'undefined' && PROJECT_ID ? `?project=${encodeURIComponent(PROJECT_ID)}` : '';
        const res = await fetch(`/api/godot/state${projQuery}`);
        if (!res.ok) return;
        const data = await res.json();
        godotConsoleState.config = data.config || godotConsoleState.config;
        godotConsoleState.roles = data.roles || [];
        godotConsoleState.mcpConfigs = data.mcp_configs || { json: '', toml: '' };
        godotConsoleState.locks = data.locks || [];
        godotConsoleState.statusOptions = data.status_options || {};
        godotConsoleState.lastNotificationSeq = data.notification_seq || 0;

        const dirInput = document.getElementById('godot-project-dir-input');
        if (dirInput && !dirInput.value) {
            dirInput.value = godotConsoleState.config.godot_project_dir || (typeof PROJECT_DIR !== 'undefined' ? PROJECT_DIR : '');
        }
        const infoEl = document.getElementById('godot-project-detect-msg');
        if (infoEl && data.project_info) {
            infoEl.textContent = data.project_info.message || '';
        }

        const autoChk = document.getElementById('global-auto-wakeup-toggle');
        if (autoChk) {
            autoChk.checked = !!godotConsoleState.config.auto_wakeup_enabled;
        }

        renderGodotRoleCards();
        updateLocksCountBadge();
        renderMcpSnippets();
        hydrateSupervisorSelector();
    } catch (err) {
        console.error('Failed to load Godot console state:', err);
    }
}

function renderGodotRoleCards() {
    const grid = document.getElementById('godot-roles-grid');
    if (!grid) return;

    const statusEntries = Object.entries(godotConsoleState.statusOptions);
    grid.innerHTML = '';

    godotConsoleState.roles.forEach((role, idx) => {
        const card = document.createElement('div');
        card.className = 'godot-role-card'
            + (role.bound_status ? ' bound-active' : '')
            + (role.exclusive_godot_mcp ? ' exclusive-mcp' : '');

        // Header
        const head = document.createElement('div');
        head.className = 'godot-role-head';
        const title = document.createElement('h4');
        title.textContent = `${role.title_zh}`;
        const mcpLabel = document.createElement('label');
        mcpLabel.style.cssText = 'display:inline-flex;align-items:center;gap:5px;font-size:12px;color:#86efac;cursor:pointer;';
        mcpLabel.title = '前端强制全团队最多勾选 1 个角色独占 Godot MCP 写权限，防止多软件同时改坏场景';
        const mcpRadio = document.createElement('input');
        mcpRadio.type = 'checkbox';
        mcpRadio.checked = !!role.exclusive_godot_mcp;
        mcpRadio.onchange = (e) => {
            const checked = e.target.checked;
            godotConsoleState.roles.forEach((r, i) => {
                r.exclusive_godot_mcp = (i === idx && checked);
            });
            godotConsoleState.config.exclusive_mcp_role = checked ? role.id : '';
            renderGodotRoleCards();
            if (checked && typeof showToast === 'function') {
                showToast(`已将「独占 Godot MCP 写权限」唯一授予：${role.title_zh}`, 'success');
            }
        };
        const mcpSpan = document.createElement('span');
        mcpSpan.textContent = '独占 Godot MCP 写权限';
        mcpLabel.appendChild(mcpRadio);
        mcpLabel.appendChild(mcpSpan);
        head.appendChild(title);
        head.appendChild(mcpLabel);
        card.appendChild(head);

        // Description
        const desc = document.createElement('div');
        desc.className = 'godot-role-desc';
        desc.textContent = role.summary_zh || '';
        card.appendChild(desc);

        // Fields grid
        const fields = document.createElement('div');
        fields.className = 'godot-role-fields';

        // 1. Bound status column
        const fStatus = document.createElement('div');
        fStatus.className = 'godot-mini-field full-row';
        const lStatus = document.createElement('label');
        lStatus.textContent = '绑定看板状态列';
        const selStatus = document.createElement('select');
        statusEntries.forEach(([val, labelZh]) => {
            const opt = document.createElement('option');
            opt.value = val;
            opt.textContent = labelZh;
            if ((role.bound_status || '') === val) opt.selected = true;
            selStatus.appendChild(opt);
        });
        selStatus.onchange = (e) => {
            godotConsoleState.roles[idx].bound_status = e.target.value;
            renderGodotRoleCards();
        };
        fStatus.appendChild(lStatus);
        fStatus.appendChild(selStatus);
        fields.appendChild(fStatus);

        // 2. Desktop / CLI AI Tool Name
        const fApp = document.createElement('div');
        fApp.className = 'godot-mini-field';
        const lApp = document.createElement('label');
        lApp.textContent = '绑定的 AI 工具 / 命令';
        const inpApp = document.createElement('input');
        inpApp.type = 'text';
        inpApp.placeholder = '如 Codex / DeepSeek Harness / Claude / 自定义CLI';
        inpApp.value = role.desktop_app || '';
        inpApp.oninput = (e) => {
            godotConsoleState.roles[idx].desktop_app = e.target.value;
        };
        fApp.appendChild(lApp);
        fApp.appendChild(inpApp);
        fields.appendChild(fApp);

        // 3. Model Note
        const fModel = document.createElement('div');
        fModel.className = 'godot-mini-field';
        const lModel = document.createElement('label');
        lModel.textContent = '模型备注';
        const inpModel = document.createElement('input');
        inpModel.type = 'text';
        inpModel.placeholder = '如 Gemini 4 / Claude 4.6';
        inpModel.value = role.model_note || '';
        inpModel.oninput = (e) => {
            godotConsoleState.roles[idx].model_note = e.target.value;
        };
        fModel.appendChild(lModel);
        fModel.appendChild(inpModel);
        fields.appendChild(fModel);

        // 4. Window Title Keyword
        const fWin = document.createElement('div');
        fWin.className = 'godot-mini-field full-row';
        const lWin = document.createElement('label');
        lWin.textContent = '桌面窗口标题关键字（用于唤醒匹配）';
        const inpWin = document.createElement('input');
        inpWin.type = 'text';
        inpWin.placeholder = '如 Antigravity、Codex、Cursor、DeepSeek';
        inpWin.value = role.window_keyword || '';
        inpWin.oninput = (e) => {
            godotConsoleState.roles[idx].window_keyword = e.target.value;
        };
        fWin.appendChild(lWin);
        fWin.appendChild(inpWin);
        fields.appendChild(fWin);

        card.appendChild(fields);

        // Footer actions
        const foot = document.createElement('div');
        foot.className = 'godot-role-foot';

        const copyPromptBtn = document.createElement('button');
        copyPromptBtn.className = 'console-btn primary sm';
        copyPromptBtn.textContent = '📑 一键复制开场指令';
        copyPromptBtn.onclick = async () => {
            await saveGodotConsoleConfig(true);
            const freshRole = godotConsoleState.roles.find(r => r.id === role.id) || role;
            await copyTextToClipboard(
                freshRole.kickoff_prompt || '',
                `已复制「${role.title_zh}」完整开场指令，可直接粘贴到桌面端软件新对话！`
            );
        };

        const wakeBtn = document.createElement('button');
        wakeBtn.className = 'console-btn warn sm';
        wakeBtn.textContent = '🔔 唤醒窗口查收任务';
        wakeBtn.onclick = () => triggerManualWakeup(role.id, '', role.window_keyword || role.desktop_app || '');

        foot.appendChild(copyPromptBtn);
        foot.appendChild(wakeBtn);
        card.appendChild(foot);

        grid.appendChild(card);
    });
}

async function prepareGodotPrompterOneClick() {
    const btn = document.getElementById('btn-prepare-godot');
    const dirInput = document.getElementById('godot-project-dir-input');
    const projDir = dirInput ? dirInput.value.trim() : '';

    if (btn) {
        btn.disabled = true;
        btn.textContent = '⏳ 正在同步技能库与挂载项目...';
    }
    try {
        const res = await fetch('/api/godot/prepare', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ godot_project_dir: projDir }),
        });
        const data = await res.json();
        if (!res.ok || !data.success) {
            if (typeof showToast === 'function') showToast(data.error || '准备 GodotPrompter 失败', 'error');
            return;
        }
        godotConsoleState.config = data.config || godotConsoleState.config;
        godotConsoleState.roles = data.roles || godotConsoleState.roles;
        godotConsoleState.mcpConfigs = data.mcp_configs || godotConsoleState.mcpConfigs;
        renderGodotRoleCards();
        renderMcpSnippets();

        const infoEl = document.getElementById('godot-project-detect-msg');
        if (infoEl && data.project_info) {
            infoEl.textContent = data.project_info.message || '';
        }

        if (typeof showToast === 'function') {
            showToast(data.message || 'GodotPrompter 一键准备完成！', 'success');
        }

        // If project was registered and we aren't viewing it yet, switch board to it
        if (data.project_id && (typeof PROJECT_ID === 'undefined' || PROJECT_ID !== data.project_id)) {
            setTimeout(() => {
                window.location.href = `/?project=${encodeURIComponent(data.project_id)}`;
            }, 900);
        }
    } catch (err) {
        if (typeof showToast === 'function') showToast(`请求异常：${err.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.textContent = '⚡ 一键准备 GodotPrompter';
        }
    }
}

async function saveGodotConsoleConfig(silent = false) {
    const dirInput = document.getElementById('godot-project-dir-input');
    const autoChk = document.getElementById('global-auto-wakeup-toggle');
    const exclusiveRole = (godotConsoleState.roles.find(r => r.exclusive_godot_mcp) || {}).id || '';

    const payload = {
        godot_project_dir: dirInput ? dirInput.value.trim() : godotConsoleState.config.godot_project_dir,
        auto_wakeup_enabled: autoChk ? autoChk.checked : false,
        exclusive_mcp_role: exclusiveRole,
        supervisor_app: getSelectedSupervisorApp(),
        roles: godotConsoleState.roles,
    };

    try {
        const res = await fetch('/api/godot/config', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (res.ok && data.success) {
            godotConsoleState.config = data.config;
            godotConsoleState.roles = data.roles || godotConsoleState.roles;
            godotConsoleState.mcpConfigs = data.mcp_configs || godotConsoleState.mcpConfigs;
            renderGodotRoleCards();
            renderMcpSnippets();
            if (!silent && typeof showToast === 'function') {
                showToast('角色绑定与控制台配置已保存！刷新看板列头即可生效。', 'success');
            }
            if (!silent && data.project_id && (!PROJECT_ID || PROJECT_ID !== data.project_id)) {
                window.location.href = `/?project=${encodeURIComponent(data.project_id)}`;
            }
        }
    } catch (err) {
        if (!silent && typeof showToast === 'function') {
            showToast(`保存配置失败：${err.message}`, 'error');
        }
    }
}

async function toggleGlobalAutoWakeup(checked) {
    godotConsoleState.config.auto_wakeup_enabled = checked;
    await saveGodotConsoleConfig(true);
    if (typeof showToast === 'function') {
        showToast(
            checked
                ? '已开启「自动唤醒桌面窗口」：卡片跨列流转时将自动激活目标软件发送“查收新任务”'
                : '已关闭「自动唤醒桌面窗口」：仅保留手动唤醒按钮',
            'success'
        );
    }
}

async function triggerManualWakeup(roleId = '', statusName = '', windowKeyword = '', itemId = null) {
    try {
        await copyTextToClipboard('查收新任务', '');
        const res = await fetch('/api/godot/wakeup', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                role_id: roleId,
                status: statusName,
                window_keyword: windowKeyword,
                item_id: itemId,
                prompt: '查收新任务',
            }),
        });
        const data = await res.json();
        const wk = data.wakeup || {};
        if (wk.ok) {
            if (typeof showToast === 'function') showToast(wk.message, 'success');
        } else {
            showWakeupBanner(`🔔 ${wk.message || '请手动切换到对应桌面端窗口粘贴“查收新任务”'}（指令已自动复制）`, true);
        }
    } catch (err) {
        showWakeupBanner(`🔔 无法自动激活桌面窗口（${err.message}），“查收新任务”已复制到剪贴板，请手动切换粘贴！`, true);
    }
}

/* ================= File Locks Management ================= */

function updateLocksCountBadge() {
    const badge = document.getElementById('header-locks-count');
    if (badge) {
        badge.textContent = String(godotConsoleState.locks.length || 0);
    }
}

function openLocksManagerModal() {
    renderLocksModalList();
    if (typeof openModal === 'function') openModal('locks-manager-modal');
}

function renderLocksModalList() {
    const container = document.getElementById('locks-manager-list');
    if (!container) return;

    if (!godotConsoleState.locks || godotConsoleState.locks.length === 0) {
        container.innerHTML = '<div class="empty-state" style="padding:20px;">当前没有被锁定的 .tscn / .tres / 脚本文件</div>';
        return;
    }

    container.innerHTML = '';
    godotConsoleState.locks.forEach((lk) => {
        const row = document.createElement('div');
        row.className = 'dir-browse-item';
        row.style.cursor = 'default';

        const left = document.createElement('div');
        const cardNote = lk.item_id ? `卡片 #${lk.item_id}（${lk.item_title || ''}）` : '未绑定卡片';
        left.innerHTML = `<div style="font-weight:600;color:#fde68a;">🔒 ${lk.file_path}</div>`
            + `<div style="font-size:12px;color:rgba(255,255,255,0.62);">持有角色：${lk.role_zh} · ${cardNote} · 剩余约 ${lk.remaining_minutes} 分钟自动释放</div>`;

        const btn = document.createElement('button');
        btn.className = 'unlock-inline-btn';
        btn.style.padding = '5px 10px';
        btn.textContent = '强制解锁';
        btn.onclick = () => forceUnlockByLockId(lk.id);

        row.appendChild(left);
        row.appendChild(btn);
        container.appendChild(row);
    });
}

async function forceUnlockByLockId(lockId) {
    try {
        const res = await fetch('/api/locks/unlock', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ lock_id: lockId }),
        });
        const data = await res.json();
        if (res.ok && data.success) {
            if (typeof showToast === 'function') showToast('已强制释放该文件锁！', 'success');
            window.location.reload();
        }
    } catch (err) {
        if (typeof showToast === 'function') showToast(`解锁失败：${err.message}`, 'error');
    }
}

async function forceUnlockItemFiles(itemId) {
    try {
        const res = await fetch('/api/locks/unlock', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ project_id: PROJECT_ID, item_id: itemId }),
        });
        const data = await res.json();
        if (res.ok && data.success) {
            if (typeof showToast === 'function') showToast(`已强制解除卡片 #${itemId} 的全部文件锁！`, 'success');
            window.location.reload();
        }
    } catch (err) {
        if (typeof showToast === 'function') showToast(`解锁失败：${err.message}`, 'error');
    }
}

/* ================= MCP Config Modal ================= */

function renderMcpSnippets() {
    const jsonPre = document.getElementById('mcp-json-snippet');
    const tomlPre = document.getElementById('mcp-toml-snippet');
    const cliPre = document.getElementById('mcp-cli-snippet');
    if (jsonPre) jsonPre.textContent = godotConsoleState.mcpConfigs.json || '';
    if (tomlPre) tomlPre.textContent = godotConsoleState.mcpConfigs.toml || '';
    if (cliPre) cliPre.textContent = godotConsoleState.mcpConfigs.cli || '';
}

async function copyUniversalSupervisorPrompt() {
    const text = godotConsoleState.mcpConfigs.supervisor_prompt || '';
    if (!text) {
        await loadGodotConsoleState();
    }
    await copyTextToClipboard(
        godotConsoleState.mcpConfigs.supervisor_prompt || '',
        '已复制「通用总控 AI 接管指令」，粘贴给 Codex / DeepSeek Harness / Claude / 任意 AI 工具即可接管看板！'
    );
}

function openMcpConfigModal() {
    renderMcpSnippets();
    if (typeof openModal === 'function') openModal('mcp-config-modal');
}

/* ================= Directory Browser Modal ================= */

async function openGodotDirPicker() {
    if (typeof openModal === 'function') openModal('godot-dir-modal');
    const cur = document.getElementById('godot-project-dir-input')?.value || '';
    await browseGodotDir(cur);
}

async function browseGodotDir(path = '') {
    try {
        const res = await fetch(`/api/godot/dirs?path=${encodeURIComponent(path || '')}`);
        const data = await res.json();
        godotConsoleState.browsingPath = data.current || '';
        godotConsoleState.browsingParent = data.parent;

        const curLabel = document.getElementById('godot-dir-current');
        if (curLabel) curLabel.textContent = godotConsoleState.browsingPath || '请选择磁盘分区';

        const listEl = document.getElementById('godot-dir-list');
        if (!listEl) return;
        listEl.innerHTML = '';

        if (!data.entries || data.entries.length === 0) {
            listEl.innerHTML = '<div style="padding:12px;color:rgba(255,255,255,0.5);">该目录下无子文件夹，可直接点击右下角「选定此目录」</div>';
            return;
        }

        data.entries.forEach((entry) => {
            const item = document.createElement('div');
            item.className = 'dir-browse-item';
            const left = document.createElement('span');
            left.textContent = `📁 ${entry.name}`;
            item.appendChild(left);
            if (entry.has_godot) {
                const tag = document.createElement('span');
                tag.style.cssText = 'background:rgba(34,197,94,0.2);color:#86efac;padding:2px 8px;border-radius:99px;font-size:11.5px;';
                tag.textContent = '🎮 含 project.godot';
                item.appendChild(tag);
            }
            item.onclick = () => browseGodotDir(entry.path);
            listEl.appendChild(item);
        });
    } catch (err) {
        console.error('Browse dir failed:', err);
    }
}

function confirmGodotDirSelection() {
    const inp = document.getElementById('godot-project-dir-input');
    if (inp && godotConsoleState.browsingPath) {
        inp.value = godotConsoleState.browsingPath;
    }
    if (typeof closeModal === 'function') closeModal('godot-dir-modal');
}

/* ================= Supervisor (总控 AI) Background Dispatch ================= */

let activeSupervisorRunId = null;
let lastKnownRunStatuses = {};
const PRESET_SUPERVISOR_ENGINES = ['', 'Codex', 'DeepSeek Harness', 'Claude', 'Copilot'];

function hydrateSupervisorSelector() {
    const sel = document.getElementById('supervisor-engine-select');
    const customInp = document.getElementById('supervisor-custom-input');
    if (!sel) return;
    const saved = (godotConsoleState.config.supervisor_app || '').trim();
    if (PRESET_SUPERVISOR_ENGINES.includes(saved)) {
        sel.value = saved;
        if (customInp) customInp.style.display = 'none';
    } else {
        sel.value = '__custom__';
        if (customInp) {
            customInp.style.display = 'inline-block';
            customInp.value = saved;
        }
    }
}

function getSelectedSupervisorApp() {
    const sel = document.getElementById('supervisor-engine-select');
    const customInp = document.getElementById('supervisor-custom-input');
    if (!sel) return godotConsoleState.config.supervisor_app || '';
    if (sel.value === '__custom__') {
        return customInp ? customInp.value.trim() : '';
    }
    return sel.value;
}

async function onSupervisorEngineChange() {
    const sel = document.getElementById('supervisor-engine-select');
    const customInp = document.getElementById('supervisor-custom-input');
    if (!sel) return;
    if (sel.value === '__custom__') {
        if (customInp) {
            customInp.style.display = 'inline-block';
            customInp.focus();
        }
        return;
    }
    if (customInp) customInp.style.display = 'none';
    await saveSupervisorSelection();
}

async function saveSupervisorSelection() {
    godotConsoleState.config.supervisor_app = getSelectedSupervisorApp();
    await saveGodotConsoleConfig(true);
    if (typeof showToast === 'function') {
        const chosen = godotConsoleState.config.supervisor_app;
        showToast(
            chosen ? `👑 网页总控 AI 已切换为：${chosen}` : '⚡ 已切换为：直接按看板各列角色流转（或由外部 AI 工具担任总控）',
            'success'
        );
    }
}

function toggleSupervisorLogs(forceOpen = null) {
    const drawer = document.getElementById('supervisor-logs-drawer');
    if (!drawer) return;
    const show = forceOpen !== null ? forceOpen : (drawer.style.display === 'none');
    drawer.style.display = show ? 'block' : 'none';
}

async function dispatchRequirementFromWeb() {
    const inp = document.getElementById('supervisor-req-input');
    const btn = document.getElementById('btn-supervisor-dispatch');
    const reqText = inp ? inp.value.trim() : '';
    if (!reqText) {
        if (typeof showToast === 'function') showToast('请先输入一句功能需求描述！', 'error');
        if (inp) inp.focus();
        return;
    }

    const chosenSupervisor = getSelectedSupervisorApp();
    if (document.getElementById('supervisor-engine-select')?.value === '__custom__' && !chosenSupervisor) {
        if (typeof showToast === 'function') showToast('请填写自定义总控 AI 工具命令，或切换回预设选项！', 'error');
        document.getElementById('supervisor-custom-input')?.focus();
        return;
    }

    if (btn) {
        btn.disabled = true;
        btn.textContent = '⏳ 正在派发...';
    }
    try {
        const res = await fetch('/api/supervisor/dispatch', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                requirement: reqText,
                supervisor_app: chosenSupervisor,
                use_configured_supervisor: true,
                wait: false,
            }),
        });
        const data = await res.json();
        if (!res.ok || !data.success) {
            if (typeof showToast === 'function') showToast(data.error || '总控派发失败', 'error');
            return;
        }
        if (inp) inp.value = '';
        if (typeof showToast === 'function') {
            const msg = data.supervisor_tool
                ? `👑 已启动总控 AI「${data.supervisor_tool}」统筹拆卡并调动看板各工具后台执行！`
                : `👑 已创建任务卡 #${data.item_id} 并启动看板多工具后台流水线！`;
            showToast(msg, 'success');
        }
        toggleSupervisorLogs(true);
        await pollSupervisorRuns();
        setTimeout(() => window.location.reload(), 1200);
    } catch (err) {
        if (typeof showToast === 'function') showToast(`派发请求异常：${err.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.textContent = '🚀 一键派发后台完成';
        }
    }
}

async function dispatchCardFromWeb(itemId) {
    try {
        const res = await fetch('/api/supervisor/dispatch', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ item_id: itemId, auto_pipeline: true, wait: false }),
        });
        const data = await res.json();
        if (!res.ok || !data.success) {
            if (typeof showToast === 'function') showToast(data.error || '启动后台执行失败', 'error');
            return;
        }
        if (typeof showToast === 'function') {
            showToast(`🚀 已将卡片 #${itemId} 交由总控在后台自动流转完成！`, 'success');
        }
        toggleSupervisorLogs(true);
        await pollSupervisorRuns();
    } catch (err) {
        if (typeof showToast === 'function') showToast(`派发异常：${err.message}`, 'error');
    }
}

async function stopActiveSupervisorRun() {
    if (!activeSupervisorRunId) return;
    try {
        const res = await fetch('/api/supervisor/stop', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ run_id: activeSupervisorRunId }),
        });
        const data = await res.json();
        if (res.ok && data.success && typeof showToast === 'function') {
            showToast(`⏹ 已停止后台运行任务 #${activeSupervisorRunId}`, 'info');
        }
        await pollSupervisorRuns();
    } catch (_) {}
}

async function pollSupervisorRuns() {
    try {
        const res = await fetch('/api/supervisor/runs');
        if (!res.ok) return;
        const data = await res.json();
        const runs = data.runs || [];

        const runningList = runs.filter((r) => r.status === 'running' || r.status === 'queued');
        const countEl = document.getElementById('supervisor-active-count');
        if (countEl) countEl.textContent = String(runningList.length);

        const strip = document.getElementById('supervisor-live-strip');
        const liveText = document.getElementById('supervisor-live-text');
        const logsPre = document.getElementById('supervisor-logs-pre');

        if (runningList.length > 0) {
            const topRun = runningList[0];
            activeSupervisorRunId = topRun.run_id;
            if (strip) strip.style.display = 'flex';
            if (liveText) {
                liveText.textContent = `⚡ 正在后台静默执行卡片 #${topRun.item_id}《${topRun.item_title}》 — 当前环节：${topRun.current_role_zh || topRun.current_stage}（${topRun.current_tool || '准备中'}）`;
            }
            if (logsPre && topRun.logs) {
                logsPre.textContent = topRun.logs.join('\n');
                logsPre.scrollTop = logsPre.scrollHeight;
            }
        } else {
            activeSupervisorRunId = null;
            if (strip) strip.style.display = 'none';
            if (runs.length > 0 && logsPre && runs[0].logs) {
                logsPre.textContent = runs[0].logs.join('\n');
            }
        }

        // Auto-refresh board when a background run transitions from running -> completed/failed
        let shouldReload = false;
        runs.forEach((r) => {
            const prevKey = `${r.status}:${r.current_stage}`;
            if (lastKnownRunStatuses[r.run_id] && lastKnownRunStatuses[r.run_id] !== prevKey) {
                shouldReload = true;
            }
            lastKnownRunStatuses[r.run_id] = prevKey;
        });
        if (shouldReload) {
            setTimeout(() => window.location.reload(), 900);
        }
    } catch (_) {}
}

/* ================= Notification Polling Loop ================= */

async function pollGodotNotifications() {
    try {
        const res = await fetch(`/api/godot/notifications?after_seq=${godotConsoleState.lastNotificationSeq}`);
        if (!res.ok) return;
        const data = await res.json();
        if (typeof data.latest_seq === 'number') {
            godotConsoleState.lastNotificationSeq = data.latest_seq;
        }
        const notes = data.notifications || [];
        notes.forEach((n) => {
            if (n.kind === 'supervisor_done') {
                if (typeof showToast === 'function') showToast(n.message, 'success');
                playNotificationChime();
            } else if (n.fallback) {
                showWakeupBanner(`🔔 ${n.message}`, true);
            } else if (n.auto_wakeup && n.ok) {
                if (typeof showToast === 'function') showToast(`🔔 ${n.message}`, 'success');
            }
        });
    } catch (_) {}
}

document.addEventListener('DOMContentLoaded', () => {
    const shouldOpen = localStorage.getItem('godotConsoleOpen');
    if (shouldOpen === '1' || (!PROJECT_ID && shouldOpen === null)) {
        toggleGodotConsolePanel(true);
    }
    loadGodotConsoleState();
    pollSupervisorRuns();
    setInterval(pollGodotNotifications, 3000);
    setInterval(pollSupervisorRuns, 2500);
});
