import {displayTime, displayDates} from './display-time.js';
import {helpId, requestInbox} from './home_requests.js';
import {dynamicCard} from './dynamic-card.js';
import {conversationCards, isReminderDelivery, mountCardComposer, readChatCards, renderTaskCard,
    scheduleApprovalExpiry} from './cards.js';
import {evidenceDrawer, linkSection, sectionNav, foldPanel, panelPair} from './workspace.js';

// Model settings, reviewed memory and conversation use the same authenticated API.
const errors = {
    quiz_review_stale: '这份复习依据已变化，请刷新候选并核对最新作答。',
    revision_conflict: '这条记录已更新，请刷新后再试。',
    empty_text: '请填写消息内容。',
    card_template_unavailable: '这个卡片模板已停用或删除，请重新选择。',
    card_template_type_mismatch: '卡片类型与已保存的模板不匹配。',
    invalid_card_template_fields: '每个展示字段须填写且不可重复。',
    model_not_configured: '请先在「模型与路由」选择本地模型。',
    local_unavailable: 'Ollama 当前不可用，请确认本机服务已启动且模型已安装。',
    local_timeout: '本地模型超时。可以缩短问题、调整超时或选择其他本地模型。',
    invalid_response: '本地模型返回格式不完整，本次没有保存记忆。',
    local_input_too_large: '输入超出当前上下文窗口，请缩短内容或在模型页增大窗口。',
    local_invalid_response: '本地模型作答格式不完整，本次测验没有计分。',
    context_snapshot_invalidated: '回答期间记忆发生了变化，旧回答已停止提交，请重新提问。',
    cloud_disabled: '云副模型尚未启用。',
    cloud_not_configured: '请先补全云副模型的地址、模型名和密钥。',
    cloud_daily_limit_reached: '今天的云调用次数已达到设置上限。',
    cloud_daily_cost_limit_reached: '今天的云费用预留已达到设置上限。',
    cloud_timeout: '云请求超时，费用状态未知；系统没有自动重试。',
    cloud_http_error: '云服务拒绝了请求，请核对配置与服务商状态。',
    cloud_unavailable: '云服务暂时不可用。',
    cloud_invalid_response: '云模型返回内容不完整。',
    mac_file_write_not_enabled: '文件创建范围尚未启用。',
    mac_file_write_requires_allowed_paths: '启用文件创建前，请先配置允许目录。',
    file_content_required: '请填写新文件内容。',
    file_content_too_large: '文件内容超过 256 KiB 上限。',
    file_path_must_be_absolute: '新文件路径必须是绝对路径。',
    invalid_file_destination: '无法确认文件名或成果目录，请核对名称，或填写已授权的绝对路径。',
    no_allowlisted_paths: '尚未配置可访问的允许目录。',
    parent_directory_not_found: '目标目录不存在。',
    path_outside_allowlist: '目标路径不在允许目录内。',
    file_already_exists: '目标文件已经存在；Fairy 不会覆盖已有文件。',
    parent_directory_not_writable: '目标目录不可写。',
    file_not_writable: '无法创建目标文件。',
    file_write_failed: '文件写入失败，未声称成功。',
    file_verification_failed: '文件回读校验失败，未声称成功。',
    local_only: '本轮仅在本机处理。',
    trigger_disabled: '当前升级原因没有在路由配置中开启。',
    cloud_input_too_large: '待发送内容超过云请求上限，本轮没有发出云请求。',
    model_config_changed: '模型配置已变化，请重新提问。',
    request_cancelled: '请求已中断。',
    source_not_eligible: '当前来源已过期、处于争议或已失效，不能继续生成学习结论。',
    source_invalidated: '学习来源已经失效，请重新阅读并验证。',
    reviewed_practice_required: '需要先提交练习并由你评定通过。',
    practice_not_currently_passed: '最近一次练习评定未通过，不能归纳为习得知识。',
    exact_source_quote_required: '请填写材料中的逐字原文依据。',
    course_not_ready: '材料尚未读完或当前阶段不能提交此操作。',
    invalid_quiz_draft: '本地模型生成的题目结构不完整，请重新生成。',
    quiz_draft_snapshot_invalidated: '生成题目期间来源发生变化，这份草稿已失效。',
    quiz_draft_already_changed: '草稿已被其他操作修改，请刷新后重试。',
    inference_outcome_unknown: '上次模型请求因进程中断而结果未知；系统没有自动重试。'
};
export const explain = code => errors[code] || code;
const fields = ['ollama_base_url', 'ollama_model', 'local_timeout_seconds', 'local_context_window', 'local_max_output_tokens', 'memory_mode', 'cloud_enabled', 'cloud_base_url', 'cloud_model', 'cloud_context', 'cloud_timeout_seconds', 'cloud_max_output_tokens', 'cloud_daily_request_limit', 'cloud_currency', 'cloud_input_cents_per_million', 'cloud_output_cents_per_million', 'cloud_daily_cost_limit_cents', 'fallback_on'];

const taskLabels = { chat: '对话', reasoning: '推理', code: '代码', writing: '写作' };

function field(ui, parent, title, value = '', type = 'text', options) {
    const input = ui.el(type === 'textarea' ? 'textarea' : 'input');
    if (type !== 'textarea') input.type = type;
    input.value = value;
    return ui.controlLabel(title, input, parent, options);
}

function choice(ui, parent, title, values, value) {
    const select = ui.el('select');
    for (const [v, text] of values) {
        const o = ui.el('option', text);
        o.value = v;
        select.append(o)
    }
    select.value = value;
    return ui.controlLabel(title, select, parent);
}

