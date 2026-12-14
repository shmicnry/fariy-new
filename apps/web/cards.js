import {linkMindRecord, linkSection} from './workspace.js';
import {cardGraphic} from './card-art.js';
import {todoItems, todoGroup, renderTodoGroup} from './todo-group.js';

export const cardTypes = {note: '便笺', todo: '待办', reminder: '提醒', anniversary: '纪念日', approval: '事项确认'};

export function scheduledAt(card) {
    if (card.status !== 'active' || !Number.isFinite(Date.parse(card.remind_at))) return null;
    if (card.reminded_at) {
        // The server computes the next occurrence, including leap days and DST.
        return card.subtype === 'anniversary' && card.repeat_yearly
            && Date.parse(card.next_remind_at) > Date.parse(card.remind_at) ? card.next_remind_at : null;
    }
    return ['reminder','anniversary'].includes(card.subtype)
        || (card.subtype === 'todo' && card.todo_reminder === true) ? card.remind_at : null;
}
export const isScheduledCard = card => scheduledAt(card) !== null;

export function approvalState(card, now = Date.now()) {
    if (card.decision === 'allow_once') return 'approved';
    if (card.decision === 'reject') return 'rejected';
    return !card.decision && card.status === 'active' && Date.parse(card.expires_at) > now ? 'pending' : 'expired';
}

export function scheduleApprovalExpiry(cards, redraw) {
    const now = Date.now();
    let next = Infinity;
    for (const card of cards) {
        if (card.subtype === 'approval' && approvalState(card, now) === 'pending') {
            next = Math.min(next, Date.parse(card.expires_at));
        }
    }
    if (Number.isFinite(next)) return setTimeout(redraw, Math.min(2147483647, next - now));
}

function taskState(card, now) {
    if (card.subtype === 'approval') return approvalState(card, now);
    if (card.status !== 'active') return card.status;
    if (card.subtype === 'note') return 'saved';
    if (card.reminded_at) return 'due';
    if (!isScheduledCard(card)) return 'open';
    if (Date.parse(card.remind_at) > now) return 'scheduled';
    // Anniversary receipts are bound to the occurrence released by the worker.
    return card.subtype === 'anniversary' ? 'arriving' : 'due';
}

function stateLabel(card, state) {
    return {
        saved:'已保存', scheduled:'已定时', arriving:'已到时', due:'待确认', open:'待完成',
        pending:'待确认', expired:'已过期', approved:'已批准', rejected:'已拒绝', cancelled:'已取消',
        completed:card.subtype === 'note' ? '已归档' : card.subtype === 'anniversary' ? '已知晓' : '已完成',
    }[state] ?? '暂不可用';
}

export function cardSummary(card, now = Date.now()) {
    return (cardTypes[card.subtype] || '卡片') + ' · ' + stateLabel(card, taskState(card, now));
}

export function isReminderDelivery(turn) {
    return turn.model_route?.provider === 'reminder_due' || turn.reminder_state === 'due' || turn.reminder?.state === 'due';
}

// Approval links only need a preview. The decision endpoint must use a fresh digest in the review page.
export function approvalCard({id, title, text, revision, decision, expires_at, created_at, status, template}) {
    return {id, title, text, revision, decision, expires_at, created_at, status, template, subtype:'approval'};
}

function immediateReceipt(receipt) {
    return receipt?.state === 'created' && !receipt.remind_at && ['todo','note'].includes(receipt.subtype);
}

export async function readChatCards(ui, turns) {
    const cardIDs = new Set(), approvalIDs = new Set();
    for (const turn of turns) {
        if (turn.role === 'user' || turn.hidden_roles?.includes('assistant')) continue;
        const receipt = turn.card_reminder ?? turn.reminder;
        for (const item of todoItems(receipt)) cardIDs.add(item.card_id);
        if (turn.card_response?.card_id) cardIDs.add(turn.card_response.card_id);
        if (receipt?.approval_id && receipt.state === 'proposed') approvalIDs.add(receipt.approval_id);
        if (receipt?.card_id && (isReminderDelivery(turn) || immediateReceipt(receipt))) cardIDs.add(receipt.card_id);
    }
    const [cards, approvals] = await Promise.all([
        cardIDs.size ? ui.api('cards').catch(() => []) : [],
        approvalIDs.size ? ui.api('approvals').catch(() => []) : [],
    ]);
    return [...cards.filter(c => cardIDs.has(c.id)), ...approvals.filter(a => approvalIDs.has(a.id)).map(approvalCard)];
}

