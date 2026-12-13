import {linkSection} from './workspace.js';

export const cardTypes = {note: '便笺', todo: '待办', reminder: '提醒', anniversary: '纪念日', approval: '事项确认'};

export function isScheduledCard(card) {
    return card.status === 'active' && !card.reminded_at && Number.isFinite(Date.parse(card.remind_at))
        && (['reminder', 'anniversary'].includes(card.subtype)
            || (card.subtype === 'todo' && card.todo_reminder === true));
}

function taskState(card, now) {
    if (card.status !== 'active') return card.status;
    if (card.reminded_at) return 'due';
    if (!isScheduledCard(card)) return 'open';
    return Date.parse(card.remind_at) <= now ? 'due' : 'scheduled';
}

export function isReminderDelivery(turn) {
    return turn.model_route?.provider === 'reminder_due' || turn.reminder_state === 'due' || turn.reminder?.state === 'due';
}

// Creation and edit receipts stay plain text. Only a delivery can offer chat actions.
export function conversationCards(turns, cards) {
    const byId = new Map(cards.map(card => [card.id, card]));
    const owners = new Map();
    for (const turn of turns) {
        if (!isReminderDelivery(turn) || turn.hidden_roles?.includes('assistant')) continue;
        const receipt = turn.card_reminder ?? turn.reminder;
        const card = byId.get(receipt?.card_id);
        if (!card || !['todo', 'reminder'].includes(card.subtype)) continue;
        if (card.due_turn_id) {
            if (turn.id !== card.due_turn_id) continue;
        } else {
            // Snoozing clears due_turn_id. Leave a quiet result on the just-answered message.
            if (card.status !== 'active' || !card.remind_at || receipt.card_revision + 1 !== card.revision) continue;
        }
        owners.set(card.id, turn.id);
    }
    return new Map(Array.from(owners, ([id, turn]) => [turn, byId.get(id)]));
}

export function renderCardActions(ui, card, preview, onUpdate, now = Date.now()) {
    if (card.status !== 'active' || !['todo', 'reminder'].includes(card.subtype)) return;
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
    if (state === 'due' || (state === 'open' && card.subtype === 'todo')) {
        actions.append(
            ui.button(card.wake_up ? '我起了' : '完成', () => respond({action: 'complete'}), 'primary'),
            ui.button(state === 'due' ? '10 分钟后' : '10 分钟后提醒', () => respond({action: 'snooze', minutes: 10}), 'secondary'),
        );
    }
    if (state !== 'due' && ui.confirmButton) {
        const cancel = card.subtype === 'todo' ? '取消待办' : '取消提醒';
        actions.append(ui.confirmButton(cancel, cancel, '确定取消「' + card.title + '」吗？',
            () => respond({action: 'cancel'}), 'secondary'));
    }
    preview.append(actions);
}

export function renderTaskCard(ui, card, target, onUpdate, {inChat = false} = {}) {
    const now = Date.now();
    const state = taskState(card, now);
    const type = card.wake_up ? '叫醒' : cardTypes[card.subtype];
    const date = new Date(card.remind_at);
    const time = card.remind_at && Number.isFinite(date.getTime())
        ? date.toLocaleString('zh-CN', {
            year: date.getFullYear() !== new Date(now).getFullYear() ? 'numeric' : undefined,
            month:'long', day:'numeric', hour:'2-digit', minute:'2-digit', hour12:false,
        }) : '';
    const status = {
        scheduled: (card.chat_revision != null && card.chat_revision < card.revision ? '已改至 ' : '') + time,
        due: time || '时间到了', open: '未定时', cancelled: '已取消', completed: '已完成',
    }[state] ?? '暂不可用';
    target.className = 'task-card task-' + state;
    target.setAttribute('aria-label', type);
    const meta = ui.el('span', type + ' · ' + status, 'task-time');
    const body = card.text?.trim();
    const single = body?.startsWith(card.title);
    target.replaceChildren(meta, ui.el('strong', single ? body : card.title));
    if (body && !single) target.append(ui.el('p', body));
    if (!inChat || (card.due_turn_id && state === 'due')) renderCardActions(ui, card, target, onUpdate, now);
}

export function renderCardPreview(ui, card, target, bodyText) {
    const {el} = ui;
    const badge = el('span', cardTypes[card.subtype] || '卡片', 'workspace-badge');
    const title = el('strong', card.title || '未命名卡片');
    target.replaceChildren(badge, title);
    if (bodyText !== undefined) target.append(el('p', bodyText, 'record-text'));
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
    box.append(el('summary', '从模板发送卡片'));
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
    const draw = () => renderCardPreview(ui, template(), preview, text.value || '卡片正文预览');
    select.addEventListener('change', draw);
    text.addEventListener('input', () => { if (box.open) draw(); });
    box.addEventListener('toggle', () => { if (box.open) draw(); });
    const review = el('a', '查看处理结果');
    review.hidden = true;
    box.append(preview, button('发送卡片', async () => {
        if (text.disabled || !validateFields(text)) return false;
        const current = template();
        const content = text.value;
        text.disabled = true;
        try {
            if (current.subtype === 'approval') {
                await api('approvals', 'POST', {title: current.title, text: content,
                    template_id:current.id, template_revision:current.revision});
                linkSection(review, 'approvals', 0);
                status.textContent = '事项确认已送交待确认队列。';
            } else {
                await api('cards', 'POST', {title: current.title, text:content, subtype:current.subtype,
                    template_id:current.id, template_revision:current.revision});
                linkSection(review, 'cards', 1);
                status.textContent = '卡片已保存。';
            }
            review.hidden = false;
            progress.textContent = status.textContent;
            text.value = '';
            text.dispatchEvent(new Event('input'));
        } finally {
            text.disabled = false;
        }
    }), status, review);
}