function check(ui, parent, title, value) {
    const label = ui.el('label', undefined, 'check');
    const input = ui.el('input');
    input.type = 'checkbox';
    input.checked = value;
    input.setAttribute('aria-label', title);
    label.append(input, ui.el('span', title));
    parent.append(label);
    return input;
}
export async function renderModels(ui) {
    const [cfg, semantic, budget] = await Promise.all([
        ui.api('models/config'), ui.api('semantic/status').catch(() => null), ui.api('models/budget')
    ]);
    const status = ui.el('p', '配置版本 ' + cfg.revision, 'muted');
    const markChanged = () => { status.textContent = '修改待保存 · 配置版本 ' + cfg.revision; };
    const routes = ui.panel('任务路由');
    const routeGrid = ui.el('div', undefined, 'route-grid');
    routeGrid.append(ui.el('span', '任务', 'route-head'), ui.el('span', '本地模型', 'route-head'), ui.el('span', '云模型', 'route-head'));
    const localCards = [];
    const cloudCards = [];
    const routeControls = {};
    for (const [task, label] of Object.entries(taskLabels)) {
        routeGrid.append(ui.el('span', label, 'route-task'));
        const localSelect = ui.el('select');
        localSelect.setAttribute('aria-label', label + '任务的本地模型');
        const cloudSelect = ui.el('select');
        cloudSelect.setAttribute('aria-label', label + '任务的云模型');
        routeGrid.append(localSelect, cloudSelect);
        routeControls[task] = { local: localSelect, cloud: cloudSelect, initial: cfg.task_routes?.[task] || { local: 'default', cloud: 'default' } };
    }
    routes.append(routeGrid);
    const smartRouting = check(ui, routes, '关键词无法判断时，用本地模型辅助选择任务路由', cfg.smart_task_routing !== false);
    const usedIds = () => new Set(['default', ...localCards.map(c => c.id), ...cloudCards.map(c => c.id)]);
    const newId = () => { let id; do { id = 'm' + Math.random().toString(36).slice(2, 8); } while (usedIds().has(id)); return id; };
    const refreshRouteOptions = () => {
        const fill = (select, options, wanted) => {
            const current = select.value || wanted;
            select.replaceChildren();
            for (const [v, text] of options) { const o = ui.el('option', text); o.value = v; select.append(o); }
            select.value = options.some(([v]) => v === current) ? current : 'default';
        };
        for (const { local: ls, cloud: cs, initial } of Object.values(routeControls)) {
            fill(ls, [['default', '默认 · ' + (name.value.trim() || cfg.ollama_model)], ...localCards.map(c => [c.id, c.refs.name.value.trim() || c.id])], initial.local);
            fill(cs, [['default', '默认' + (model.value.trim() ? ' · ' + model.value.trim() : '')], ...cloudCards.map(c => [c.id, c.refs.name.value.trim() || c.id])], initial.cloud);
        }
        addLocalBtn.disabled = localCards.length >= 8;
        addCloudBtn.disabled = cloudCards.length >= 8;
    };
    const local = ui.panel('本地主模型');
    local.append(ui.el('p', '每轮先交给本机 Ollama。切换模型不会下载新模型。', 'muted'));
    const url = field(ui, local, 'Ollama 服务地址', cfg.ollama_base_url, 'url');
    const name = field(ui, local, '本地模型名称', cfg.ollama_model, 'text', {maxChars: 160, required: true});
    const installed = ui.el('div');
    installed.className = 'model-list';
    local.append(ui.button('检测本机模型', async () => {
        const result = await ui.api('models/ollama');
        installed.replaceChildren();
        installed.append(ui.el('p', result.reachable ? 'Ollama 已连接，点击模型名称进行选择。' : '无法连接 Ollama，请检查本机服务。'));
        for (const m of result.models.filter(m => !m.capabilities.length || m.capabilities.includes('completion'))) installed.append(ui.button(m.name, () => {
            name.value = m.name;
            name.dispatchEvent(new Event('input', {bubbles: true}));
        }));
    }), installed);
    const limits = ui.el('div', undefined, 'field-grid');
    local.append(limits);
    const ctx = field(ui, limits, '上下文窗口（Token）', cfg.local_context_window, 'number', {required: true});
    ctx.min = 4096;
    ctx.max = 65536;
    const timeout = field(ui, limits, '请求超时（秒）', cfg.local_timeout_seconds, 'number', {required: true});
    timeout.min = 5;
    timeout.max = 180;
    const memory = choice(ui, local, '对话记忆', [
        ['review', '提议后由我确认'],
        ['off', '不提议新记忆']
    ], cfg.memory_mode);
    local.append(ui.el('p', '已有记忆仍可用于回答。关闭新记忆提案不会删除对话记录。', 'muted'));
    const localList = ui.el('div', undefined, 'profile-list');
    const addLocalCard = p => {
        const card = { id: p.id || newId(), refs: {} };
        const box = ui.el('div', undefined, 'profile-card');
        const grid = ui.el('div', undefined, 'profile-grid');
        card.refs.name = field(ui, grid, '档案名称', p.name || '', 'text', {maxChars: 60, required: true});
        card.refs.model = field(ui, grid, '模型名称', p.model || '', 'text', {maxChars: 160, required: true});
        card.refs.context_window = field(ui, grid, '上下文窗口（Token）', p.context_window ?? 16384, 'number');
        card.refs.context_window.min = 4096;
        card.refs.context_window.max = 65536;
        card.refs.max_output_tokens = field(ui, grid, '最大输出 Token', p.max_output_tokens ?? 1536, 'number');
        card.refs.max_output_tokens.min = 128;
        card.refs.max_output_tokens.max = 4096;
        card.refs.timeout_seconds = field(ui, grid, '超时（秒）', p.timeout_seconds ?? 90, 'number');
        card.refs.timeout_seconds.min = 5;
        card.refs.timeout_seconds.max = 180;
        box.append(grid, ui.confirmButton('删除档案', '删除本地模型档案', '删除后引用该档案的任务路由会回到默认模型。', () => {
            localCards.splice(localCards.indexOf(card), 1);
            box.remove();
            refreshRouteOptions();
            markChanged();
        }));
        localList.append(box);
        localCards.push(card);
    };
    const addLocalBtn = ui.button('添加本地模型', () => { addLocalCard({}); refreshRouteOptions(); markChanged(); });
    local.append(localList, addLocalBtn);
    const cloud = ui.panel('云副模型');
    const enabled = check(ui, cloud, '允许本地能力不足或故障时调用云副模型', cfg.cloud_enabled);
    const base = field(ui, cloud, '云服务接口地址', cfg.cloud_base_url, 'url', {maxChars: 500, help: '填写兼容 Chat Completions 的服务地址。'});
    base.placeholder = 'https://你的服务商/v1';
    const model = field(ui, cloud, '云模型名称', cfg.cloud_model, 'text', {maxChars: 160});
    const key = field(ui, cloud, '云 API 密钥', '', 'password');
    key.autocomplete = 'off';
    key.maxLength = 4096;
    key.placeholder = cfg.cloud_key_configured ? '已配置，留空保持' : '尚未配置';
    const keyStatus = ui.el('p', cfg.cloud_key_configured ? '密钥已配置；服务不会返回密钥内容。' : '密钥仅保存在本机私有目录，保存后不回显。', 'muted');
    cloud.append(keyStatus);
    const clear = check(ui, cloud, '清除本机保存的云密钥', false);
    const context = choice(ui, cloud, '允许发送给云端的内容', [
        ['question_only', '仅当前问题'],
        ['approved_memories', '当前问题与本轮检索到的已确认记忆']
    ], cfg.cloud_context);
    cloud.append(ui.el('p', '云端不会收到完整聊天历史、本地草稿或未审阅提案。当前问题本身也可能包含你的个人信息。', 'muted'));
    const quota = field(ui, cloud, '每日云请求上限（UTC）', cfg.cloud_daily_request_limit, 'number');
    quota.min = 0;
    quota.max = 1000;
    cloud.append(ui.el('p', '失败或超时的云请求也计入次数。次数上限不等于金额上限。', 'muted'));
    const currency = field(ui, cloud, '计价币种', cfg.cloud_currency || 'USD');
    const inputPrice = field(
        ui,
        cloud,
        '输入价格 / 百万 Token',
        (cfg.cloud_input_cents_per_million || 0) / 100,
        'number'
    );
    inputPrice.min = 0;
    inputPrice.step = '0.0001';
    const outputPrice = field(
        ui,
        cloud,
        '输出价格 / 百万 Token',
        (cfg.cloud_output_cents_per_million || 0) / 100,
        'number'
    );
    outputPrice.min = 0;
    outputPrice.step = '0.0001';
    const costLimit = field(
        ui,
        cloud,
        '每日云费用上限',
        (cfg.cloud_daily_cost_limit_cents || 0) / 100,
        'number'
    );
    costLimit.min = 0;
    costLimit.step = '0.01';
    const usedAmount = budget.used_microcents / 100_000;
    const limitAmount = budget.daily_cost_limit_cents / 100;
    cloud.append(ui.el(
        'p',
        budget.daily_cost_limit_cents
            ? `今日已预留/结算 ${usedAmount.toFixed(6)} / ${limitAmount.toFixed(2)} ${budget.currency}`
            : `今日已预留/结算 ${usedAmount.toFixed(6)} ${budget.currency}，未设置金额上限`,
        'muted'
    ));
    const cloudList = ui.el('div', undefined, 'profile-list');
    const addCloudCard = p => {
        const card = { id: p.id || newId(), refs: {} };
        const box = ui.el('div', undefined, 'profile-card');
        const grid = ui.el('div', undefined, 'profile-grid');
        card.refs.name = field(ui, grid, '档案名称', p.name || '', 'text', {maxChars: 60, required: true});
        card.refs.base_url = field(ui, grid, '云服务接口地址', p.base_url || '', 'url', {maxChars: 500});
        card.refs.base_url.placeholder = 'https://你的服务商/v1';
        card.refs.model = field(ui, grid, '模型名称', p.model || '', 'text', {maxChars: 160});
        card.refs.api_key = field(ui, grid, 'API 密钥', '', 'password');
        card.refs.api_key.autocomplete = 'off';
        card.refs.api_key.maxLength = 4096;
        card.refs.timeout_seconds = field(ui, grid, '超时（秒）', p.timeout_seconds ?? 60, 'number');
        card.refs.timeout_seconds.min = 5;
        card.refs.timeout_seconds.max = 120;
        card.refs.max_output_tokens = field(ui, grid, '最大输出 Token', p.max_output_tokens ?? 1024, 'number');
        card.refs.max_output_tokens.min = 128;
        card.refs.max_output_tokens.max = 4096;
        card.refs.input_price = field(ui, grid, '输入价格 / 百万 Token', (p.input_cents_per_million || 0) / 100, 'number');
        card.refs.input_price.min = 0;
        card.refs.input_price.step = '0.0001';
        card.refs.output_price = field(ui, grid, '输出价格 / 百万 Token', (p.output_cents_per_million || 0) / 100, 'number');
        card.refs.output_price.min = 0;
        card.refs.output_price.step = '0.0001';
        card.refs.enabled = check(ui, grid, '启用此云档案', Boolean(p.enabled));
        card.refs.clear = check(ui, grid, '清除已保存的密钥', false);
        const state = ui.el('p', undefined, 'profile-state');
        card.setState = profile => {
            state.dataset.state = profile?.ready ? 'ready' : profile?.key_configured ? 'configured' : 'missing';
            state.textContent = profile?.ready ? '已就绪' : profile?.key_configured ? (profile.enabled ? '密钥已配置' : '密钥已配置 · 未启用') : '未配置密钥';
            card.refs.api_key.placeholder = profile?.key_configured ? '已配置，留空保持' : '尚未配置';
        };
        card.setState(p);
        box.append(grid, state, ui.confirmButton('删除档案', '删除云模型档案', '删除后该档案的密钥一并清除，引用它的任务路由回到默认云模型。', () => {
            cloudCards.splice(cloudCards.indexOf(card), 1);
            box.remove();
            refreshRouteOptions();
            markChanged();
        }));
        cloudList.append(box);
        cloudCards.push(card);
    };
    const addCloudBtn = ui.button('添加云模型', () => { addCloudCard({}); refreshRouteOptions(); markChanged(); });
    cloud.append(cloudList, addCloudBtn);
    for (const p of cfg.local_profiles || []) addLocalCard(p);
    for (const p of cfg.cloud_profiles || []) addCloudCard(p);
    refreshRouteOptions();
    const triggers = ui.panel('何时请副模型协助');
    const selected = [];
    const labels = {
        capability_limit: '本地模型明确表示能力不足',
        knowledge_gap: '本地模型明确表示知识不足',
        local_unavailable: '本地服务不可用',
        local_timeout: '本地请求超时',
        invalid_response: '本地输出格式不完整'
    };
    for (const [value, title] of Object.entries(labels)) selected.push([value, check(ui, triggers, title, cfg.fallback_on.includes(value))]);
    triggers.append(ui.el('p', '需要你补充信息或明确拒绝的回答不会自动转交云端。路由依据不是正确率证明，你也可以逐轮选择处理方式。', 'muted'));
    for (const part of [routes, local, cloud, triggers]) {
        part.addEventListener('input', markChanged);
        part.addEventListener('change', markChanged);
    }
    const save = ui.button('保存模型与路由', async () => {
        const profiles = [...localCards, ...cloudCards].flatMap(card => Object.values(card.refs).filter(input => input.type !== 'checkbox' && input.type !== 'password'));
        const controls = [url, name, ctx, timeout, base, model, quota, inputPrice, outputPrice, costLimit, ...profiles];
        if (!ui.validateFields(...controls)) {
            const first = controls.find(input => input.getAttribute('aria-invalid') === 'true');
            if (first) {
                showModelSection(local.contains(first) ? 1 : 2);
                first.focus();
            }
            return false;
        }
        const payload = {
            revision: cfg.revision
        };
        for (const k of fields) payload[k] = cfg[k];
        Object.assign(payload, {
            ollama_base_url: url.value.trim(),
            ollama_model: name.value.trim(),
            local_context_window: Number(ctx.value),
            local_timeout_seconds: Number(timeout.value),
            memory_mode: memory.value,
            cloud_enabled: enabled.checked && !clear.checked,
            cloud_base_url: base.value.trim(),
            cloud_model: model.value.trim(),
            cloud_context: context.value,
            cloud_daily_request_limit: Number(quota.value),
            cloud_currency: currency.value.trim().toUpperCase(),
            cloud_input_cents_per_million: Math.round(Number(inputPrice.value) * 100),
            cloud_output_cents_per_million: Math.round(Number(outputPrice.value) * 100),
            cloud_daily_cost_limit_cents: Math.round(Number(costLimit.value) * 100),
            fallback_on: selected.filter(([, input]) => input.checked).map(([value]) => value),
            smart_task_routing: smartRouting.checked,
            clear_cloud_key: clear.checked
        });
        if (key.value) payload.cloud_api_key = key.value;
        payload.local_profiles = localCards.map(c => ({
            id: c.id,
            name: c.refs.name.value.trim(),
            model: c.refs.model.value.trim(),
            context_window: Number(c.refs.context_window.value),
            max_output_tokens: Number(c.refs.max_output_tokens.value),
            timeout_seconds: Number(c.refs.timeout_seconds.value)
        }));
        payload.cloud_profiles = cloudCards.map(c => {
            const entry = {
                id: c.id,
                name: c.refs.name.value.trim(),
                base_url: c.refs.base_url.value.trim(),
                model: c.refs.model.value.trim(),
                enabled: c.refs.enabled.checked && !c.refs.clear.checked,
                timeout_seconds: Number(c.refs.timeout_seconds.value),
                max_output_tokens: Number(c.refs.max_output_tokens.value),
                input_cents_per_million: Math.round(Number(c.refs.input_price.value) * 100),
                output_cents_per_million: Math.round(Number(c.refs.output_price.value) * 100),
                clear_key: c.refs.clear.checked
            };
            if (c.refs.api_key.value) entry.api_key = c.refs.api_key.value;
            return entry;
        });
        payload.task_routes = {};
        for (const [task, ctl] of Object.entries(routeControls)) payload.task_routes[task] = { local: ctl.local.value || 'default', cloud: ctl.cloud.value || 'default' };
        let saved;
        const editingPanels = [routes, local, cloud, triggers];
        editingPanels.forEach(part => { part.inert = true; });
        try {
            saved = await ui.api('models/config', 'PUT', payload);
        } finally {
            editingPanels.forEach(part => { part.inert = false; });
        }
        key.value = '';
        Object.assign(cfg, saved);
        clear.checked = false;
        enabled.checked = saved.cloud_enabled;
        smartRouting.checked = saved.smart_task_routing !== false;
        status.textContent = '已保存，配置版本 ' + saved.revision;
        keyStatus.textContent = saved.cloud_key_configured ? '密钥已配置；服务不会返回密钥内容。' : '尚未配置云密钥。';
        for (const c of cloudCards) {
            const savedProfile = (saved.cloud_profiles || []).find(x => x.id === c.id);
            c.refs.api_key.value = '';
            c.refs.clear.checked = false;
            if (savedProfile) {
                c.refs.enabled.checked = savedProfile.enabled;
                c.setState(savedProfile);
            }
        }
        refreshRouteOptions();
    });
    const journal = ui.panel('最近的模型调用');
    const rows = await ui.api('models/invocations?limit=10');
    for (const record of rows.reverse()) {
        const row = ui.el('article', undefined, 'model-call');
        const detail = ui.el('div');
        detail.append(ui.el('strong', record.model), ui.el('small',
            (record.phase === 'local' ? '本机' : '云端') + (record.created_at ? ' · ' + displayTime(new Date(record.created_at)) : ''), 'muted'));
        row.append(detail, ui.el('span', ui.statusName(record.status), 'call-status'));
        if (record.cost_microcents != null) row.append(ui.el('small',
            (record.cost_microcents / 100_000).toFixed(6) + ' ' + (record.cloud_currency || ''), 'muted'));
        if (record.reason) row.append(ui.el('p', record.reason));
        journal.append(row);
    }
    if (!rows.length) journal.append(ui.el('p', '还没有发出模型请求。', 'muted'));
    const routing = panelPair(ui, routes, triggers);
    const retrieval = ui.panel('本地语义检索');
    const logs = panelPair(ui, journal, retrieval);
    const showModelSection = sectionNav(ui, 'models', [
        ['任务分配', routing], ['本地模型', local], ['云端模型', cloud], ['调用记录', logs]
    ]);
    const actions = ui.el('div', undefined, 'model-save-actions');
    status.setAttribute('role', 'status');
    actions.append(status, save);
    routing.before(actions);
    retrieval.append(
        ui.el(
            'p',
            semantic?.enabled
                ? '学习资料使用 ' + semantic.model + ' 做本机神经向量重排；向量缓存在本地数据库，不调用云服务。'
                : '神经向量模型未启用；学习资料使用本地字符向量与词法混合检索。',
            semantic?.enabled ? 'muted' : 'route-note'
        )
    );
}