// Timed creation and edit receipts stay plain text. Only a delivery can offer their actions.
export function conversationCards(turns, cards) {
    const byId = new Map(cards.map(card => [card.id, card]));
    const owners = new Map(), presented = new Map();
    for (const turn of turns) {
        if (turn.role === 'user' || turn.hidden_roles?.includes('assistant')) continue;
        const receipt = turn.card_reminder ?? turn.reminder;
        if (!receipt) continue;
        if (receipt.items) {
            const group = todoGroup(turn, receipt, byId);
            if (group) presented.set(turn.id, group);
            continue;
        }
        const card = byId.get(receipt.card_id ?? receipt.approval_id);
        if (!card) continue;
        if (card.subtype === 'approval') {
            if (receipt.state !== 'proposed' || receipt.approval_id !== card.id) continue;
        } else if (!isReminderDelivery(turn)) {
            if (!immediateReceipt(receipt) || card.subtype !== receipt.subtype || card.due_turn_id || card.snoozed_turn_id ||
                (receipt.card_revision ?? 1) !== (card.chat_revision ?? card.revision)) continue;
        } else if (card.due_turn_id) {
            if (turn.id !== card.due_turn_id) continue;
        } else if (card.subtype === 'anniversary') {
            if (turn.id !== card.acknowledged_turn_id) continue;
        } else {
            // Legacy snoozes lack the delivery ID. Only accept the immediately preceding revision there.
            if (card.status !== 'active' || !card.remind_at) continue;
            if (card.snoozed_turn_id ? turn.id !== card.snoozed_turn_id : receipt.card_revision + 1 !== card.revision) continue;
        }
        owners.set(card.id, turn.id);
    }
    for (const [id, turn] of owners) presented.set(turn, byId.get(id));
    return presented;
}

export function renderCardActions(ui, card, preview, onUpdate, now = Date.now()) {
    if (card.status !== 'active' || !['note','todo','reminder','anniversary'].includes(card.subtype)) return;
    const state = taskState(card, now);
    const actions = ui.el('div', undefined, 'action-strip task-actions');
    const respond = async fields => {
        if (actions.inert || ui.viewSignal?.aborted) return false;
        actions.inert = true;
        try {
            const updated = await ui.api('cards/' + encodeURIComponent(card.id) + '/respond', 'POST',
                {revision: card.revision, ...fields});
            if (ui.viewSignal?.aborted) return false;
            if (updated.id !== card.id || !(updated.revision > card.revision)) throw Error('revision_conflict');
            onUpdate(updated);
            if (fields.action === 'cancel') ui.closeDialog?.();
            return false;
        } catch (error) {
            if (!ui.viewSignal?.aborted && error.message.includes('revision_conflict')) {
                const latest = await ui.api('cards').catch(() => null);
                const current = latest?.find(item => item.id === card.id);
                if (current && !ui.viewSignal?.aborted) onUpdate(current);
            }
            throw error;
        } finally {
            actions.inert = false;
        }
    };
    if (card.subtype === 'note' || (card.subtype === 'anniversary' && state === 'due')) {
        actions.append(ui.button(card.subtype === 'note' ? '归档' : '知道了', () => respond({action:'acknowledge'}), 'primary'));
    } else if (state === 'due' || (state === 'open' && card.subtype === 'todo')) {
        actions.append(
            ui.button(card.wake_up ? '我起了' : '完成', () => respond({action: 'complete'}), 'primary'),
            ui.button(state === 'due' ? '10 分钟后' : '10 分钟后提醒', () => respond({action: 'snooze', minutes: 10}), 'secondary'),
        );
    }
    if (card.subtype !== 'note' && (state !== 'due' || card.subtype === 'anniversary') && ui.confirmButton) {
        const cancel = card.subtype === 'todo' ? '取消待办' : '取消提醒';
        actions.append(ui.confirmButton(cancel, cancel, '确定取消「' + card.title + '」吗？',
            () => respond({action: 'cancel'}), 'secondary'));
    }
    if (actions.children.length) preview.append(actions);
}

