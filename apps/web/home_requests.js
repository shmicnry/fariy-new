import {renderTodoSky} from './todo-sky.js';

// One owner snapshot backs both the Mac workspace and the cards in ordinary chat.
// Only the authenticated API supplies decisions. A message is never a form or a URL.
const categories = {
    permission: '操作授权', system: '系统权限', account: '账号登录', software: '应用安装',
    resource: '资源准备', payment: '费用确认', guidance: '需要建议'
};
const states = {
    pending: '待处理', snoozed: '稍后处理', checking: '核验中', resolved: '已处理',
    rejected: '已拒绝', expired: '已过期'
};
const activities = {game:'游戏', read:'阅读', music:'音乐', video:'视频', douyin:'抖音', desktop:'桌面操作'};
const choices = new Set(['allow_once','allow_always','check','handled','snooze','reject','reopen','select','cancel']);
const label = (map, key) => Object.hasOwn(map, key) ? map[key] : '';
const text = value => typeof value === 'string' && value.trim();
const valid = item => item && /^[\w-]+$/.test(text(item.id) || '') && Number.isSafeInteger(item.revision);
const elapsed = (item, now = Date.now()) => ['pending','snoozed'].includes(item.status)
    && item.expires_at && !(Date.parse(item.expires_at) > now);