let selectedMemoryId = null;

export async function renderMemories(ui) {
    const [proposals, memories] = await Promise.all([ui.api('memory/proposals'), ui.api('memories')]);
    const pending = proposals.filter(p => p.status === 'pending');
    const library = ui.panel('记忆记录');
    const desk = ui.el('div', undefined, 'memory-desk');
    const catalog = ui.el('div', undefined, 'memory-catalog');
    const detail = ui.el('div', undefined, 'memory-detail');
    const subjects = [
        ['owner', '我（用户）'], ['assistant', 'Fairy（助手）'],
        ['other', '其他人物'], ['unspecified', '主体尚未明确']
    ];
    const evidence = (row, item) => {
        const block = ui.el('section', undefined, 'memory-evidence');
        const ids = item.source_ids || [];
        block.append(ui.el('h4', '原文依据'));
        if (!ids.length) block.append(ui.el('p', '暂无关联来源', 'muted'));
        for (const [index, id] of ids.entries()) {
            const source = ui.el('details', undefined, 'evidence-source');
            const summary = ui.el('summary', ids.length === 1 ? '原始记录' : '原始记录 ' + (index + 1));
            const content = ui.el('div', undefined, 'evidence-content');
            content.setAttribute('aria-live', 'polite');
            source.append(summary, content);
            let state = 'idle';
            const read = async () => {
                if (state === 'loading' || state === 'ready') return;
                state = 'loading';
                content.setAttribute('aria-busy', 'true');
                content.replaceChildren(ui.el('p', '正在读取原文…', 'muted'));
                try {
                    const record = await ui.api('sources/' + encodeURIComponent(id));
                    const quote = ui.el('blockquote', record.text, 'source');
                    quote.dataset.source = id;
                    content.replaceChildren(quote);
                    if (record.created_at) content.append(ui.el('small', '记录于 ' + displayTime(new Date(record.created_at)), 'muted'));
                    state = 'ready';
                } catch {
                    state = 'error';
                    const retry = ui.button('重新读取原文', async () => { await read(); return false; }, 'secondary');
                    content.replaceChildren(ui.el('p', '这条原文暂时无法读取。', 'muted'), retry);
                } finally {
                    content.setAttribute('aria-busy', 'false');
                }
            };
            source.addEventListener('toggle', () => { if (source.open && state === 'idle') read(); });
            block.append(source);
        }
        row.append(block);
    };
    const entries = new Map();
    const group = (name, count) => {
        const section = ui.el('section');
        section.append(ui.el('h3', name + ' · ' + count));
        catalog.append(section);
        if (!count) section.append(ui.el('p', '暂无记录', 'muted'));
        return section;
    };
    const select = id => {
        const current = entries.get(id);
        if (!current) return;
        entries.get(selectedMemoryId)?.button.setAttribute('aria-pressed', 'false');
        selectedMemoryId = id;
        current.button.setAttribute('aria-pressed', 'true');
        detail.replaceChildren(current.row);
        if (current.autoOpen) {
            current.autoOpen.open = true;
            current.autoOpen = null;
        }
    };
    const entry = (section, item, row) => {
        const button = ui.el('button');
        button.type = 'button';
        button.title = item.text;
        button.append(ui.el('span', item.text), ui.el('small', (item.source_ids || []).length + ' 条来源', 'muted'));
        button.setAttribute('aria-pressed', 'false');
        button.setAttribute('aria-controls', 'memory-detail');
        button.addEventListener('click', () => select(item.id));
        entries.set(item.id, {button, row, autoOpen: section === review ? row.querySelector('.evidence-source') : null});
        section.append(button);
    };
    detail.id = 'memory-detail';
    desk.append(catalog, detail);
    const review = group('待审阅', pending.length);
    for (const p of pending) {
        const row = ui.el('article', undefined, 'memory-row');
        const body = ui.el('div', undefined, 'memory-body');
        body.append(ui.el('small', '待审阅提案', 'workspace-badge'), ui.el('h3', p.text));
        const controls = ui.el('div', undefined, 'review-controls');
        const actions = ui.el('div', undefined, 'action-strip');
        row.append(body);
        evidence(row, p);
        row.append(controls);
        const subject = choice(ui, controls, '这条信息描述谁', subjects, p.subject || 'unspecified');
        controls.append(actions);
        actions.append(ui.button('确认记住', async () => {
            await ui.api('memory/proposals/' + p.id + '/review', 'POST', {
                revision: p.revision,
                decision: 'approve',
                subject: subject.value
            });
            await ui.refresh()
        }), ui.button('不记住', async () => {
            await ui.api('memory/proposals/' + p.id + '/review', 'POST', {
                revision: p.revision,
                decision: 'reject'
            });
            await ui.refresh()
        }));
        entry(review, p, row);
    }
    const list = group('已确认', memories.length);
    for (const m of memories) {
        const row = ui.el('article', undefined, 'memory-row');
        row.dataset.memoryId = m.id;
        const actions = ui.el('div', undefined, 'action-strip');
        const body = ui.el('div', undefined, 'memory-body');
        const meta = ui.el('div', undefined, 'memory-meta');
        meta.append(ui.el('small', '已确认 · 版本 ' + m.revision, 'workspace-badge'),
            ui.el('small', subjects.find(([id]) => id === m.subject)?.[1] || '主体尚未明确', 'muted'));
        body.append(meta, ui.el('h3', m.text));
        row.append(body);
        evidence(row, m);
        row.append(actions);
        const history = ui.el('div');
        actions.append(ui.button('查看版本记录', async () => {
            history.replaceChildren();
            for (const v of await ui.api('memories/' + m.id + '/history')) {
                const h = ui.el('div', undefined, 'version');
                h.append(ui.el('strong', '版本 ' + v.memory_revision + (v.valid_to ? '（已被纠正）' : '（当前）')), ui.el('p', v.text), ui.el('small', v.change_reason==='initial_review'?'初次确认':v.change_reason||'初次确认'));
                history.append(h)
            }
        }));
        row.append(history);
        actions.append(ui.button('纠正记忆', () => {
            const editor = ui.el('div');
            const text = field(ui, editor, '更正后的记忆', m.text, 'textarea', {rows: 5, maxChars: 16000, required: true});
            const reason = field(ui, editor, '更正理由', '', 'textarea', {rows: 2, maxChars: 1000, required: true});
            const subject = choice(ui, editor, '纠正后的主体', subjects, m.subject || 'unspecified');
            editor.append(ui.button('保存纠正', async () => {
                if (!ui.validateFields(text, reason)) return false;
                await ui.api('memories/' + m.id, 'PATCH', {
                    revision: m.revision,
                    text: text.value,
                    reason: reason.value,
                    subject: subject.value
                });
                ui.closeDialog();
                await ui.refresh()
            }));
            ui.openDialog('纠正记忆', editor, {
                variant: 'drawer',
                dismissOnBackdrop: false
            });
        }));
        actions.append(ui.confirmButton(
            '遗忘这条记忆',
            '遗忘记忆',
            '清除当前记忆及其版本记录，并阻止相关旧来源进入后续回答。原始材料仍可单独查看。',
            async () => {
                await ui.api('memories/' + m.id + '?revision=' + m.revision, 'DELETE');
                await ui.refresh()
            }
        ));
        entry(list, m, row);
    }
    if (entries.size) {
        library.append(desk);
        select(entries.has(selectedMemoryId) ? selectedMemoryId : entries.keys().next().value);
    } else {
        const chat = ui.el('a', '前往对话', 'button button-secondary');
        chat.href = '#chat';
        library.append(ui.el('p', '还没有记忆。可以在对话中说“请记住……”，再回到这里审阅。', 'muted'), chat);
    }
    const search = ui.panel('检索当前记忆');
    const q = field(ui, search, '记忆检索关键词', '', 'search', {maxChars: 1000});
    const result = ui.el('div', undefined, 'memory-search-results');
    const lookup = ui.button('查询记忆', async () => {
        if (!ui.validateFields(q)) return false;
        const data = await ui.api('memories?q=' + encodeURIComponent(q.value));
        result.replaceChildren();
        const matches = Array.isArray(data) ? data : data.results;
        if (!matches.length) result.append(ui.el('p', '没有匹配到当前有效记忆。', 'muted'));
        for (const item of matches) {
            const hit = ui.el('article', undefined, 'memory-hit');
            hit.append(ui.el('p', item.text));
            if (entries.has(item.id)) hit.append(ui.button('查看记忆', () => {
                switchSection(0);
                select(item.id);
                entries.get(item.id).button.focus();
                return false;
            }));
            result.append(hit);
        }
    });
    q.addEventListener('keydown', event => {
        if (event.key === 'Enter' && !event.isComposing) lookup.click();
    });
    search.append(lookup, result);
    const switchSection = sectionNav(ui, 'memory', [
        ['记忆记录', library, entries.size], ['检索记忆', search]
    ]);
}