export function renderTaskCard(ui, card, target, onUpdate, {inChat = false, expandedGroups} = {}) {
    if (inChat && card.rows) return renderTodoGroup(ui, card, target, onUpdate, displayDate, expandedGroups);
    const now = Date.now();
    const state = taskState(card, now);
    const type = card.wake_up ? '叫醒' : card.repeat_yearly ? '纪念日 · 每年' : cardTypes[card.subtype];
    const when = card.subtype === 'approval' ? card.expires_at : card.remind_at;
    const date = new Date(when);
    const time = when && Number.isFinite(date.getTime()) ? displayDate(date, card.timezone) : '';
    const ack = card.subtype === 'anniversary' && card.acknowledged_at;
    const changed = card.chat_revision != null && card.chat_revision < card.revision;
    const status = {
        pending:'待确认 · ' + time + ' 截止',
        scheduled: (ack ? '已知晓 · 下次 ' : changed ? '已改至 ' : '') + time,
        due: time || '时间到了', arriving: time, open: '未定时',
    }[state] ?? stateLabel(card, state);
    target.className = 'task-card task-' + state;
    target.setAttribute('aria-label', type);
    const meta = ui.el('span', type + ' · ' + status, 'task-time');
    const body = card.text?.trim();
    const single = body?.startsWith(card.title);
    target.replaceChildren(meta, ui.el('strong', single ? body : card.title));
    if (target.ownerDocument) target.append(cardGraphic(target.ownerDocument, card, state, now));
    if (body && !single) target.append(ui.el('p', body));
    if (card.subtype === 'approval') {
        const link = ui.el('a', state === 'pending' ? '查看请求' : '查看记录', 'approval-link');
        linkMindRecord(link, 'approvals', state === 'pending' ? 0 : 1, card.id);
        target.append(link);
        return;
    }
    if (!inChat || (card.due_turn_id && state === 'due') || state === 'saved' || state === 'open') {
        renderCardActions(ui, card, target, onUpdate, now);
    }
}

function displayDate(date, zone) {
    const local = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const options = {year: date.getFullYear() !== new Date().getFullYear() ? 'numeric' : undefined,
        month:'long', day:'numeric', hour:'2-digit', minute:'2-digit', hour12:false};
    if (zone && zone !== local) {
        try { return date.toLocaleString('zh-CN', {...options, timeZone:zone, timeZoneName:'short'}); }
        catch { /* Legacy cards may contain an unavailable time zone. */ }
    }
    return date.toLocaleString('zh-CN', options);
}

export function renderCardPreview(ui, card, target, bodyText) {
    const {el} = ui;
    const badge = el('span', cardTypes[card.subtype] || '卡片', 'workspace-badge');
    const title = el('strong', card.title || '未命名卡片');
    target.replaceChildren(badge, title);
    if (target.ownerDocument) target.append(cardGraphic(target.ownerDocument, {...card, text:bodyText}, 'preview'));
    if (card.remind_at) target.append(el('small', (card.repeat_yearly ? '每年 · ' : '') +
        displayDate(new Date(card.remind_at), card.timezone), 'task-time'));
    if (bodyText !== undefined && !card.field_labels?.length) target.append(el('p', bodyText, 'record-text'));
    if (card.field_labels?.length) {
        const fields = el('dl', undefined, 'card-preview-fields');
        for (const label of card.field_labels) {
            fields.append(el('dt', label), el('dd', label === card.field_labels[0] && bodyText ? bodyText : '示例内容'));
        }
        target.append(fields);
    }
    if (card.subtype === 'approval') {
        const buttons = el('div', undefined, 'approval-preview');
        buttons.setAttribute('aria-label', '事项确认卡按钮示例');
        buttons.append(el('span', '批准一次'), el('span', '拒绝请求'));
        target.append(buttons);
    }
}

export async function createCard(ui, draft, template) {
    const {title, text, subtype, remind_at, repeat_yearly, timezone} = draft;
    const body = {title:title.trim(), text};
    if (template) {
        body.template_id = template.id;
        body.template_revision = template.revision;
    }
    if (subtype === 'approval') return ui.api('approvals', 'POST', body);
    body.subtype = subtype;
    if (subtype !== 'note' && (subtype !== 'todo' || remind_at)) {
        if (!(Date.parse(remind_at) > Date.now())) throw Error('请选择未来的提醒时间。');
        body.remind_at = new Date(remind_at).toISOString();
        body.timezone = timezone || Intl.DateTimeFormat().resolvedOptions().timeZone;
        if (subtype === 'anniversary') body.repeat_yearly = Boolean(repeat_yearly);
    }
    return ui.api('cards', 'POST', body);
}