const stateOf = (item, now) => elapsed(item, now) ? 'expired' : item.status;
const deadline = item => Date.parse(item.status === 'snoozed' ? item.snoozed_until : item.expires_at) || Infinity;
function requestTitle(item, grant) {
    if ((!grant && item.category !== 'permission') || item.title !== '打开应用') return item.title;
    switch (item.detail) {
        case '玩游戏 · Chess':
        case '操作应用 · Chess': return '打开国际象棋';
        case '操作应用 · Calculator': return '打开计算器';
        default: return item.title;
    }
}
const time = value => Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('zh-CN',
    {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit', hour12:false}) : '';

// A summary is derived from the same visible tickets as the list, not a second model or a success estimate.
export function requestSummary(items, now = Date.now()) {
    const pending = items?.filter(item => stateOf(item, now) === 'pending') || [];
    if (pending.length) {
        const next = Math.min(...pending.map(deadline));
        const minutes = Math.ceil((next - now) / 60000);
        const types = new Set(pending.map(item => label(categories, item.category) || '其他求助'));
        const hint = minutes <= 60 ? '最早一项将在 ' + minutes + ' 分钟内到期'
            : [...types].slice(0,3).join('  ·  ') + (types.size > 3 ? ' 等 ' + types.size + ' 类' : '');
        return {pending:pending.length, mood:'focus', title:'有 ' + pending.length + ' 件事想请你帮忙', hint, next};
    }
    const base = {pending:0, mood:'rest'};
    if (!items) return {...base, title:'暂时读不到求助记录', hint:'请检查连接后刷新。'};
    if (items.some(item => item.status === 'checking')) {
        return {...base,mood:'focus',title:'我正在核验处理结果',hint:'暂时不需要你操作。'};
    }
    const later = items.filter(item => stateOf(item, now) === 'snoozed').sort((a,b) => deadline(a)-deadline(b));
    if (later.length) {
        const resume = time(later[0].snoozed_until);
        return {...base,title:'已推迟 ' + later.length + ' 项求助',hint:resume ? '下一项将在 ' + resume + ' 恢复' : ''};
    }
    if (items.length && items.every(item => item.status === 'resolved')) {
        return {...base,mood:'done',title:'求助都处理好了',hint:'原任务进度可以在处理记录中查看。'};
    }
    return {...base,title:'暂时没有需要你帮忙的事',hint:'遇到需要你决定的事，我会在这里留言。'};
}

// Trusted, local strokes only. Metadata never supplies SVG elements, URLs or path data.
const strokes = {
    permission:'M12 2.5 20 5.4v6.2q0 6-8 10-8-4-8-10V5.4z M8.6 11.6l2.4 2.5 4.7-5',
    account:'M15.5 7.5a3.6 3.6 0 1 1-7.2 0 3.6 3.6 0 0 1 7.2 0 M4.5 20c0-3.8 3-6 7.3-6m2.3 3.9 2.2 2.2 4.5-5.1',
    system:'M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3 M12 14v3',
    software:'M4 3.5h6v6H4z M14 3.5h6v6h-6z M4 14h6v6H4z M14 17h6m-3-3v6',
    resource:'M3 6q0-1 1-1h6l2 2h8q1 0 1 1v10q0 1-1 1H4q-1 0-1-1z M3 10h18',
    payment:'M3 6q0-1 1-1h16q1 0 1 1v12q0 1-1 1H4q-1 0-1-1z M3 10h18M7 15h4',
    guidance:'M20 11a8 8 0 1 0-15 4l-1 5 5-1a8 8 0 0 0 11-8z M10 9a2 2 0 1 1 3 1.8q-1 .5-1 1.5M12 15h.01',
    stars:'M10 3q1 8 8 9-7 1-8 9-1-8-8-9 7-1 8-9z M19 2v6M16 5h6',
    clock:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l3 2',
    refresh:'M4 10a8 8 0 0 1 14-3l2 3m0-6v6h-6M20 14a8 8 0 0 1-14 3l-2-3m0 6v-6h6',
    sort:'M7 4v16m-3-3 3 3 3-3M12 5h9m-9 5h6m-6 5h3',
    granted:'M15 14a6 6 0 1 0-5-5l-7 7v5h5v-3h3v-3z M17 7.5h.01',
    check:'m4 12 5 5L20 6',
};
function mark(parent, key) {
    const doc = parent.ownerDocument;
    if (!doc?.createElementNS || !Object.hasOwn(strokes, key)) return;
    const svg = doc.createElementNS('http://www.w3.org/2000/svg','svg');
    const path = doc.createElementNS(svg.namespaceURI, 'path');
    path.setAttribute('d', strokes[key]);
    svg.setAttribute('class','help-symbol');
    svg.setAttribute('viewBox','0 0 24 24');
    svg.setAttribute('aria-hidden','true');
    svg.append(path);
    parent.append(svg);
}

export function helpId(turn) {
    const route = turn.model_route;
    if (turn.role === 'user' || turn.hidden_roles?.includes('assistant') || !turn.reply
        || route?.provider !== 'initiative' || route.trigger !== 'home_help') return null;
    return turn.help_id || route.help_id || route.source_id;
}

export function requestInbox(ui, redraw) {
    const {el, api, viewSignal} = ui;
    const doc = ui.view?.ownerDocument, win = doc?.defaultView;
    let snapshot, sequence = 0, saving = false, timer;
    // Snooze and expiry advance on the server clock even without a new event.
    function schedule() {
        if (!win || !viewSignal) return;
        win.clearTimeout(timer);
        const now = Date.now();
        let next = Infinity;
        for (const item of snapshot?.items || []) {
            if (!['pending','snoozed'].includes(item.status)) continue;
            for (const value of [item.expires_at, item.snoozed_until]) {
                const at = Date.parse(value);
                if (at > now) next = Math.min(next, at);
            }
        }
        if (Number.isFinite(next)) timer = win.setTimeout(sync, Math.min(next - now + 500, 2147483647));
    }
    async function read() {
        if (viewSignal?.aborted) return;
        const ticket = ++sequence;
        let result;
        try {
            const data = await api('home/requests', 'GET', undefined, viewSignal);
            if (Array.isArray(data.items) && Array.isArray(data.grants) && Number.isInteger(data.pending_count)) {
                result = {items:data.items.filter(valid), grants:data.grants.filter(valid), count:data.pending_count};
            }
        } catch (error) {
            if (/^404\b/.test(error.message)) result = {legacy:true};
        }
        if (ticket !== sequence || viewSignal?.aborted) return;
        snapshot = result || {};
        schedule();
        return snapshot;
    }
    async function refresh() {
        if (await read()) redraw();
        return false;
    }
    function sync(event) {
        if (event?.detail && !snapshot?.items?.some(item => item.task_id === event.detail)) return;
        if (snapshot && !saving && !doc?.hidden) return refresh();
    }
    if (viewSignal) {
        ui.view?.addEventListener('fairy-requests-changed', sync, {signal:viewSignal});
        doc?.addEventListener('visibilitychange', sync, {signal:viewSignal});
        viewSignal.addEventListener('abort', () => win?.clearTimeout(timer), {once:true});
    }

    function decision(item, action, option) {
        const revoke = !action;
        const name = revoke ? '撤销授权' : option?.label || action.label;
        const choice = action?.choice;
        const danger = revoke || choice === 'reject' || choice === 'cancel';
        const style = danger ? 'danger' : ['allow_once','check','handled'].includes(choice) ? 'primary' : 'secondary';
        const confirm = revoke || action.confirm || choice === 'allow_once' || choice === 'allow_always';
        const submit = async () => {
            if (viewSignal?.aborted) return false;
            if (confirm) ui.closeDialog();
            if (saving) return false;
            const entries = revoke ? snapshot?.grants : snapshot?.items;
            const current = entries?.find(row => row.id === item.id);
            const sameChoice = revoke || (Array.isArray(current?.actions) && current.actions.some(a =>
                a?.choice === choice && a.confirm === action.confirm && a.label === action.label));
            const sameOption = !option || (Array.isArray(current?.options) && current.options.some(o =>
                o?.id === option.id && o.label === option.label));
            if (!current || current.revision !== item.revision || current.status !== item.status
                || !sameChoice || !sameOption || elapsed(current)) {
                ui.showToast('状态已更新，请重新核对。', 'error');
                return refresh();
            }
            saving = true;
            const body = {revision:item.revision};
            if (!revoke) body.choice = choice;
            if (option) body.option = option.id;
            let error, receipt;
            try {
                const path = revoke ? 'grants/' + item.id + '/revoke' : 'requests/' + item.id + '/respond';
                receipt = await api('home/' + path, 'POST', body);
            } catch (failure) {
                error = /^40[49]|^410/.test(failure.message) ? '记录已更新，请核对最新状态。' :
                    '结果暂时无法确认，请核对状态。不会自动重试。';
            } finally {
                // Even an interrupted POST may have completed. Refresh, never retry it.
                await refresh();
                saving = false;
            }
            if (!viewSignal?.aborted) {
                if (error) ui.showToast(error, 'error');
                else ui.showToast(revoke ? '已撤销授权' : text(receipt?.outcome) || '已提交选择，请查看处理结果。');
            }
            return false;
        };
        if (!confirm) return ui.button(name, submit, style);
        const scope = choice === 'allow_always' ? '以后相同操作无需再次确认，可在求助与授权中撤销。'
            : revoke ? '今后需要重新授权。' : null;
        const detail = [requestTitle(item, revoke), item.detail || item.message, scope]
            .filter(Boolean).join(' · ');
        return ui.confirmButton(name, '确认' + name + '？', detail, submit, style);
    }

    function card(id, grant = false, compact = true) {
        const item = (grant ? snapshot?.grants : snapshot?.items)?.find(row => row.id === id);
        if (!item) return null;
        const state = grant ? 'granted' : stateOf(item);
        const category = grant ? 'granted' : label(categories, item.category) ? item.category : 'guidance';
        const row = el('article', undefined, 'help-card' + (compact ? ' help-chat' : ''));
        row.setAttribute('data-status', state);
        row.setAttribute('data-category', category);
        const badge = el('span', undefined, 'help-emblem');
        mark(badge, category);
        const heading = el('div', undefined, 'help-title');
        const title = text(requestTitle(item, grant)) || '';
        heading.append(el('h3', title));
        if (!grant) {
            const activity = label(activities, item.activity);
            const kind = [categories[category], activity && !title.includes(activity) ? activity : ''];
            heading.append(el('span', kind.filter(Boolean).join(' · '), 'help-kind'));
        }
        const meta = el('div', undefined, 'help-meta');
        const status = el('span', grant ? '生效中' : label(states, state) || '待核实', 'help-state');
        const created = time(item.created_at);
        const when = state === 'snoozed' && time(item.snoozed_until) ? time(item.snoozed_until) + ' 恢复'
            : state === 'pending' && time(item.expires_at) ? time(item.expires_at) + ' 到期' : created;
        if (when) {
            const date = el('small', when, 'help-date');
            if (created) date.title = '创建于 ' + created;
            if (state === 'pending' && Number.isFinite(deadline(item))) {
                date.setAttribute('data-deadline', String(deadline(item)));
                if (deadline(item) - Date.now() <= 3600000) date.setAttribute('data-urgent','');
            }
            mark(date, 'clock');
            meta.append(date);
        }
        meta.append(status);
        const content = el('div', undefined, 'help-description');
        if (text(item.message) && item.message !== item.title && (state === 'pending' || !item.outcome)) {
            content.append(el('p', item.message));
        }
        if (text(item.detail) && item.detail !== item.message) content.append(el('p', item.detail, 'help-detail'));
        if (['system','account'].includes(category) && ['pending','snoozed'].includes(state)
            && !/验证码|系统开关/.test([item.message, item.detail].join(''))) {
            content.append(el('p', '请在后端 Mac 的系统设置或官方页面完成操作。密码和验证码请勿发到聊天里。', 'help-safe'));
        }
        if (text(item.outcome)) content.append(el('p', item.outcome, 'help-outcome'));
        if (compact) {
            const cap = el('div', undefined, 'help-chat-heading');
            renderTodoSky(ui, cap, state === 'pending' ? 'focus' : state === 'resolved' ? 'done' : 'rest');
            cap.append(heading);
            row.append(cap, meta, content);
        } else row.append(badge, heading, meta, content);
        const buttons = el('div', undefined, 'help-actions');
        if (grant) buttons.append(decision(item));
        else if (label(states, state) && !elapsed(item) && Array.isArray(item.actions)) {
            for (const action of item.actions) {
                if (!choices.has(action?.choice) || !text(action.label) || typeof action.confirm !== 'boolean') continue;
                if (action.choice !== 'select') {
                    const control = decision(item, action);
                    control.setAttribute('data-choice', action.choice);
                    if (['allow_once','check'].includes(action.choice)) mark(control, 'check');
                    buttons.append(control);
                } else if (Array.isArray(item.options)) {
                    const options = el('div', undefined, 'help-actions help-options');
                    options.setAttribute('role', 'group');
                    options.setAttribute('aria-label', action.label);
                    for (const option of item.options) {
                        if (text(option?.id) && text(option.label)) options.append(decision(item, action, option));
                    }
                    if (options.children.length) content.append(options);
                }
            }
        }
        if (buttons.children.length) row.append(buttons);
        return row;
    }
    return {read, refresh, card, get data() { return snapshot; }};
}

export async function requestPanel(ui) {
    const {el, button} = ui;
    const panel = ui.panel('求助与授权');
    panel.classList?.add('help-center');
    const hero = el('div', undefined, 'help-banner');
    const scene = el('div', undefined, 'help-scene');
    const copy = el('div', undefined, 'help-copy');
    const caption = panel.querySelector?.('h2') || el('h2', '求助与授权');
    mark(caption, 'stars');
    const heading = el('strong');
    const hint = el('span', undefined, 'help-hint');
    const count = el('span', undefined, 'visually-hidden');
    count.setAttribute('role', 'status');
    copy.append(caption, heading, hint, count);
    hero.append(scene, copy);
    const toolbar = el('div', undefined, 'help-toolbar');
    const filters = el('div', undefined, 'help-filters');
    filters.setAttribute('role', 'group');
    filters.setAttribute('aria-label', '按求助状态筛选');
    const list = el('div', undefined, 'help-list');
    const grants = el('section', undefined, 'help-grants');
    const inbox = requestInbox(ui, draw);
    const badge = el('span', '', 'section-count');
    const summary = el('span');
    let filter = 'pending', legacy = [], target, trigger, mood, earliest = true;
    const filterButtons = [];
    const sort = button('到期优先', () => {
        earliest = !earliest;
        sort.textContent = earliest ? '到期优先' : '最新优先';
        mark(sort,'sort');
        draw();
        return false;
    }, 'secondary');
    mark(sort, 'sort');
    const reload = button('刷新求助', inbox.refresh, 'secondary');
    mark(reload, 'refresh');
    reload.setAttribute('aria-label','刷新求助');
    toolbar.append(filters, sort, reload);
    panel.append(hero, toolbar, list, grants);
    // Update the countdown in place. Keep keyboard focus and leave reads to the inbox timer.
    const win = ui.view?.ownerDocument?.defaultView;
    let clock;
    ui.viewSignal?.addEventListener('abort', () => win?.clearTimeout(clock), {once:true});
    function tick(info, now) {
        win?.clearTimeout(clock);
        if (!win || !ui.viewSignal || ui.viewSignal.aborted || !Number.isFinite(info.next)) return;
        const remaining = info.next - now;
        const delay = remaining > 3600000 ? remaining - 3600000 : (remaining - 1) % 60000 + 1;
        clock = win.setTimeout(() => {
            const current = Date.now();
            if (current >= info.next) return draw();
            const latest = requestSummary(inbox.data.items, current);
            hint.textContent = latest.hint;
            for (const date of list.querySelectorAll?.('[data-deadline]') || []) {
                if (Number(date.dataset.deadline) - current <= 3600000) date.setAttribute('data-urgent','');
            }
            tick(latest, current);
        }, Math.min(delay + 50, 2147483647));
    }
    function draw() {
        const {items, grants:active, legacy:old} = inbox.data;
        const now = Date.now();
        const info = requestSummary(items, now);
        tick(info, now);
        const pending = info.pending;
        const message = items ? '待处理 ' + pending + ' 项' : old ? '旧版求助记录' : info.title;
        if (mood !== info.mood) {
            mood = info.mood;
            scene.replaceChildren();
            renderTodoSky(ui, scene, mood, 'banner');
        }
        heading.textContent = old ? '旧版求助记录' : info.title;
        hint.textContent = old ? '请更新后端后再处理。' : info.hint;
        badge.hidden = !pending;
        badge.textContent = String(pending);
        if (count.textContent !== message) count.textContent = message;
        summary.textContent = items ? (pending ? pending + ' 件事需要你帮忙' : '没有待处理的求助') : message;
        filters.hidden = !items;
        sort.hidden = !items;
        if (!items) filters.replaceChildren();
        else if (!filters.children.length) filters.append(...filterButtons);
        grants.hidden = !active?.length;
        list.replaceChildren();
        grants.replaceChildren();
        if (!items) {
            if (old) for (const item of legacy) list.append(el('p', item.message));
            return;
        }
        const selected = target && items.find(item => item.id === target);
        if (selected) filter = stateOf(selected, now);
        target = null;
        const totals = new Map();
        for (const item of items) {
            const state = stateOf(item, now);
            totals.set(state, (totals.get(state) || 0) + 1);
        }
        for (const entry of filters.children) {
            const n = entry.value ? totals.get(entry.value) || 0 : items.length;
            entry.hidden = !n && !['pending', '', filter].includes(entry.value);
            entry.setAttribute('aria-pressed', String(entry.value === filter));
            entry.setAttribute('data-total', String(n));
        }
        const visible = items.filter(item => !filter || stateOf(item, now) === filter);
        const byTime = filter === 'pending' || filter === 'snoozed';
        sort.hidden = !byTime || visible.length < 2;
        if (earliest && byTime) visible.sort((a,b) => deadline(a) - deadline(b));
        else visible.sort((a,b) => Date.parse(b.created_at) - Date.parse(a.created_at));
        for (const item of visible) {
            const row = inbox.card(item.id, false, false);
            list.append(row);
            if (item === selected) {
                row.tabIndex = -1;
                row.focus();
            }
        }
        if (!list.children.length && items.length) list.append(el('p', filter === 'pending' ?
            '没有待处理的求助。' : '暂无符合条件的求助。', 'help-empty'));
        if (active.length) {
            const rights = el('div', undefined, 'help-list');
            const title = el('h3', '长期授权', 'help-grants-title');
            title.append(el('span', String(active.length)));
            grants.append(title, rights);
            for (const item of active) rights.append(inbox.card(item.id, true, false));
        }
    }
    for (const [key, title] of Object.entries({...states, '':'全部'})) {
        const entry = button(title, () => {
            filter = key;
            draw();
            return false;
        }, 'secondary');
        entry.value = key;
        entry.setAttribute('aria-label', title);
        filterButtons.push(entry);
    }
    await inbox.read();
    if (inbox.data?.legacy) {
        try { legacy = (await ui.api('home/status')).help || []; } catch { /* Legacy help is read-only. */ }
    }
    if (inbox.data) draw();
    return {
        panel, summary,
        attach(control) {
            trigger = control;
            trigger.append(badge);
            trigger.addEventListener('click', inbox.refresh);
        },
        open(id) {
            target = id;
            trigger?.click();
            return false;
        },
        async forTask(taskId) {
            await inbox.refresh();
            if (inbox.data?.legacy) return null;
            if (!inbox.data?.items) throw Error('request_list_unavailable');
            return inbox.data.items.find(item => item.task_id === taskId && item.status !== 'resolved');
        }
    };
}