let conversationDraft = '';
export function clearConversationDraft() { conversationDraft = ''; }

function showTurnReceipt(ui, id) {
    return evidenceDrawer(ui, '本轮回执', () => ui.api('turns/' + encodeURIComponent(id) + '/receipt'), receipt => {
        const list = ui.el('dl', undefined, 'turn-receipt');
        const row = (label, value) => list.append(ui.el('dt', label), ui.el('dd', value));
        row('输入接收', receipt.input.status === 'received' ? '已登记本轮输入' : '尚无可核对的输入记录');
        const process = {processed:'回复已提交', pending:'仍在处理', interrupted:'本轮已中断', failed:'处理失败'};
        row('语义处理', (process[receipt.processing.status] || '暂无处理凭据') + ' · 理解程度未经单独验证');
        const names = {pending_review:'待审阅', confirmed:'已确认', rejected:'已拒绝', unavailable:'已不可用'};
        const states = Object.entries(names).filter(([key]) => receipt.memory.counts[key] > 0)
            .map(([key, label]) => label + ' ' + receipt.memory.counts[key] + ' 条');
        row('长期记忆', states.join(' · ') || (receipt.memory.status === 'not_written' ? '本轮未写入长期记忆' : '暂无可核对的记录'));
        const actions = {note_created:'便笺已保存', approval_proposed:'已提交确认请求', todo_created:'待办已创建',
            reminder_created:'提醒已创建', anniversary_created:'纪念日已创建', todo_rescheduled:'待办时间已修改',
            todo_completed:'待办已完成', todo_updated:'待办已更新', reminder_completed:'提醒已完成', anniversary_acknowledged:'纪念日已知晓',
            reminder_rescheduled:'提醒时间已修改', todo_cancelled:'待办已取消', reminder_cancelled:'提醒已取消'};
        row('动作执行', actions[receipt.execution?.status] || '暂无与本轮关联的执行回执');
        return list;
    });
}

