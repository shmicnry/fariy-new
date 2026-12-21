import {displayTime} from './display-time.js';
const labels = {
    queued: '排队中', paused: '已暂停', running: '执行中', completed: '已完成',
    cancelled: '已取消', awaiting_approval: '待批准', blocked: '待协助',
    failed: '未完成', unknown: '结果待核实'
};
const names = {game: '玩游戏', read: '看书', music: '听歌', video: '看视频', douyin: '浏览抖音', desktop: '操作应用'};
const commands = {
    start: '开始', open: '打开', observe: '核对前台', next: '下一项', previous: '上一项',
    play_pause: '播放或暂停', scan: '识别窗口状态', up: '上', down: '下', left: '左', right: '右',
    click: '计算器按键'
};
const options = {
    game: ['up', 'down', 'left', 'right', 'scan'], read: ['next', 'previous'],
    music: ['play_pause'], video: ['play_pause'], douyin: ['next', 'previous', 'play_pause', 'scan'],
    desktop: ['click']
};
const advice = {
    home_activity_denied: '请先在居家设置中允许这项活动和所需的桌面权限。',
    home_preferences_changed: '居家设置已更改，请核对新权限，再重新检查任务。',
    home_stopped: '居家活动已停止，继续前请重新确认权限。',
    exploration_disabled: '探索需要同时开启自主活动和自动学习。',
    space_tool_disabled: '请先在这个空间启用对应的导入或学习工具。',
    source_revoked: '来源已撤回，请选择有效的资料版本。',
    knowledge_not_found: '这个空间中找不到该版本，请刷新资料列表。',
    home_source_unavailable: '没有找到合适的文件，请检查书架和影音目录。',
    desktop_busy: 'Mac 正在使用或暂时无法确认空闲，请稍后重新检查。',
    outcome_unknown: '上次操作的结果尚未确定。请先核对 Mac，系统不会重复发出操作。',
    task_interrupted: '上一步被中断，已保留最后确认的进度。',
    approval_expired: '授权范围有变化，请重新检查任务后再批准。',
    revision_conflict: '任务已经更新，请刷新任务列表后重试。',
    source_host_not_allowed: '请检查允许访问的来源域名。',
    request_list_unavailable: '暂时无法核对求助卡，请刷新后再查看任务。',
    login_required: '请在后端 Mac 上完成登录，再重新检查任务。'
};
const stamp = value => displayTime(new Date(value));
const desktopPlan = task => task.desktop_plan === true || Object.hasOwn(task.approval || {}, 'plan');