// Both creation surfaces submit the same unambiguous instant and local calendar zone.
export function cardSchedule(ui, parent, type, redraw) {
    const date = ui.el('input');
    date.type = 'datetime-local';
    ui.controlLabel('提醒时间', date, parent);
    const field = date.closest('.field');
    const label = ui.el('label', undefined, 'check');
    const annual = ui.el('input');
    annual.type = 'checkbox';
    label.append(annual, ui.el('span', '每年提醒'));
    const hint = ui.el('small', '', 'muted card-schedule-hint');
    parent.append(label, hint);
    function update() {
        const subtype = type();
        date.disabled = field.hidden = !['reminder','todo','anniversary'].includes(subtype);
        date.required = subtype === 'reminder' || subtype === 'anniversary';
        annual.disabled = label.hidden = subtype !== 'anniversary';
        hint.textContent = {
            note:'便笺只保存在卡片中。', todo:'时间可不填，随时可以标记完成。',
            approval:'提交后需确认，批准一次只会保存这条站内笔记。',
            reminder:'请按本机时间选择提醒时间。', anniversary:'首次提醒按本机时间设置，闰日只在闰年提醒。',
        }[subtype];
    }
    function value() {
        const instant = !date.disabled && date.value ? new Date(date.value) : null;
        return {
            remind_at: instant && Number.isFinite(instant.getTime()) ? instant.toISOString() : null,
            repeat_yearly: !annual.disabled && annual.checked, timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,
        };
    }
    update();
    date.addEventListener('input', redraw);
    annual.addEventListener('change', redraw);
    const reset = () => { date.value = ''; annual.checked = false; };
    return {update, value, date, reset};
}

export async function renderCardTemplates(ui) {
    const {el, api, panel, button, controlLabel, validateFields, confirmButton} = ui;
    const p = panel('卡片模板编辑器');
    const templates = await api('card-templates');
    const grid = el('div', undefined, 'template-studio');
    const list = el('nav', undefined, 'template-list');
    list.setAttribute('aria-label', '已保存的卡片模板');
    const edit = el('div', undefined, 'template-editor');
    const preview = el('article', undefined, 'card-preview template-preview');
    preview.setAttribute('aria-label', '卡片实时预览');
    grid.append(list, edit, preview);
    p.append(grid);
    let selected;
    const drafts = new Map();
    const passive = (text, listener) => {
        const b = el('button', text, 'flow-choice');
        b.type = 'button';
        b.addEventListener('click', listener);
        return b;
    };
    function draw(t) {
        selected = t;
        const key = t?.id ?? null;
        const remembered = drafts.get(key);
        list.replaceChildren(passive('新建卡片模板', () => draw(null)));
        if (!templates.length) list.append(el('p', '暂无已保存模板。', 'workspace-empty'));
        for (const template of templates) {
            const row = passive(template.title, () => draw(template));
            row.setAttribute('aria-pressed', String(selected?.id === template.id));
            row.append(el('small', cardTypes[template.subtype] + ' · ' + (template.enabled ? '已启用' : '已停用') + ' · v' + template.revision, 'muted'));
            list.append(row);
        }

        edit.replaceChildren(el('h3', t ? '编辑卡片模板' : '新建卡片模板'));
        const title = controlLabel('模板名称', el('input'), edit, {required: true, maxChars: 160});
        title.value = remembered?.title ?? t?.title ?? '';
        title.dispatchEvent(new Event('input'));
        const type = el('select');
        type.append(...Object.entries(cardTypes).map(([id,name]) => new Option(name, id)));
        type.value = remembered?.subtype ?? t?.subtype ?? 'note';
        controlLabel('模板类别', type, edit);
        const fields = el('textarea');
        fields.value = remembered?.fields ?? (t?.field_labels || ['内容']).join('\n');
        controlLabel('展示字段', fields, edit, {required: true, rows: 3, help: '每行一个字段，最多 6 个，每项最多 60 字。'});
        const enabled = el('input');
        enabled.type = 'checkbox';
        enabled.checked = remembered?.enabled ?? t?.enabled ?? true;
        const availability = el('label', undefined, 'check');
        availability.append(enabled, el('span', '可在对话中调用'));
        edit.append(availability);
        const draft = () => ({title: title.value.trim(), subtype: type.value,
            field_labels: fields.value.split('\n').map(text => text.trim()).filter(Boolean), enabled: enabled.checked});
        const drawPreview = () => renderCardPreview(ui, draft(), preview);
        for (const control of [title, type, fields, enabled]) control.addEventListener('input', () => {
            drafts.set(key, {title: title.value, subtype: type.value, fields: fields.value, enabled: enabled.checked});
            drawPreview();
        });
        drawPreview();

        const actions = el('div', undefined, 'action-strip');
        edit.append(actions);
        actions.append(button('保存模板', async () => {
            if (!validateFields(title, fields)) return false;
            const data = draft();
            if (data.field_labels.length > 6 || new Set(data.field_labels).size !== data.field_labels.length
                || data.field_labels.some(label => Array.from(label).length > 60)) {
                fields.setCustomValidity('请填写最多 6 个互不重复的展示字段，每项最多 60 字。');
                validateFields(fields);
                fields.setCustomValidity('');
                return false;
            }
            let saved;
            grid.inert = true;
            try {
                saved = t ? await api('card-templates/' + encodeURIComponent(t.id), 'PUT', {...data, revision:t.revision})
                    : await api('card-templates', 'POST', data);
            } finally {
                grid.inert = false;
            }
            drafts.delete(key);
            const index = templates.findIndex(item => item.id === saved.id);
            if (index < 0) templates.push(saved);
            else templates[index] = saved;
            draw(saved);
        }));
        if (t) actions.append(confirmButton('删除模板', '删除卡片模板', '此模板将从对话选择器移除，已创建的卡片保留。', async () => {
            await api('card-templates/' + encodeURIComponent(t.id) + '?revision=' + t.revision, 'DELETE');
            templates.splice(templates.findIndex(item => item.id === t.id), 1);
            drafts.delete(key);
            draw(templates[0]);
        }));
    }
    draw(templates[0]);
    return p;
}

