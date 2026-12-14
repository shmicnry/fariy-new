import {renderTodoSky} from './todo-sky.js';

// A receipt fixes row order for spoken references. Only the live cards can authorize edits.
const originalTime = item => Object.hasOwn(item, 'original_remind_at') ? item.original_remind_at : item.remind_at;

export function todoItems(receipt) {
    if (receipt?.subtype !== 'todo' || !['created','due','list','updated'].includes(receipt.state)
        || !Array.isArray(receipt.items) || !receipt.items.length) return [];
    const ids = new Set();
    for (const item of receipt.items) {
        if (!item?.card_id || ids.has(item.card_id) || item.subtype !== 'todo'
            || typeof item.title !== 'string' || !item.title.trim()
            || !Number.isSafeInteger(item.card_revision) || item.card_revision < 1
            || (receipt.state === 'created' && originalTime(item))) return [];
        ids.add(item.card_id);
    }
    return receipt.items;
}

export function todoGroup(turn, receipt, byId) {
    if (receipt.state === 'updated') return null;
    const rows = [];
    for (const item of todoItems(receipt)) {
        const card = byId.get(item.card_id);
        // Never renumber a partial list or combine it with another kind of card.
        if (card?.subtype !== 'todo' || card.title !== item.title || !Number.isSafeInteger(card.revision)
            || card.revision < item.card_revision || !['active','completed','cancelled'].includes(card.status)) return null;
        const sameDelivery = receipt.state !== 'due' ||
            (card.due_turn_id === (turn.turn_id || turn.id) && Boolean(card.reminded_at));
        const originalRevision = item.original_revision ?? item.card_revision;
        const previous = Date.parse(originalTime(item)), current = Date.parse(card.remind_at);
        const moved = Number.isFinite(previous) && Number.isFinite(current) && previous !== current;
        const interactive = card.status === 'active' && card.revision === originalRevision && sameDelivery && !moved;
        rows.push({card, interactive, moved, canDelay:interactive && (!card.remind_at || Boolean(card.reminded_at))});
    }
    if (!rows.length) return null;
    return {id:turn.id, state:receipt.state, rows, subtype:'todo', dueAt:originalTime(receipt.items[0]),
        note:turn.model_route?.provider === 'initiative' && turn.reply === receipt.text ? null : receipt.text};
}

async function updateTodos(ui, target, cards, action, onUpdate) {
    if (target.inert || ui.viewSignal?.aborted) return false;
    target.inert = true;
    const bulk = cards.length > 1;
    const items = cards.map(({id, revision}) => ({id, revision}));
    try {
        const result = bulk
            ? await ui.api('cards/todos/snooze', 'POST', {items, minutes:10})
            : [await ui.api('cards/' + encodeURIComponent(cards[0].id) + '/respond', 'POST',
                {revision:cards[0].revision, action, ...(action === 'snooze' && {minutes:10})})];
        if (ui.viewSignal?.aborted) return false;
        if (!Array.isArray(result) || result.length !== items.length || !items.every(({id, revision}) =>
            result.some(card => card.id === id && card.subtype === 'todo' && card.revision > revision))) {
            throw Error('revision_conflict');
        }
        onUpdate(bulk ? result : result[0]);
        if (bulk) ui.closeDialog?.();
        return false;
    } catch (error) {
        if (!ui.viewSignal?.aborted && error.message.includes('revision_conflict')) {
            const latest = await ui.api('cards').catch(() => null);
            if (latest && !ui.viewSignal?.aborted) {
                const fresh = latest.filter(card => items.some(item => item.id === card.id));
                if (fresh.length) onUpdate(fresh);
            }
        }
        throw error;
    } finally {
        target.inert = false;
    }
}

// Keep the short heading and the list on the same calendar day when travelling.
function shortTime(value, now, timeZone) {
    const options = {year:'numeric', month:'long', day:'numeric', hour:'2-digit', minute:'2-digit', hourCycle:'h23'};
    let formatter;
    try { formatter = new Intl.DateTimeFormat('zh-CN', {...options, timeZone:timeZone || undefined}); }
    catch { formatter = new Intl.DateTimeFormat('zh-CN', options); }
    const parts = date => Object.fromEntries(formatter.formatToParts(date).map(p => [p.type,p.value]));
    const day = parts(value), today = parts(now);
    const time = day.hour + ':' + day.minute;
    const calendarDay = p => Date.UTC(p.year, p.month - 1, p.day);
    const days = (calendarDay(day) - calendarDay(today)) / 86400000;
    if (days === 0) return time;
    if (days === 1) return '明天 ' + time;
    return (day.year === today.year ? '' : day.year + '年') + day.month + '月' + day.day + '日 ' + time;
}