export async function taskPanel({ui, space, state, bar, note, section, select, input}) {
    const {el, button, api, showToast} = ui;
    const area = section('任务与续办');
    const list = el('div');
    const prefs = state.preferences;
    const knowledge = state.knowledge.filter(item => (item.space || 'life') === space);
    const title = task => {
        if (task.action === 'practice') return '软件技能练习';
        if (desktopPlan(task)) return 'Mac 桌面操作计划';
        if (task.kind === 'learn') {
            const source = knowledge.find(item => item.id === task.knowledge_id);
            return source ? '学习《' + source.title + '》第 ' + source.version + ' 版' : '资料学习';
        }
        return task.kind === 'explore' ? '探索 · ' + (names[task.activity] || '自动选择') :
            names[task.activity] + ' · ' + commands[task.action];
    };
    const report = error => {
        const code = Object.keys(advice).find(k => String(error.message).includes(k));
        showToast(advice[code] || (String(error.message).startsWith('422') ?
            '请检查时间、应用名称和来源格式。抖音链接只支持不带参数的公开视频、笔记或短链。' :
            '未能确认操作结果，请先刷新任务列表并核对状态。'), 'error');
        return false;
    };
    let sequence = 0;
    const load = async () => {
        const request = ++sequence;
        try {
            const data = await api('home/tasks?space=' + encodeURIComponent(space));
            if (request !== sequence) return;
            list.replaceChildren(...data.tasks.map(row));
            if (!data.tasks.length) list.append(note('这个空间还没有任务。'));
        } catch {
            if (request === sequence) list.replaceChildren(note('任务列表暂时不可用，请检查居家设置并刷新。'));
        }
    };
    const submit = async (path, body) => {
        try {
            const task = await api('home/tasks' + path, 'POST', body);
            await load();
            showToast('任务' + (labels[task.status] || '已更新'));
        } catch (error) {
            report(error);
        }
        return false;
    };
    const change = (task, op, label, variant = 'secondary') => button(label,
        () => submit('/' + task.id + '/' + op, {revision: task.revision}), variant);
    const detail = async (task, box) => {
        try {
            const item = await api('home/tasks/' + task.id);
            box.replaceChildren(el('h4', '任务进度 · ' + labels[item.status]));
            // A legacy approval describes only the first action of a desktop plan.
            const plan = desktopPlan(task) || desktopPlan(item);
            const pending = plan && item.status === 'awaiting_approval';
            let help;
            try {
                if (item.approval || pending) help = await ui.requests?.forTask(item.id);
            } catch (error) {
                if (!plan) throw error;
            }
            if (help) {
                if (pending && typeof item.approval?.plan === 'string') box.append(el('p', item.approval.plan));
                box.append(note('该任务需要在求助卡中确认。'),
                    button('前往求助卡', () => ui.requests.open(help.id), 'secondary'));
                if (help.status === 'expired' && !help.actions?.length && !(plan && item.attempts > 0)) {
                    box.append(change(item, 'recheck', '重新检查'));
                }
            } else if (pending) {
                box.append(note('请到「求助与授权」查看完整计划并确认。'));
            } else if (!plan && item.approval) {
                const a = item.approval;
                const source = state.sources?.find(file => file.id === a.source);
                const target = a.url || [names[a.activity], commands[a.action], a.application || '按已授权应用匹配',
                    a.control, source?.title || a.source].filter(Boolean).join(' · ');
                box.append(el('p', target), note('这次批准仅用于当前任务。设置改变后需要重新核对。'),
                    bar(change(item, 'approve', '批准任务', 'primary'), change(item, 'recheck', '重新检查')));
            }
            for (const event of item.events) {
                box.append(note([stamp(event.at), labels[event.status], '检查点 ' + event.checkpoint,
                    advice[event.code]].filter(Boolean).join(' · ')));
            }
        } catch (error) {
            report(error);
        }
    };
    function row(task) {
        const plan = desktopPlan(task);
        const attempted = plan && task.attempts > 0 && ['blocked', 'failed', 'paused'].includes(task.status);
        const item = el('article', undefined, 'memory-row');
        const box = el('div');
        box.setAttribute('aria-live', 'polite');
        const actions = bar(button('查看任务详情', () => detail(task, box), 'secondary'));
        item.append(el('h4', title(task) + ' · ' + labels[task.status]),
            note('计划 ' + stamp(task.due_at) + ' · 检查点 ' + task.checkpoint + ' · 尝试 ' + task.attempts + ' 次'));
        if (attempted) {
            item.append(note('这项计划已尝试执行。请先核对 Mac 上的结果，仍需操作时请在对话中提交新计划。'));
        } else if (task.code) item.append(note(advice[task.code] || '请检查来源与权限，核实后再继续。'));
        const local = task.kind !== 'activity' || (task.action === 'start' && ['game', 'read'].includes(task.activity));
        if (task.status === 'queued' || (task.status === 'running' && local)) {
            actions.append(change(task, 'pause', '暂停任务'));
        }
        if (!attempted && task.status === 'paused') actions.append(change(task, 'resume', '继续任务', 'primary'));
        if (!attempted && ['blocked', 'failed', 'unknown'].includes(task.status)) {
            actions.append(change(task, 'recheck', plan && task.status === 'unknown' ? '只核对回执' : '重新检查'));
        }
        if (!['cancelled', 'completed'].includes(task.status)) actions.append(change(task, 'cancel', '取消任务', 'danger'));
        item.append(actions, box);
        return item;
    }

    area.append(note('按当前设备的本地时间安排。后端 Mac 休眠时，任务会等到唤醒后再执行。'),
        bar(button('刷新任务列表', load, 'secondary')), list);
    const when = input(area, '计划时间', 'input', {help: '留空时尽快执行。此时间也适用于下方的资料学习。'});
    when.type = 'datetime-local';
    const schedule = data => {
        if (!when.reportValidity()) return false;
        if (when.value) data.due_at = new Date(when.value).toISOString();
        return submit('', {space, ...data});
    };
    if (space === 'life' && prefs) {
        const grid = el('div', undefined, 'home-grid');
        const kind = select(grid, '任务类型', {activity: '居家活动', explore: '自主探索'});
        const activity = select(grid, '任务活动', {});
        const action = select(grid, '任务动作', {});
        const application = input(grid, '任务应用', 'input', {help: '填写已授权的应用名，留空自动匹配。'});
        const control = select(grid, '任务按键', Object.fromEntries([...Array.from('0123456789+-×÷=.'), 'AC'].map(k => [k, k])));
        const source = select(grid, '任务文件', {});
        const url = input(grid, '抖音公开链接', 'input', {help: '支持视频、笔记和抖音短链，请去掉查询参数。'});
        url.type = 'url';
        const show = (field, visible) => { field.closest('label').hidden = !visible; };
        const draw = () => {
            const direct = kind.value === 'activity';
            const file = ['read', 'music', 'video'].includes(activity.value) && ['start', 'open'].includes(action.value);
            const desktop = action.value !== 'start' || !['read', 'game'].includes(activity.value);
            show(action, direct);
            show(application, direct && desktop);
            show(control, direct && action.value === 'click');
            show(source, direct && file);
            show(url, !direct && activity.value === 'douyin');
        };
        const actions = () => {
            const current = activity.value;
            action.replaceChildren(...(current === 'desktop' ? [] : [new Option('开始', 'start')]),
                ...['open', 'observe', ...(options[current] || [])].map(k => new Option(commands[k], k)));
            source.replaceChildren(new Option('自动选择文件', ''),
                ...(state.sources || []).filter(file => file.kind === current).map(file => new Option(file.title, file.id)));
            draw();
        };
        const types = () => {
            const direct = kind.value === 'activity';
            const choices = prefs.activities.filter(k => direct || ['read','video','music','douyin'].includes(k));
            activity.replaceChildren(...(direct ? [] : [new Option('自动选择', '')]), ...choices.map(k => new Option(names[k], k)));
            actions();
        };
        kind.addEventListener('change', types);
        activity.addEventListener('change', actions);
        action.addEventListener('change', draw);
        types();
        const visible = field => !field.closest('label').hidden;
        area.append(grid, note('桌面操作和指定网址需要先授权，可从任务详情前往求助卡。'), button('安排任务', () => {
            const body = {kind: kind.value};
            if (activity.value) body.activity = activity.value;
            if (visible(url) && !url.reportValidity()) return false;
            for (const [key, field] of Object.entries({action, control, source, application, url})) {
                if (visible(field) && field.value.trim()) body[key] = field.value.trim();
            }
            return schedule(body);
        }));
    }
    if (knowledge.length) area.append(el('h4', '安排资料学习'));
    for (const item of knowledge) {
        area.append(bar(el('span', '《' + item.title + '》第 ' + item.version + ' 版'),
            button('学习这份资料', () => schedule({kind: 'learn', knowledge_id: item.id}), 'secondary')));
    }
    await load();
}