export async function mountCardComposer(ui, parent, text, progress) {
    const {el, api, button, controlLabel, validateFields} = ui;
    const all = await api('card-templates').catch(() => []);
    const templates = all.filter(template => template.enabled);
    const box = el('details', undefined, 'record-disclosure chat-card-picker');
    box.append(el('summary', '用模板创建卡片'));
    parent.append(box);
    if (!templates.length) {
        const link = el('a', '在卡片管理启用模板');
        linkSection(link, 'cards', 0);
        box.append(link);
        return;
    }
    const select = el('select');
    select.append(...templates.map(item => new Option(item.title, item.id)));
    controlLabel('卡片模板', select, box);
    const preview = el('article', undefined, 'card-preview');
    const status = el('p', '', 'muted');
    status.setAttribute('role', 'status');
    const template = () => templates.find(item => item.id === select.value);
    const draw = () => {
        schedule.update();
        renderCardPreview(ui, {...template(), ...schedule.value()}, preview, text.value || '卡片正文预览');
    };
    const schedule = cardSchedule(ui, box, () => template().subtype, draw);
    select.addEventListener('change', draw);
    text.addEventListener('input', () => { if (box.open) draw(); });
    box.addEventListener('toggle', () => { if (box.open) draw(); });
    const review = el('span');
    box.append(preview, button('创建卡片', async () => {
        if (text.disabled || !validateFields(text, schedule.date)) return false;
        const current = template();
        const content = text.value;
        text.disabled = true;
        box.inert = true;
        try {
            const result = await createCard(ui, {title: current.title, text:content, subtype:current.subtype, ...schedule.value()}, current);
            if (ui.viewSignal?.aborted) return false;
            const approval = current.subtype === 'approval';
            const link = el('a', approval ? '查看请求' : '查看卡片');
            linkMindRecord(link, approval ? 'approvals' : 'cards', approval ? 0 : 1, result.id);
            review.replaceChildren(link);
            status.textContent = approval ? '已提交确认请求。' : '已保存到卡片管理。';
            progress.textContent = status.textContent;
            schedule.reset();
            text.value = '';
            text.dispatchEvent(new Event('input'));
            return false;
        } finally {
            box.inert = false;
            text.disabled = false;
        }
    }), status, review);
}