export async function renderConversation(ui) {
    const cfg = await ui.api('models/config');
    const p = ui.panel('与 Fairy 对话');
    const tools = ui.panel('本轮工具');
    const modelInfo = ui.el('p', '本地主模型：' + (cfg.ollama_model || '尚未选择') + ' · 云副模型' + (cfg.cloud_ready ? '已启用' : '未启用'), 'muted');
    tools.append(modelInfo);
    const routing = choice(ui, tools, '本轮模型路由', [
        ['auto', '本机优先，必要时请副模型协助'],
        ['local_only', '仅在本机处理'],
        ['cloud_assist', '先由本机处理，再请副模型协助']
    ], 'auto');
    const text = field(ui, p, '消息', conversationDraft, 'textarea', {rows: 3, maxChars: 16000, required: true});
    text.placeholder = '给 Fairy 发消息';
    text.addEventListener('input', () => { conversationDraft = text.value; });
    const voice = await ui.api('voice/status').catch(() => ({
        local_tts: false,
        local_asr: false,
    }));
    const browserVoice = location.protocol !== 'file:';
    const speechRecognition = browserVoice && (window.SpeechRecognition || window.webkitSpeechRecognition);
    const localAsr = Boolean(
        voice.local_asr
        && navigator.mediaDevices?.getUserMedia
        && window.MediaRecorder
    );
    const voiceInput = ui.el('button', undefined, 'button button-secondary');
    const speakReply = ui.el('button', undefined, 'button button-secondary');
    voiceInput.type = speakReply.type = 'button';
    const canListen = localAsr || Boolean(speechRecognition);
    const canSpeak = voice.local_tts || (browserVoice && 'speechSynthesis' in window);
    const speechHelp = ui.el('p', localAsr
        ? '录音在本机转写，转写后可编辑再发送。'
        : speechRecognition
            ? '浏览器听写可能由系统或浏览器提供商处理。'
            : '本机语音输入尚未配置。', 'muted');
    const speechStatus = ui.el('p', '', 'speech-status');
    speechStatus.setAttribute('role', 'status');
    speechStatus.hidden = true;
    const showSpeech = message => {
        speechStatus.textContent = message;
        speechStatus.hidden = !message;
    };
    const composerTools = ui.el('div', undefined, 'composer-tools');
    composerTools.append(voiceInput, speakReply);
    p.append(composerTools, speechHelp, speechStatus);

    let recognition = null;
    let mediaRecorder = null;
    let mediaStream = null;
    let localAudio = null;
    let localAudioUrl = null;
    let browserSpeech = null;
    let disposed = false;
    let voicePhase = 'idle';
    let preparingSpeech = false;
    let speechTicket = 0;
    let inFlight = false;
    let latestTurns = [];
    let latestCards = [];
    let visibleDynamic = new Map();
    let speakingTurn;
    const visibleTasks = new Map();
    const requests = requestInbox(ui, () => { if (!disposed) drawTurns(); });
    const expandedGroups = new Set();
    let approvalExpiry;
    let pendingPreview = null;
    let readSequence = 0;

    const syncInteraction = () => {
        voiceInput.textContent = voicePhase === 'listening' ? localAsr ? '停止本地录音' : '停止听写'
            : voicePhase === 'requesting' ? '正在申请麦克风…'
            : voicePhase === 'transcribing' ? '正在转写…'
            : localAsr ? '本地语音输入' : '语音输入';
        voiceInput.disabled = !canListen || ['requesting', 'transcribing'].includes(voicePhase);
        speakReply.textContent = preparingSpeech || voicePhase === 'speaking' ? '停止朗读' : '朗读最新回答';
        speakReply.disabled = !canSpeak || ['requesting', 'listening', 'transcribing'].includes(voicePhase)
            || (!preparingSpeech && voicePhase !== 'speaking' && !latestTurns.some(turn => turn.reply));
        for (const [id, {speechButton}] of visibleDynamic) {
            if (!speechButton) continue;
            speechButton.disabled = speakReply.disabled;
            speechButton.textContent = speakingTurn === id ? '停止朗读' : '朗读';
        }
    };
    const setVoice = phase => {
        voicePhase = phase;
        syncInteraction();
    };
    const appendTranscript = transcript => {
        if (disposed || !transcript?.trim()) return;
        text.value = [text.value.trim(), transcript.trim()].filter(Boolean).join(' ');
        text.dispatchEvent(new Event('input', {bubbles: true}));
    };
    const stopAudio = () => {
        ++speechTicket;
        speakingTurn = undefined;
        preparingSpeech = false;
        if (localAudio) {
            localAudio.onplaying = localAudio.onended = localAudio.onerror = null;
            localAudio.pause();
            localAudio.remove();
            localAudio = null;
        }
        if (localAudioUrl) URL.revokeObjectURL(localAudioUrl);
        localAudioUrl = null;
        if (browserSpeech) {
            browserSpeech = null;
            speechSynthesis.cancel();
        }
        if (voicePhase === 'speaking') setVoice('idle');
        else syncInteraction();
    };

    function startBrowserRecognition() {
        let transcript = '';
        let failed = false;
        const session = new speechRecognition();
        recognition = session;
        session.lang = 'zh-CN';
        session.interimResults = true;
        session.onstart = () => {
            if (disposed) return;
            setVoice('listening');
            showSpeech('正在听写，完成后可编辑文字。');
        };
        session.onresult = event => {
            if (disposed) return;
            const results = Array.from(event.results);
            transcript = results.filter(result => result.isFinal).map(result => result[0].transcript).join(' ');
            const interim = results.filter(result => !result.isFinal).map(result => result[0].transcript).join(' ');
            if (interim) showSpeech('听写中 · ' + interim);
        };
        session.onerror = event => {
            failed = true;
            if (!disposed) showSpeech(event.error === 'not-allowed' ? '浏览器未授予麦克风权限。' : '语音输入失败，请重试。');
        };
        session.onend = () => {
            if (recognition !== session || disposed) return;
            recognition = null;
            appendTranscript(transcript);
            setVoice('idle');
            if (!failed) showSpeech(transcript ? '已填入输入框，可以编辑后发送。' : '没有听到清晰的语音。');
        };
        try {
            session.start();
        } catch {
            recognition = null;
            setVoice('idle');
            showSpeech('无法开始浏览器听写，请重试。');
        }
    }

    async function startLocalRecording() {
        try {
            const stream = await navigator.mediaDevices.getUserMedia({audio: true});
            if (disposed) {
                stream.getTracks().forEach(track => track.stop());
                return;
            }
            mediaStream = stream;
            const recorder = new MediaRecorder(stream);
            mediaRecorder = recorder;
            const chunks = [];
            let bytes = 0;
            recorder.ondataavailable = event => {
                if (!event.data.size) return;
                bytes += event.data.size;
                if (bytes <= 10_000_000) chunks.push(event.data);
                else if (recorder.state === 'recording') recorder.stop();
            };
            recorder.onstop = async () => {
                stream.getTracks().forEach(track => track.stop());
                mediaStream = null;
                mediaRecorder = null;
                if (disposed) return;
                if (bytes > 10_000_000 || bytes === 0) {
                    setVoice('idle');
                    showSpeech(bytes ? '录音超过 10 MB，请缩短后重试。' : '本次录音没有收到音频。');
                    return;
                }
                setVoice('transcribing');
                showSpeech('正在使用本地 Whisper 转写……');
                try {
                    const mediaType = (recorder.mimeType || 'audio/webm').split(';')[0];
                    const data = new Uint8Array(await new Blob(chunks).arrayBuffer());
                    if (disposed) return;
                    let binary = '';
                    for (const byte of data) binary += String.fromCharCode(byte);
                    const result = await ui.api('voice/transcribe', 'POST', {
                        audio_base64: btoa(binary), media_type: mediaType, language: 'zh',
                    });
                    if (disposed) return;
                    appendTranscript(result.text);
                    showSpeech(result.text?.trim() ? '已填入输入框，可以编辑后发送。' : '没有听到清晰的语音。');
                } catch {
                    if (!disposed) showSpeech('本机转写失败，请重试或改用文字。');
                } finally {
                    if (!disposed) setVoice('idle');
                }
            };
            recorder.onerror = () => {
                recorder.onstop = null;
                stream.getTracks().forEach(track => track.stop());
                mediaStream = mediaRecorder = null;
                if (!disposed) {
                    setVoice('idle');
                    showSpeech('录音中断，请检查麦克风后重试。');
                }
            };
            recorder.start(600);
            setVoice('listening');
            showSpeech('正在本地录音，再点一次停止并转写。');
        } catch {
            mediaStream?.getTracks().forEach(track => track.stop());
            mediaStream = mediaRecorder = null;
            if (!disposed) {
                setVoice('idle');
                showSpeech('无法使用麦克风，请检查网页或系统权限。');
            }
        }
    }

    voiceInput.onclick = () => {
        if (voicePhase === 'listening') {
            if (mediaRecorder?.state === 'recording') {
                setVoice('transcribing');
                showSpeech('正在准备转写…');
                mediaRecorder.stop();
            } else if (recognition) {
                setVoice('transcribing');
                showSpeech('正在完成听写…');
                recognition.stop();
            }
            return;
        }
        if (!canListen) return;
        stopAudio();
        setVoice('requesting');
        showSpeech('等待麦克风权限…');
        if (localAsr) startLocalRecording();
        else startBrowserRecognition();
    };

    speakReply.onclick = () => speakTurn();
    async function speakTurn(selected) {
        if (speakReply.disabled) return;
        if (preparingSpeech || voicePhase === 'speaking') {
            const stopping = !selected || speakingTurn === selected.id;
            stopAudio();
            if (stopping) {
                showSpeech('朗读已停止。');
                return;
            }
        }
        const turn = selected || latestTurns.findLast(turn => turn.reply);
        const reply = turn?.reply;
        if (!reply) return;
        speakingTurn = turn.id;
        const label = selected ? '这条回答' : '最新回答';
        const ticket = ++speechTicket;
        preparingSpeech = true;
        syncInteraction();
        showSpeech('正在准备朗读…');
        const finish = message => {
            if (ticket !== speechTicket || disposed) return;
            stopAudio();
            showSpeech(message);
        };
        const playing = message => {
            if (ticket !== speechTicket || disposed) return;
            preparingSpeech = false;
            setVoice('speaking');
            showSpeech(message);
        };
        if (voice.local_tts) {
            try {
                const response = await ui.apiResponse('voice/speak', 'POST', {text: reply});
                const blob = await response.blob();
                if (ticket !== speechTicket || disposed) return;
                localAudioUrl = URL.createObjectURL(blob);
                const audio = new Audio(localAudioUrl);
                localAudio = audio;
                audio.onplaying = () => {
                    playing('正在本地朗读' + label + '。');
                };
                audio.onended = () => finish('本地朗读完成。');
                audio.onerror = () => finish('未能播放本机语音。');
                try {
                    await audio.play();
                } catch (error) {
                    if (ticket !== speechTicket || disposed) return;
                    if (error.name !== 'NotAllowedError') throw error;
                    audio.controls = true;
                    audio.className = 'reply-player';
                    audio.setAttribute('aria-label', '播放' + label);
                    speechStatus.after(audio);
                    showSpeech('语音已生成，请点击播放键朗读。');
                }
            } catch {
                finish('本机朗读失败，请重试。');
            }
            return;
        }
        if (!canSpeak) return;
        try {
            const utterance = new SpeechSynthesisUtterance(reply);
            browserSpeech = utterance;
            utterance.lang = 'zh-CN';
            utterance.onstart = () => playing('正在通过浏览器朗读' + label + '。');
            utterance.onend = () => finish('朗读完成。');
            utterance.onerror = () => finish('浏览器朗读失败。');
            speechSynthesis.speak(utterance);
        } catch {
            finish('浏览器朗读失败。');
        }
    }
    syncInteraction();
    const progress = ui.el('p', 'Enter 发送 · Shift+Enter 换行', 'muted compose-progress');
    progress.setAttribute('role', 'status');
    p.append(progress);
    const send = ui.button('发送', async () => {
        if (inFlight || text.disabled || !ui.validateFields(text)) return false;
        const sent = text.value;
        inFlight = true;
        text.disabled = true;
        pendingPreview = {text: sent, time: Date.now()};
        followLatest = true;
        drawTurns();
        syncInteraction();
        progress.textContent = '已提交，正在等待服务回应…';
        try {
            const result = await ui.api('turns', 'POST', {text: sent, routing: routing.value});
            if (disposed) return false;
            const failed = result.error || ['interrupted', 'failed'].includes(result.status);
            if (!failed) {
                text.value = '';
                text.dispatchEvent(new Event('input', {bubbles:true}));
            }
            progress.textContent = failed
                ? (result.error ? explain(result.error) : '本轮未完成。') + ' 已保留原文。'
                : result.memory_proposal_ids?.length ? '有 ' + result.memory_proposal_ids.length + ' 条记忆提案等待审阅。' : '已收到回答。';
            const request = ++readSequence;
            latestTurns = [...latestTurns.filter(turn => turn.id !== result.id), result];
            if (result.reminder || result.card_reminder || result.card_response) {
                const links = await readChatCards(ui, [result]);
                if (!disposed && request === readSequence) {
                    for (const linked of links) {
                        if (latestCards.some(card => card.id === linked.id)) updateCard(linked);
                        else latestCards.push(linked);
                    }
                }
            }
            return false;
        } catch (error) {
            if (disposed) return false;
            progress.textContent = '发送未完成，已保留原文。';
            throw error;
        } finally {
            pendingPreview = null;
            inFlight = false;
            text.disabled = false;
            if (!disposed) {
                syncInteraction();
                drawTurns();
                if (document.activeElement === document.body) text.focus({preventScroll:true});
            }
        }
    });
    composerTools.prepend(send);
    text.addEventListener('keydown', event => {
        if (
            event.key === 'Enter'
            && !event.shiftKey
            && !event.repeat
            && !event.isComposing
            && event.keyCode !== 229
        ) {
            event.preventDefault();
            send.click();
        }
    });
    const history = ui.panel('对话记录');
    history.classList.add('conversation-panel');
    const timeline = ui.el('div', undefined, 'chat-timeline');
    p.before(timeline);
    timeline.append(history, p);
    panelPair(ui, timeline, foldPanel(ui, tools)).classList.add('chat-workbench', 'task-sequence');
    p.classList.add('chat-composer');
    p.querySelector(':scope > h2').classList.add('visually-hidden');
    const toolbar = ui.el('div', undefined, 'conversation-toolbar');
    const jumpLatest = ui.el('button', '跳到最新', 'button button-secondary');
    jumpLatest.type = 'button';
    jumpLatest.hidden = true;
    toolbar.append(jumpLatest);
    const output = ui.el('div', undefined, 'conversation-scroll');
    output.tabIndex = 0;
    output.setAttribute('aria-label', '对话记录');
    output.setAttribute('aria-live', 'polite');
    let turnLimit = 30;
    const earlier = ui.el('button', '', 'button button-secondary');
    earlier.type = 'button';
    earlier.hidden = true;
    toolbar.prepend(earlier);
    history.append(toolbar, output);
    let followLatest = true, destination = ui.recordDestination;
    const updateFollowState = () => {
        const distance = output.scrollHeight - output.scrollTop - output.clientHeight;
        followLatest = distance < 48;
        jumpLatest.hidden = followLatest;
        toolbar.hidden = earlier.hidden && jumpLatest.hidden;
    };
    output.addEventListener('scroll', updateFollowState, {passive: true});
    jumpLatest.onclick = () => {
        followLatest = true;
        output.scrollTo({top: output.scrollHeight, behavior: 'smooth'});
        jumpLatest.hidden = true;
        toolbar.hidden = earlier.hidden;
    };
    earlier.onclick = () => {
        turnLimit += 30;
        followLatest = false;
        drawTurns(true);
    };
    async function refresh() {
        const request = ++readSequence;
        const turns = (await ui.api('turns')).filter(t => !isReminderDelivery(t) || t.reply);
        if (disposed || request !== readSequence) return;
        const [cards] = await Promise.all([readChatCards(ui, turns),
            turns.some(helpId) && requests.read()]);
        if (disposed || request !== readSequence) return;
        latestTurns = turns;
        if (destination) {
            const index = turns.findIndex(turn => turn.id === destination);
            if (index >= 0) {
                turnLimit = Math.max(turnLimit, turns.length - index);
                followLatest = false;
            }
        }
        // A response to a button can overtake a list request. Never restore retired buttons.
        const known = new Map(latestCards.map(card => [card.id, card]));
        latestCards = cards.map(card => known.get(card.id)?.revision > card.revision ? known.get(card.id) : card);
        syncInteraction();
        drawTurns();
    }
    function updateCard(updated) {
        if (disposed) return;
        const changed = new Set();
        for (const item of Array.isArray(updated) ? updated : [updated]) {
            const index = latestCards.findIndex(card => card.id === item.id);
            if (index < 0 || latestCards[index].revision >= item.revision) continue;
            latestCards[index] = item;
            changed.add(item.id);
        }
        // A list query and a delivery may both display the same task.
        for (const {turn, target, ids} of visibleTasks.values()) {
            if (!ids.some(id => changed.has(id))) continue;
            const current = conversationCards([turn], latestCards).get(turn.id);
            if (!current) return drawTurns();
            renderTaskCard(ui, current, target, updateCard, {inChat:true, expandedGroups});
        }
    }
    function drawTurns(prepending = false) {
        if (!output.isConnected) return;
        clearTimeout(approvalExpiry);
        approvalExpiry = scheduleApprovalExpiry(latestCards, () => { if (!disposed) drawTurns(); });
        const previousTop = output.scrollTop;
        const previousHeight = output.scrollHeight;
        const unseen = Math.max(0, latestTurns.length - turnLimit);
        earlier.hidden = unseen === 0;
        earlier.textContent = '查看更早的对话 · ' + unseen;
        toolbar.hidden = earlier.hidden && jumpLatest.hidden;
        const focused = output.contains(document.activeElement) ? document.activeElement : null;
        output.replaceChildren();
        if (!latestTurns.length && !pendingPreview) output.append(ui.el('p', '从一条消息开始。', 'muted'));
        visibleTasks.clear();
        const previousDynamic = visibleDynamic;
        visibleDynamic = new Map();
        const cards = conversationCards(latestTurns, latestCards);
        const latestHelp = new Map();
        const visible = latestTurns.slice(-turnLimit);
        for (const turn of visible) {
            const id = helpId(turn);
            if (id) latestHelp.set(id, turn.id);
        }
        for (const t of visible) {
            const article = ui.el('article', undefined, 'conversation');
            article.dataset.workId = t.id;
            if (t.text) article.append(ui.el('p', t.text, 'user-message'));
            const help = helpId(t);
            if (help) {
                const row = latestHelp.get(help) === t.id && requests.card(help);
                article.append(row || ui.el('p', t.reply, 'assistant-message'));
                const center = ui.el('a', '查看求助与授权', 'help-link');
                linkSection(center, 'mac', 4);
                article.append(center);
                output.append(article);
                continue;
            }
            const card = cards.get(t.id);
            if (card) {
                const target = ui.el('section');
                if (card.rows && t.model_route?.provider === 'initiative' && t.reply) {
                    article.append(ui.el('p', t.reply, 'assistant-message'));
                }
                const ids = card.rows ? card.rows.map(row => row.card.id) : [card.id];
                visibleTasks.set(t.id, {turn:t, target, ids});
                renderTaskCard(ui, card, target, updateCard, {inChat:true, expandedGroups});
                article.append(target);
                output.append(article);
                continue;
            }
            const dynamic = dynamicCard(ui, t, canSpeak ? speakTurn : null, previousDynamic.get(t.id));
            if (dynamic) {
                visibleDynamic.set(t.id, dynamic);
                article.append(dynamic.root);
            } else {
                article.append(ui.el('p', displayDates(t.reply) || (t.error ? explain(t.error) : t.status === 'pending' ? '正在处理……' : '已中断'), 'assistant-message'));
            }
            if (t.reply?.includes('（来源：Apple Weather）')) {
                const source = ui.el('a', ' Weather · 数据来源');
                source.href = 'https://developer.apple.com/weatherkit/data-source-attribution/';
                source.target = '_blank';
                source.rel = 'noopener noreferrer';
                article.append(source);
            }
            const r = t.model_route;
            if (t === latestTurns.at(-1) && t.status === 'completed' && r?.provider === 'searxng' &&
                    ['verification','login','permission'].includes(r.browser_gate)) {
                const expires = Date.parse(t.finished_at || t.created_at) + 180000;
                if (expires > Date.now()) {
                    const box = ui.el('section', undefined, 'panel');
                    box.append(ui.el('strong', 'Mac 浏览器 · 等待本人处理'),
                        ui.el('p', '请在 Mac 的官网窗口处理，回到结果页后再继续。'));
                    const respond = action => {
                        if (disposed || inFlight || latestTurns.at(-1) !== t || text.disabled) return;
                        if (Date.now() >= expires) {
                            box.replaceChildren(ui.el('p', '窗口已过期，请重新查询。'));
                            return;
                        }
                        if (text.value) {
                            progress.textContent = '输入框中有草稿，请先保留或发出草稿。';
                            return;
                        }
                        text.value = action;
                        text.dispatchEvent(new Event('input', {bubbles:true}));
                        send.click();
                    };
                    box.append(ui.button('继续核实网页', () => respond('继续核实网页')),
                        ui.button('结束', () => respond('结束网页核实'), 'secondary'));
                    article.append(box);
                }
            }
            if (isReminderDelivery(t) || t.reminder?.card_id || t.reminder?.approval_id || t.reminder?.items || t.card_reminder) {
                output.append(article);
                continue;
            }
            if (r && !t.card_response) {
                if (r.model) article.append(ui.el('small', (r.provider === 'memory' ? '来源记忆校验' : r.cloud_used ? '云副模型' : '本地主模型') + ' · ' + r.model + (taskLabels[r.task] ? ' · ' + taskLabels[r.task] + '任务' : '') + (r.local_profile && r.local_profile !== '默认' ? ' · ' + r.local_profile : '') + (r.cloud_used && r.cloud_profile && r.cloud_profile !== '默认' ? ' · ' + r.cloud_profile : '')));
                if (r.cloud_skip_reason) article.append(ui.el('p', explain(r.cloud_skip_reason), 'route-note'));
                if (r.local_outcome === 'needs_cloud' && !r.cloud_used) article.append(ui.el('p', '本机表示需要进一步协助，这条回答尚未解决问题。', 'route-note'))
            }
            article.append(ui.button('查看本轮回执', () => showTurnReceipt(ui, t.id), 'secondary'));
            if (t.memory_proposal_ids?.length) {
                const link = ui.el('a', '审阅本轮记忆提案');
                link.href = '#memories';
                article.append(link)
            }
            if (t.status === 'pending') article.append(ui.button('中断本轮', async () => {
                await ui.api('turns/' + t.id + '/cancel', 'POST', {});
                await refresh()
            }));
            output.append(article)
        }
        if (pendingPreview && !latestTurns.some(turn => turn.text === pendingPreview.text
            && (turn.status === 'pending' || Date.parse(turn.created_at) >= pendingPreview.time - 1500))) {
            const article = ui.el('article', undefined, 'conversation');
            article.append(ui.el('p', pendingPreview.text, 'user-message'), ui.el('p', '正在连接本机服务…', 'assistant-message'));
            output.append(article);
        }
        if (speakingTurn && !latestTurns.some(turn => turn.id === speakingTurn && turn.reply)) stopAudio();
        syncInteraction();
        if (focused && document.activeElement === document.body) {
            (focused.isConnected ? focused : output).focus({preventScroll:true});
        }
        const reveal = destination && !followLatest;
        destination = null;
        requestAnimationFrame(() => {
            if (reveal) {
                // The shell focuses the requested turn once the rest of the page is ready.
                updateFollowState();
            } else if (followLatest) {
                // Start a newly delivered long card at its title. A later refresh keeps the reader's position.
                const id = visible.at(-1)?.id;
                const card = !pendingPreview && visibleDynamic.get(id);
                output.scrollTop = card && card !== previousDynamic.get(id) && card.root.getBoundingClientRect
                    ? output.scrollTop + card.root.getBoundingClientRect().top - output.getBoundingClientRect().top
                    : output.scrollHeight;
                jumpLatest.hidden = true;
            } else {
                output.scrollTop = previousTop + (prepending ? Math.max(0, output.scrollHeight - previousHeight) : 0);
                jumpLatest.hidden = false;
            }
            toolbar.hidden = earlier.hidden && jumpLatest.hidden;
        });
    }
    if (ui.capabilities?.web_search) {
        const source = ui.el('a', '查找网页来源', 'button button-secondary');
        linkSection(source, 'world', 2);
        tools.append(source);
    }
    await Promise.all([refresh(), mountCardComposer(ui, tools, text, progress)]);
    return {
        refresh,
        updateCard,
        dispose() {
            disposed = true;
            clearTimeout(approvalExpiry);
            recognition?.abort();
            if (mediaRecorder) {
                mediaRecorder.onstop = null;
                if (mediaRecorder.state !== 'inactive') mediaRecorder.stop();
            }
            mediaStream?.getTracks().forEach(track => track.stop());
            stopAudio();
        },
        onEvent: event => {
            if (!/^(input\.received|model\.|turn\.|card\.reminder_due$|initiative\.created$|message\.deleted$|session\.deleted$)/.test(event.type)) return false;
            if (event.type === 'model.dispatched' && inFlight) {
                progress.textContent = event.payload?.phase === 'cloud' ? '云副模型正在协助……' : '本地主模型正在处理……';
            }
            return true;
        }
    };
}