// Same cues as todo_planning.py. Only rank a copy, never sort the numbered receipt.
function todoHint(rows, done, now) {
    if (done === rows.length) return {title:'都完成啦', reason:'辛苦了，歇一会儿吧', mood:'done'};
    const active = rows.flatMap(({card,interactive}, index) => {
        if (!interactive) return [];
        const time = Date.parse(card.remind_at);
        const mark = card.title.match(/^(?:【(?:紧急|重要|优先)】|紧急|重要|优先|务必|必须|一定要)|截止|最后期限/)?.[0];
        return [{index, card, time, minute:Math.floor(time / 60000), mark}];
    });
    if (!active.length) {
        const cancelled = rows.filter(({card}) => card.status === 'cancelled').length;
        const moved = rows.filter(({card,moved}) => card.status === 'active' && moved).length;
        const changed = rows.length - done - moved - cancelled;
        const reason = [moved && moved + ' 件改期', changed && changed + ' 件已调整',
            cancelled && cancelled + ' 件已取消'].filter(Boolean).join('，');
        return {title:'这组已处理', reason, mood:'rest'};
    }
    const timed = active.filter(item => Number.isFinite(item.time));
    const due = timed.filter(item => item.card.reminded_at || item.time <= now).sort((a,b) =>
        Boolean(b.mark) - Boolean(a.mark) || a.minute - b.minute);
    if (due.length) {
        const {index,mark,minute} = due[0];
        const last = active.length === 1 && done > 0;
        const title = rows.length === 1 ? '这件办好了吗？'
            : last ? '只剩第 ' + (index+1) + ' 件了' : '先做第 ' + (index+1) + ' 件吧';
        let reason;
        if (mark) reason = '这件标了「' + mark.replace(/[【】]/g,'') + '」';
        else if (active.length === 1) reason = last && done === rows.length - 1 ? '做完就可以歇一歇了' : '做完了就勾一下吧';
        else if (due.length === 1) reason = '这件已经到点了';
        else reason = due[1].minute === minute ? '同时到点，按清单顺序来' : '这件最早到点';
        return {title, reason, focus:index, mood:'focus'};
    }
    const next = timed.sort((a,b) => a.time - b.time)[0];
    if (next) return {title:'下一件在 ' + shortTime(next.time, now, next.card.timezone),
        reason:'第 ' + (next.index+1) + ' 件 · ' + next.card.title, focus:next.index, mood:'rest'};
    return {title:'想先做哪件？', reason:'还有 ' + active.length + ' 件没定时间', mood:'rest'};
}

function addGlyph(node, kind, fraction = 0) {
    const doc = node.ownerDocument;
    if (!doc?.createElementNS) return;
    const shape = (tag, attrs) => {
        const item = doc.createElementNS('http://www.w3.org/2000/svg', tag);
        for (const [key,value] of Object.entries(attrs)) item.setAttribute(key, value);
        return item;
    };
    const svg = shape('svg', {viewBox:'0 0 24 24', 'aria-hidden':'true', focusable:'false', fill:'none',
        stroke:'currentColor', 'stroke-width':1.8, 'stroke-linecap':'round', 'stroke-linejoin':'round'});
    if (kind === 'ring') {
        const circle = {cx:12,cy:12,r:9,'stroke-width':3};
        svg.append(shape('circle', {...circle,opacity:0.2}));
        if (fraction) svg.append(shape('circle', {...circle,transform:'rotate(-90 12 12)',pathLength:100,
            'stroke-dasharray':(fraction * 100) + ' 100'}));
    } else if (kind === 'spark') {
        svg.append(shape('path', {fill:'currentColor',d:'M10 4Q11.5 12 19 13Q11.5 14 10 22Q8.5 14 1 13Q8.5 12 10 4Z M19 1V7M16 4H22'}));
    } else {
        svg.append(shape('circle', {cx:12,cy:12,r:9}),shape('path', {d:'M12 6.7V12L15.5 14.3'}));
    }
    node.append(svg);
}

