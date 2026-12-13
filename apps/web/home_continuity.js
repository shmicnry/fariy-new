// All devices consult the same owner queue. Never replay a write after reconnecting.
const statusNames = {
    queued: '排队中', paused: '已暂停', running: '执行中', awaiting_approval: '待批准',
    failed: '未完成', blocked: '待协助', unknown: '结果待核实', completed: '已完成', cancelled: '已取消'
};
const workerNames = {
    running: '运行中', degraded: '运行异常', offline: '已离线', stale: '心跳过期',
    invalid: '状态待核实', missing: '未收到心跳'
};
const names = {game: '游戏', read: '阅读', music: '音乐', video: '视频', douyin: '抖音', desktop: '操作应用'};
const operations = {pause: '暂停交接', resume: '继续此任务', recheck: '重新检查任务', cancel: '取消此任务'};
const safeStates = {
    pause: ['queued', 'running'], resume: ['paused'],
    recheck: ['blocked', 'failed', 'unknown', 'awaiting_approval'],
    cancel: ['queued', 'running', 'paused', 'failed', 'blocked', 'awaiting_approval']
};
const date = value => new Date(value).toLocaleString();

export async function continuityPanel({ui, state, space, section, bar, note, select}) {
    const {api, el, button, confirmButton} = ui;
    const area = section('跨设备接力与运行状态');
    const output = el('div');
    const notice = el('p', '', 'muted');
    notice.setAttribute('role', 'status');
    let generation = 0, pending = false;
    const title = task => {
        const source = state.knowledge?.find(row => (row.space || 'life') === space && row.id === task.knowledge_id);
        const name = task.kind === 'learn' ? (source ? '学习《' + source.title + '》' : '资料学习') :
            task.kind === 'explore' ? '自主探索' : names[task.activity] || '居家活动';
        return name + ' · ' + statusNames[task.status] + ' · ' + task.id.slice(0, 6);
    };
    const change = async (task, operation, version) => {
        if (pending || version !== generation || area.isConnected === false) return false;
        pending = true;
        ++generation;
        output.replaceChildren();
        notice.textContent = '正在核对任务版本…';
        let updated = false;
        try {
            const result = await api('home/continuity/' + task.id + '/' + operation, 'POST',
                {space, revision: task.revision});
            if (result.id !== task.id || result.space !== space || !Object.hasOwn(statusNames, result.status)) {
                throw Error('unexpected_result');
            }
            updated = true;
            notice.textContent = '后台回执 · ' + statusNames[result.status];
        } catch (error) {
            const message = String(error.message);
            notice.textContent = message.includes('revision_conflict') ?
                '另一台设备或后台已更新任务。请刷新接力状态，核对最新进度。' :
                /^(401|403|404|410) /.test(message) ?
                    '会话、权限或来源已变化。请先核对授权，再刷新接力状态。' :
                    '未能确认操作结果。请刷新接力状态后核对，不会自动重试。';
            if (operation === 'cancel') ui.closeDialog?.();
        } finally {
            pending = false;
        }
        if (updated) await load(0, true);
        // confirmButton closes only on a successfully acknowledged cancellation.
        return operation === 'cancel' && updated;
    };
    const detail = (task, version) => {
        const row = el('article', undefined, 'memory-row');
        row.append(el('h4', title(task)),
            note('计划 ' + date(task.due_at) + ' · 检查点 ' + task.checkpoint + ' · 已尝试 ' + task.attempts + ' 次'),
            el('p', task.next_step));
        const actions = bar();
        for (const op of task.actions) {
            if (task.expired || !Object.hasOwn(operations, op) || !safeStates[op].includes(task.status)) continue;
            const run = () => change(task, op, version);
            if (op === 'cancel') {
                actions.append(confirmButton(operations.cancel, '取消这项任务？',
                    '所有设备都会看到取消状态。已经执行的操作无法撤回。', run));
            } else {
                const label = task.status === 'unknown' && op === 'recheck' ? '只核对回执' : operations[op];
                actions.append(button(label, run, op === 'resume' ? 'primary' : 'secondary'));
            }
        }
        row.append(actions);
        return row;
    };
    const render = (data, version, offset) => {
        const {worker, backlog: b, history, tasks, recent} = data;
        if (data.space !== space || !Object.hasOwn(workerNames, worker.status) ||
            ![...tasks, ...recent].every(t => t.space === space && Object.hasOwn(statusNames, t.status) &&
                Number.isInteger(t.revision) && Array.isArray(t.actions))) throw Error('invalid_snapshot');
        const body = el('div');
        const pulse = worker.heartbeat_at ? ' · 最后心跳 ' + date(worker.heartbeat_at) : '';
        body.append(el('h4', '后台服务 · ' + workerNames[worker.status] + pulse));
        if (worker.started_at) body.append(note('本次启动 ' + date(worker.started_at) +
            (worker.cycle ? ' · 已运行 ' + worker.cycle + ' 轮' : '')));
        if (worker.advice) body.append(note(worker.advice));
        const cycle = data.home_cycle;
        if (cycle?.status === 'backoff' || cycle?.status === 'due') {
            body.append(el('strong', '家庭活动 · 连续失败 ' + cycle.failures + ' 次'),
                note('上次失败 ' + date(cycle.failed_at) + '。' + (cycle.status === 'backoff' ?
                    '下次检查最早在 ' + date(cycle.retry_at) + '。' : '等待后台下一轮检查。') +
                    '请先核对任务回执，避免重复提交。'));
        } else if (cycle?.status === 'recovered') {
            body.append(note('家庭活动 · 已恢复，上次恢复时间 ' + date(cycle.recovered_at) + '。'));
        } else if (cycle?.status === 'invalid') {
            body.append(note('家庭活动记录异常，请检查后端存储，等待下一轮检查。'));
        }
        body.append(note('本空间未结束 ' + b.open + ' 项 · 到期排队 ' + b.due + ' 项 · 跨日积压 ' + b.carried +
            ' 项 · 待批准 ' + b.awaiting_approval + ' 项 · 需核实 ' + b.attention + ' 项'),
            note('近 ' + history.days + ' 天完成 ' + history.completed + ' 项，取消 ' + history.cancelled +
                ' 项，有过异常 ' + history.incidents + ' 项，找回回执 ' + history.recovered + ' 项。'));
        if (b.expired) body.append(note('有 ' + b.expired + ' 项执行超时，请先恢复后台并等待核对原回执。'));
        if (b.oldest_due_at && (b.carried || Date.parse(data.as_of) - Date.parse(b.oldest_due_at) >= 300000)) {
            body.append(note('最早到期 ' + date(b.oldest_due_at) + '。后台恢复后按计划顺序处理，请勿重复创建。'));
        }
        if (data.selection === 'single' && tasks.length === 1) body.append(detail(tasks[0], version));
        else if (data.selection === 'choose' && tasks.length) {
            const picker = select(body, '选择接力任务', {
                '': '有多项任务，请选择', ...Object.fromEntries(tasks.map(t => [t.id, title(t)]))
            });
            const chosen = el('div');
            picker.addEventListener('change', () => {
                const selected = tasks.find(t => t.id === picker.value);
                chosen.replaceChildren(...(selected ? [detail(selected, version)] : []));
            });
            body.append(chosen);
        } else if (data.selection === 'none') body.append(note('当前空间没有待接力的任务。'));
        else body.append(note('任务列表已经变化，请刷新接力状态。'));
        const pager = bar();
        if (offset) pager.append(button('返回首批任务', () => load(0), 'secondary'));
        if (data.next_offset != null) pager.append(button('查看下一批任务', () => load(data.next_offset), 'secondary'));
        body.append(pager);
        if (recent.length) {
            body.append(el('h4', '近期创建且已结束的任务'));
            for (const task of recent) body.append(note(title(task) + ' · 检查点 ' + task.checkpoint));
        }
        output.replaceChildren(body);
    };
    async function load(offset = 0, keepReceipt = false) {
        if (pending) return false;
        const version = ++generation;
        output.replaceChildren();
        if (!keepReceipt) notice.textContent = '正在核对接力状态…';
        try {
            const data = await api('home/continuity?space=' + encodeURIComponent(space) + '&offset=' + offset);
            if (version !== generation) return false;
            render(data, version, offset);
            if (!keepReceipt) notice.textContent = '核对时间 ' + date(data.as_of);
        } catch {
            if (version === generation) {
                notice.textContent = '无法读取最新任务。请检查连接和居家授权，再刷新接力状态。';
            }
        }
        return false;
    }
    area.append(note('暂停交接后，另一台已登录同一主人账号的设备可以从已保存的检查点继续。恢复排队后仍由后端 Mac 执行。'),
        bar(button('刷新接力状态', () => load(), 'secondary')), notice, output);
    area.addEventListener('toggle', () => { if (area.open) void load(); });
    await load();
}