// SSE uses the same session as the API and resumes from the last event cursor.
export function resumeEventCursor(saved, head) {
    const cursor = Number(saved);
    return Number.isSafeInteger(cursor) && cursor > 0 ? Math.min(cursor, head) : head;
}

export function watchEvents(onEvent, onConnection, initialCursor = 0) {
    const abort = new AbortController();
    let cursor = Math.max(0, Number(initialCursor) || 0);
    let stopped = false;
    const reconnect = ms => new Promise(resolve => {
        const done = () => {
            clearTimeout(timer);
            abort.signal.removeEventListener('abort', done);
            resolve()
        };
        const timer = setTimeout(done, ms);
        abort.signal.addEventListener('abort', done, {
            once: true
        });
    });
    (async () => {
        while (!stopped) {
            try {
                const headers = {'Last-Event-ID': String(cursor)};
                const response = await fetch('/v2/stream', {
                    headers,
                    signal: abort.signal
                });
                if (response.status === 401) {
                    onEvent({type: 'session.expired'});
                    break;
                }
                if (!response.ok) throw Error('event_stream_unavailable');
                onConnection(true);
                const reader = response.body.getReader();
                const decoder = new TextDecoder();
                let buffer = '';
                while (!stopped) {
                    const {
                        done,
                        value
                    } = await reader.read();
                    if (done) break;
                    buffer += decoder.decode(value, {
                        stream: true
                    });
                    let index;
                    while ((index = buffer.indexOf('\n\n')) >= 0) {
                        const frame = buffer.slice(0, index);
                        buffer = buffer.slice(index + 2);
                        const data = frame.split('\n').find(x => x.startsWith('data: '));
                        if (data) {
                            const event = JSON.parse(data.slice(6));
                            if (event.type === 'session.expired' || (event.type === 'device.revoked' && event.seq == null)) {
                                onEvent(event);
                                stopped = true;
                                abort.abort();
                                break
                            }
                            if (event.seq > cursor) {
                                cursor = event.seq;
                                onEvent(event)
                            }
                        }
                    }
                }
            } catch (e) {
                if (stopped) break;
                onConnection(false)
            }
            if (!stopped) await reconnect(2000)
        }
    })();
    return () => {
        stopped = true;
        abort.abort()
    };
}