export function renderTodoGroup(ui, group, target, onUpdate, displayDate, expandedGroups = new Set()) {
    const {rows} = group;
    const done = rows.filter(({card}) => card.status === 'completed').length;
    const name = '待办清单';
    target.className = 'task-card todo-group';
    target.setAttribute('aria-label', name);
    const header = ui.el('div', undefined, 'todo-heading');
    const now = Date.now(), hint = todoHint(rows, done, now);
    const sharedTime = group.state === 'due' && Number.isFinite(Date.parse(group.dueAt));
    const caption = sharedTime ? shortTime(Date.parse(group.dueAt),now,rows[0].card.timezone) + ' · 待办' : name;
    const copy = ui.el('div', undefined, 'todo-copy');
    const kicker = ui.el('span', caption, 'todo-caption');
    addGlyph(kicker, 'spark');
    copy.append(kicker, ui.el('strong', hint.title), ui.el('small', hint.reason));
    header.append(copy);
    renderTodoSky(ui, header, hint.mood);
    const footer = ui.el('div', undefined, 'todo-footer');
    const count = ui.el('span', '已完成 ' + done + '/' + rows.length, 'todo-count');
    addGlyph(count, 'ring', done / rows.length);
    count.setAttribute('aria-hidden', 'true');
    const meter = ui.el('progress');
    meter.max = rows.length;
    meter.value = done;
    meter.setAttribute('aria-label', '待办完成进度');
    meter.setAttribute('aria-valuetext', '已完成 ' + done + ' 件，共 ' + rows.length + ' 件');
    footer.append(meter, count);
    const list = ui.el('ol');
    target.replaceChildren(header);
    if (group.note) target.append(ui.el('small', group.note));
    target.append(list);
    const later = [];
    for (const [index, {card, interactive, canDelay}] of rows.entries()) {
        const row = ui.el('li', undefined, 'todo-' + card.status + (index === hint.focus ? ' todo-focus' : ''));
        const label = interactive
            ? ui.button('', () => updateTodos(ui, target, [card], 'complete', onUpdate), 'secondary')
            : ui.el('div');
        label.className = 'todo-label';
        if (interactive) {
            label.setAttribute('aria-label', '完成第 ' + (index + 1) + ' 项 ' + card.title);
            label.title = '标记为完成';
        }
        const text = ui.el('span', undefined, 'todo-name');
        text.append(ui.el(card.status === 'completed' ? 'del' : 'span', (index + 1) + '. ' + card.title));
        const closed = card.status === 'completed' ? '已完成' : card.status === 'cancelled' ? '已取消' : '';
        if (!closed && (!interactive || !sharedTime)) {
            const timestamp = Date.parse(card.remind_at);
            const time = Number.isFinite(timestamp) ? displayDate(new Date(timestamp), card.timezone) : '未定时';
            text.append(ui.el('small', interactive ? time : '已调整 · ' + time));
        }
        const check = ui.el('span', undefined, 'todo-check');
        check.setAttribute('aria-hidden', 'true');
        label.append(check, text);
        row.append(label);
        if (closed) row.append(ui.el('span', closed, 'todo-closed'));
        if (canDelay) {
            later.push(card);
            const delay = ui.button('', () => updateTodos(ui, target, [card], 'snooze', onUpdate), 'secondary');
            delay.className = 'todo-delay';
            delay.title = '延后 10 分钟';
            delay.setAttribute('aria-label', '10 分钟后提醒第 ' + (index + 1) + ' 项 ' + card.title);
            addGlyph(delay, 'clock');
            row.append(delay);
        }
        list.append(row);
    }
    let bulk;
    if (group.state === 'due' && ui.confirmButton && later.length > 1 && later.length <= 50) {
        const partial = later.length + done !== rows.length;
        const label = partial ? later.length + ' 项延后 10 分钟'
            : done ? '其余延后 10 分钟' : '全部延后 10 分钟';
        const description = '10 分钟后再提醒这 ' + later.length + ' 项待办吗？\n' + later.map(c => c.title).join('、');
        bulk = ui.confirmButton(label, '稍后提醒', description,
            () => updateTodos(ui, target, later, 'snooze', onUpdate), 'secondary');
        bulk.className = 'todo-bulk';
        addGlyph(bulk, 'clock');
        footer.append(bulk);
    }
    const limit = 4;
    if (rows.length > limit) {
        const fold = ui.button('', () => {
            if (expandedGroups.has(group.id)) expandedGroups.delete(group.id);
            else expandedGroups.add(group.id);
            syncFold();
            return false;
        }, 'secondary');
        fold.className = 'todo-fold';
        function syncFold() {
            const expanded = expandedGroups.has(group.id);
            for (const row of Array.from(list.children).slice(limit)) row.hidden = !expanded;
            if (bulk) bulk.hidden = !expanded;
            const rest = '剩余 ' + (rows.length - limit) + ' 项';
            const reveal = !expanded && hint.focus >= limit;
            fold.textContent = expanded ? '收起' : reveal ? '展开查看第 ' + (hint.focus + 1) + ' 件' : '展开' + rest;
            fold.setAttribute('aria-label', reveal ? fold.textContent + '，' + rest : fold.textContent);
            fold.setAttribute('aria-expanded', String(expanded));
        }
        target.append(fold);
        syncFold();
    }
    target.append(footer);
}