// Older paired devices can still be revoked while new clients sign in with the service password.
export async function renderDevices(ui) {
    const capabilities = await ui.api('capabilities');
    const inbox = ui.panel('发送文件');
    const downloads = ui.panel('可接收文件');
    const exchange = panelPair(ui, inbox, downloads);
    const picker = ui.el('input');
    picker.type = 'file';
    ui.controlLabel('选择待发送的文件', picker, inbox, {required:true, help:'确认发送后，同一所有者的已连接客户端可下载。单个文件最大 1 MiB。'});
    const list = ui.el('div', undefined, 'workspace-list');
    let transferRead = 0;
    const drawFiles = async () => {
        const request = ++transferRead;
        const files = await ui.api('transfers');
        if (request !== transferRead || !list.isConnected) return;
        list.replaceChildren();
        for (const file of [...files].reverse()) {
            const link = ui.el('a', undefined, 'download-file');
            link.append(ui.el('strong', file.filename), ui.el('small', file.size.toLocaleString() + ' 字节', 'muted'));
            link.setAttribute('aria-label', '下载 ' + file.filename);
            link.href = '/v2/transfers/' + encodeURIComponent(file.id);
            link.download = file.filename;
            list.append(link);
        }
        if (!files.length) list.append(ui.el('p', '暂无可接收文件。', 'workspace-empty'));
    };
    inbox.append(ui.button('确认发送文件', async () => {
        if (!ui.validateFields(picker)) return false;
        const file = picker.files[0];
        if (!file.size || file.size > 1048576) throw Error('请选择非空且不超过 1 MiB 的文件。');
        const bytes = new Uint8Array(await file.arrayBuffer());
        let binary = '';
        for (const byte of bytes) binary += String.fromCharCode(byte);
        await ui.api('transfers', 'POST', {filename:file.name, content_base64:btoa(binary)});
        if (picker.files[0] === file) picker.value = '';
        await drawFiles();
    }));
    downloads.append(ui.button('刷新文件列表', drawFiles, 'secondary'), list);
    await drawFiles().catch(() => list.append(ui.el('p', '当前服务未提供文件列表。', 'muted')));
    const access = ui.panel('设备登录');
    access.append(ui.el('p', '网页与原生应用共用服务密码。', 'muted'));
    if (capabilities.data_directory) access.append(ui.el('h3', '本机数据目录'), ui.el('code', capabilities.data_directory, 'storage-path'));
    const paired = ui.panel('旧版配对记录');
    const connections = panelPair(ui, access, paired);
    sectionNav(ui, 'devices', [['文件互传', exchange], ['连接与存储', connections]]);
    const devices = await ui.api('devices');
    if (!devices.length) paired.append(ui.el('p', '暂无旧版配对记录。', 'workspace-empty'));
    for (const d of devices) {
        const row = ui.el('div', undefined, 'row');
        row.append(ui.el('strong', d.name));
        row.append(ui.el('p', (d.status === 'active' ? '可用' : '已吊销') + ' · 配对时间：' + displayTime(new Date(d.created_at)), 'muted'));
        if (d.status === 'active') row.append(ui.confirmButton(
            '吊销此设备',
            '吊销「' + d.name + '」',
            '吊销后旧版连接凭据立即失效。新版应用可使用服务密码重新连接。',
            async () => {
                await ui.api('devices/' + encodeURIComponent(d.id) + '/revoke', 'POST', {});
                await ui.refresh()
            }
        ));
        paired.append(row)
    }
}
