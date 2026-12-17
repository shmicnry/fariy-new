import {character, takeMindDestination, distribution, sectionNav, linkSection, foldPanel, panelPair, facts, recordTitle, renderOverview, renderFlows} from './workspace.js';
import {renderCognitionGraph} from './explorers.js';
import {approvalCard, approvalState, cardSchedule, cardSummary, cardTypes, createCard, renderCardPreview,
    renderTaskCard, renderCardTemplates, scheduledAt, scheduleApprovalExpiry} from './cards.js';
import {cardGraphic} from './card-art.js';
import {
    renderAssessments
} from './assessments.js';
import {
    renderKnowledge
} from './knowledge.js';
import {
    renderMac,
    renderSkills
} from './p3.js';
import {
    renderAutonomy
} from './p5.js';
import {
    renderModels,
    renderDevices,
    renderMemories,
    renderConversation,
    clearConversationDraft,
    explain,
    resumeEventCursor,
    watchEvents
} from './p1.js';
import {
    renderDuplex
} from './duplex.js';
// Web requests use the HTTP-only session cookie.
let stopEvents = null,
    conversation = null;
let duplex = null;
let connected = false;
let serviceCapabilities = {};
const access = document.querySelector(".access-screen");
let eventRefresh = null;
let conversationRefresh = null;
let mindBrowsing = {};
let routeDirty = false;
let pendingUpdates = 0;
let routeLoadingToken = 0;
let routeLoadingTimer = null;
let renderedUnread = null;
const reminderTimers = new Map();
let reminderSession = 0;
let updateCardPreview;
let approvalDeadlineTimer;
const names = {
    overview: '运行总览',
    mind: '心智识海',
    world: '世界模型',
    memories: '记忆审阅',
    models: '模型与路由',
    devices: '设备与连接',
    learning: '学习中心',
    assessments: '学习测验',
    evolution: '成长与进化',
    skills: '技能中心',
    mac: '本机授权',
    flows: '流程管理',
    pet: 'Fairy',
    cards: '卡片管理',
    approvals: '待确认操作',
    chat: '对话',
    duplex: '全双工对话'
};
const navGroups = [
    ['概览与运行', ['overview', 'chat', 'duplex', 'flows']],
    ['认知与学习', ['mind', 'world', 'memories', 'learning', 'assessments']],
    ['能力与授权', ['skills', 'mac', 'evolution']],
    ['形象与交互', ['pet', 'cards', 'approvals']],
];
const systemNavGroup = ['系统工具', ['models', 'devices']];
const routeGroups = Object.fromEntries([...navGroups, systemNavGroup].flatMap(([group, routes]) => routes.map(route => [route, group])));
const iconPaths = {
    overview: ['M4 10.5 12 4l8 6.5V20h-6v-6h-4v6H4z'],
    chat: ['M5 5.5h14v10H9l-4 3z'],
    duplex: ['M12 4a3 3 0 0 1 3 3v4a3 3 0 0 1-6 0V7a3 3 0 0 1 3-3zM6.5 11a5.5 5.5 0 0 0 11 0M12 16.5V20'],
    mind: ['m12 3 1.4 4.1L17.5 8l-3.4 2.6 1.2 4.2-3.3-2.4-3.3 2.4 1.2-4.2L6.5 8l4.1-.9z'],
    world: ['M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM3.5 12h17M12 3.5c2 2.2 3 5 3 8.5s-1 6.3-3 8.5c-2-2.2-3-5-3-8.5s1-6.3 3-8.5z'],
    memories: ['M6 5.5h11v14l-5.5-3.2L6 19.5z'],
    learning: ['M4.5 5.5h6a2 2 0 0 1 2 2v11a2 2 0 0 0-2-2h-6zM19.5 5.5h-4a2 2 0 0 0-2 2v11a2 2 0 0 1 2-2h4z'],
    assessments: ['M6 4.5h12v15H6zM9 9h6M9 13h6M9 17h3'],
    evolution: ['M5 17c3.4 0 3.4-10 7-10 2.2 0 2.7 5.5 7 5.5M15 9l4 3.5-4 3.5'],
    flows: ['M6 6h5v5H6zM13 13h5v5h-5zM11 8.5h2M11 15.5h2M8.5 11v2.5M15.5 11v2'],
    skills: ['M8 4.5h8v3l2.5 2.5-2.5 2.5v7H8v-7L5.5 10 8 7.5z'],
    mac: ['M4 5.5h16v10H4zM9 19h6M12 15.5V19'],
    pet: ['M8 12.5c-1.8-3.4-4.5-2-3.7.9.5 1.7 2 2.7 3.7 3.2M16 12.5c1.8-3.4 4.5-2 3.7.9-.5 1.7-2 2.7-3.7 3.2M8 14.5c0-2 1.8-3.5 4-3.5s4 1.5 4 3.5c0 2.3-1.7 4-4 4s-4-1.7-4-4z'],
    cards: ['M5 6.5h14v11H5zM5 9.5h14'],
    approvals: ['M12 3.8 19 6v6c0 4.1-2.6 6.9-7 8.2-4.4-1.3-7-4.1-7-8.2V6zM9 12l2 2 4-4'],
    models: ['M4 7h10M18 7h2M4 17h2M10 17h10M16 4.5v5M8 14.5v5'],
    devices: ['M7 4.5h10v15H7zM10 17h4M4 8.5h3M4 12h3M17 8.5h3M17 12h3']
};
const $ = id => document.getElementById(id);
let releaseVoicePreview;
let viewLifetime;
const disposeView = () => {
    updateCardPreview = null;
    viewLifetime?.abort();
    viewLifetime = null;
    $('content').querySelectorAll('[data-atlas]').forEach(atlas => atlas.dispose?.());
    releaseVoicePreview?.();
    releaseVoicePreview = null;
    $('content').querySelectorAll('.character-stage').forEach(stage => stage.dispose?.());
};
const el = (tag, text, cls) => {
    const e = document.createElement(tag);
    if (text !== undefined) e.textContent = text;
    if (cls) e.className = cls;
    return e
};
const icon = name => {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    svg.classList.add('nav-icon');
    for (const pathData of iconPaths[name] || []) {
        const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        path.setAttribute('d', pathData);
        svg.append(path);
    }
    return svg;
};
const clearRouteSkeleton = () => {
    routeLoadingToken += 1;
    if (routeLoadingTimer) {
        clearTimeout(routeLoadingTimer);
        routeLoadingTimer = null;
    }
    document.querySelector('.route-skeleton')?.remove();
};
const beginRouteLoading = route => {
    clearRouteSkeleton();
    const marker = routeLoadingToken;
    routeLoadingTimer = setTimeout(() => {
        const view = $('content').querySelector('.workspace-view');
        if (marker !== routeLoadingToken || view?.childElementCount) return;
        const skeleton = el('section', undefined, 'route-skeleton');
        skeleton.setAttribute('role', 'status');
        skeleton.setAttribute('aria-live', 'polite');
        skeleton.setAttribute('aria-busy', 'true');
        skeleton.setAttribute('aria-label', '正在读取' + (names[route] || 'Fairy') + '状态');
        for (let i = 0; i < 3; i += 1) {
            const card = el('div', undefined, 'skeleton-card');
            card.append(
                el('span', undefined, i === 0 ? 'skeleton-line skeleton-title' : 'skeleton-line'),
                el('span', undefined, 'skeleton-line skeleton-copy'),
                el('span', undefined, 'skeleton-line skeleton-copy skeleton-copy-short')
            );
            skeleton.append(card);
        }
        skeleton.append(el('span', '正在读取真实状态…', 'visually-hidden'));
        $('content').append(skeleton);
    }, 180);
};
async function apiResponse(path, method = 'GET', body, signal) {
    const headers = {};
    const binary = body instanceof Blob;
    if (body) {
        headers['Content-Type'] = binary ? 'application/octet-stream' : 'application/json';
        if (path === 'turns') headers['X-Fairy-Timezone'] = Intl.DateTimeFormat().resolvedOptions().timeZone;
        headers['Idempotency-Key'] = crypto.randomUUID()
    }
    const r = await fetch('/v2/' + path, {
        signal,
        cache: path === 'cognition/language' ? 'no-store' : 'default',
        method,
        headers,
        body: binary ? body : body ? JSON.stringify(body) : undefined
    });
    if (!r.ok) {
        let detail;
        try {
            detail = (await r.json()).detail;
        } catch {
            detail = r.statusText;
        }
        throw Error(r.status + ' ' + JSON.stringify(detail))
    }
    return r
}
async function api(path, method = 'GET', body, signal) {
    const response = await apiResponse(path, method, body, signal);
    return response.json()
}
const panel = (title, parent = $('content')) => {
    if (parent.isConnected) clearRouteSkeleton();
    const p = el('section', undefined, 'panel continuous-surface');
    const heading = el('h2');
    const value = String(title);
    const dot = value.lastIndexOf('.');
    if (dot > 0 && value.length > 42) {
        const extension = value.slice(dot);
        const stemBudget = Math.max(12, 39 - extension.length);
        heading.textContent = value.slice(0, stemBudget).trimEnd() + '…' + extension;
        heading.title = value;
    } else {
        heading.textContent = value;
    }
    p.append(heading);
    parent.append(p);
    return p
};
const button = (text, fn, variant) => {
    let kind = variant;
    if (!kind) {
        if (/(删除|遗忘|撤回|拒绝|停用|撤销|清除|回退)/.test(text)) kind = 'danger';
        else if (/(查看|检索|读取|刷新|检测|取消|中断|停止|暂不|加入题目|开卷|闭卷|不记住|需要练习|选择)/.test(text)) kind = 'secondary';
        else kind = 'primary';
    }
    const b = el('button', text, 'button button-' + kind);
    b.type = 'button';
    b.onclick = () => run(async () => {
        if (b.hasAttribute('aria-busy')) return;
        const session = reminderSession;
        const hadFocus = document.activeElement === b;
        b.disabled = true;
        b.setAttribute('aria-busy', 'true');
        const spinner = setTimeout(() => {
            if (b.isConnected) b.classList.add('is-loading');
        }, 160);
        try {
            const result = await fn();
            if (session === reminderSession && result !== false
                && !/(查看|检索|读取|检测|查询|刷新|打开|选择|停止|中断)/.test(text)) {
                showToast(text + '已完成');
            }
        } finally {
            clearTimeout(spinner);
            b.disabled = false;
            b.classList.remove('is-loading');
            b.removeAttribute('aria-busy');
            if (hadFocus && b.isConnected && document.activeElement === document.body) b.focus({preventScroll: true});
        }
    }, b);
    return b
};
let fieldId = 0;
const controlLabel = (title, control, parent, options = {}) => {
    const {help, maxChars, required, rows} = typeof options === 'string' ? {help: options} : options;
    const id = 'field-' + ++fieldId;
    const label = el('label', undefined, 'field');
    label.append(el('span', title, 'field-label'), control);
    const describedBy = [];
    if (help) {
        const hint = el('small', help, 'field-help');
        hint.id = id + '-hint';
        describedBy.push(hint.id);
        label.append(hint);
    }
    if (rows) control.rows = rows;
    if (required) control.required = true;
    if (maxChars) {
        const count = el('span', '', 'field-count');
        count.id = id + '-count';
        describedBy.push(count.id);
        label.firstElementChild.append(count);
        control.dataset.maxChars = maxChars;
        const updateCount = () => {
            const length = Array.from(control.value).length;
            count.textContent = length.toLocaleString('zh-CN') + ' / ' + maxChars.toLocaleString('zh-CN');
            count.classList.toggle('over-limit', length > maxChars);
        };
        control.addEventListener('input', updateCount);
        updateCount();
    }
    const error = el('small', '', 'field-error');
    error.id = id + '-error';
    error.hidden = true;
    error.setAttribute('role', 'status');
    describedBy.push(error.id);
    label.append(error);
    control.setAttribute('aria-describedby', describedBy.join(' '));
    control.addEventListener('input', () => {
        error.hidden = true;
        control.removeAttribute('aria-invalid');
    });
    parent.append(label);
    control.classList.add('control');
    if (!control.getAttribute('aria-label')) control.setAttribute('aria-label', title);
    return control;
};
const validateFields = (...controls) => {
    let firstInvalid;
    for (const control of controls) {
        if (control.disabled) continue;
        const maxChars = Number(control.dataset.maxChars);
        let message = '';
        if (control.required && !control.value.trim()) message = '请填写或选择此字段。';
        else if (maxChars && Array.from(control.value).length > maxChars) message = '最多输入 ' + maxChars.toLocaleString('zh-CN') + ' 个字符。';
        else if (!control.validity.valid) message = control.validationMessage;
        const error = control.closest('.field').querySelector('.field-error');
        error.textContent = message;
        error.hidden = !message;
        if (message) {
            control.setAttribute('aria-invalid', 'true');
            firstInvalid ??= control;
        } else control.removeAttribute('aria-invalid');
    }
    firstInvalid?.focus();
    return !firstInvalid;
};
const openDialog = (title, content, options = {}) => {
    if (!connected) return;
    const dialog = $('detailDialog');
    const variant = options.variant || 'modal';
    dialog.dataset.variant = variant;
    dialog.dataset.backdropDismiss = options.dismissOnBackdrop === false ? 'false' : 'true';
    dialog.classList.toggle('detail-drawer', variant === 'drawer');
    dialog.classList.toggle('confirm-dialog', variant === 'confirm');
    $('dialogTitle').textContent = title;
    $('dialogBody').replaceChildren(content);
    if (!dialog.open) dialog.showModal();
};
const closeDialog = () => {
    const dialog = $('detailDialog');
    if (dialog.open) dialog.close();
};
const showToast = (message, tone = 'success') => {
    const toast = el('div', message, `toast toast-${tone}`);
    toast.setAttribute('role', tone === 'error' ? 'alert' : 'status');
    const region = $('toastRegion');
    // Keep outstanding errors visible when several actions finish together.
    if (tone === 'success') region.querySelector('.toast-success')?.remove();
    region.append(toast);
    requestAnimationFrame(() => toast.classList.add('visible'));
    setTimeout(() => {
        toast.classList.remove('visible');
        setTimeout(() => toast.remove(), 180);
    }, 2300);
};
const confirmButton = (label, title, message, fn, variant = 'danger') => {
    const trigger = el('button', label, `button button-${variant}`);
    trigger.type = 'button';
    trigger.onclick = () => {
        const body = el('div', undefined, 'confirm-content');
        body.append(el('p', message));
        const actions = el('div', undefined, 'button-row dialog-actions');
        const cancel = el('button', '取消', 'button button-secondary');
        cancel.type = 'button';
        const confirm = button(label, async () => {
            if (await fn() === false) return false;
            if (confirm.isConnected) closeDialog();
        }, variant);
        cancel.onclick = () => {
            if (!confirm.hasAttribute('aria-busy')) closeDialog();
        };
        actions.append(cancel, confirm);
        body.append(actions);
        openDialog(title, body, {variant: 'confirm', dismissOnBackdrop: false});
        cancel.focus();
    };
    return trigger;
};
const notificationStorageKey = 'fairy.notifications.v1';
const eventCursorKey = 'fairy.event-cursor.v1';
const notificationRoutes = [
    [/^learning\.chunk_read$/, null, ['learning'], false],
    [/^memory\.|^sources\./, '记忆与来源已更新', ['mind', 'memories', 'chat']],
    [/^learning\./, '学习进度已更新', ['overview', 'mind', 'learning', 'assessments', 'evolution']],
    [/^skill\./, '技能状态已更新', ['skills', 'mac', 'overview']],
    [/^autonomy\./, '自主学习候选已更新', ['evolution', 'flows', 'overview', 'mind']],
    [/^input\.received$|^turn\./, null, ['mind'], false],
    [/^evolution\.growth_changed$/, '成长记录已更新', ['evolution', 'flows'], false],
    [/^evolution\./, '成长与进化已更新', ['evolution', 'flows']],
    [/^approval\.|^note\./, '待确认操作已更新', ['approvals', 'cards', 'overview']],
    [/^card\./, '卡片已更新', ['cards'], false],
    [/^model\.recovered/, '模型请求状态已恢复', ['chat', 'models', 'overview']],
    [/^device\./, '设备连接已更新', ['devices', 'overview']]
];
// Browser preferences are optional. The service session uses its HTTP-only cookie.
function readPreference(key) {
    try { return localStorage.getItem(key); } catch { return null; }
}
function savePreference(key, value) {
    try { localStorage.setItem(key, value); } catch { /* Private or full storage. */ }
}
function loadNotifications() {
    try {
        const data = JSON.parse(readPreference(notificationStorageKey) || '[]');
        return Array.isArray(data) ? data.filter(item => item && item.id && item.text) : [];
    } catch {
        return [];
    }
}
let notifications = loadNotifications();
function eventMeta(event) {
    if (event.type === 'card.reminder_due') {
        return {text: `提醒：${event.payload?.title || '卡片'}`, routes: ['cards'], notify: true};
    }
    const match = notificationRoutes.find(([pattern]) => pattern.test(event.type || ''));
    if (!match) return null;
    return {text: match[1], routes: match[2], notify: match[3] !== false && Boolean(match[1])};
}
function saveNotifications() {
    notifications = notifications.slice(0, 30);
    savePreference(notificationStorageKey, JSON.stringify(notifications));
    const badge = $('notificationBadge');
    const unread = notifications.filter(item => !item.read).length;
    badge.textContent = unread > 9 ? '9+' : String(unread);
    badge.hidden = unread === 0;
    if (renderedUnread !== null && unread > renderedUnread && unread > 0) {
        badge.classList.remove('badge-pop');
        void badge.offsetWidth;
        badge.classList.add('badge-pop');
    }
    renderedUnread = unread;
}
function addNotification(event, meta) {
    if (!connected) return;
    const id = String(event.id || event.seq || crypto.randomUUID());
    if (notifications.some(item => item.id === id)) return;
    notifications.unshift({
        id,
        text: meta.text,
        detail: event.type,
        routes: meta.routes,
        createdAt: event.created_at || new Date().toISOString(),
        read: false
    });
    saveNotifications();
    showSystemNotification(meta);
}
async function showSystemNotification(meta) {
    const session = reminderSession;
    if (!connected || !('Notification' in window) || Notification.permission !== 'granted' || !document.hidden) return;
    const options = {body: meta.text, tag: 'fairy-' + meta.text, silent: false};
    try {
        if ('serviceWorker' in navigator) {
            const registration = await navigator.serviceWorker.ready;
            if (!connected || session !== reminderSession) return;
            await registration.showNotification('Fairy', options);
        } else {
            new Notification('Fairy', options);
        }
    } catch {
        // The in-app notification center remains available when system notifications fail.
    }
}
function showNotificationCenter() {
    const body = el('div', undefined, 'notification-center');
    const actions = el('div', undefined, 'button-row');
    if ('Notification' in window) {
        const permission = Notification.permission;
        body.append(el(
            'p',
            permission === 'granted'
                ? '系统通知已授权。页面在后台时，Fairy 会发送简短提醒。'
                : permission === 'denied'
                    ? '系统通知已被浏览器拒绝，请在网站设置中重新允许。'
                    : '系统通知尚未授权；站内通知中心不受影响。',
            'muted'
        ));
        if (permission === 'default') {
            actions.append(button('启用系统通知', async () => {
                await Notification.requestPermission();
                showNotificationCenter();
            }, 'secondary'));
        }
    } else {
        body.append(el('p', '当前浏览器不支持系统通知；站内通知中心仍可使用。', 'muted'));
    }
    if (notifications.length) {
        actions.append(button('全部标为已读', async () => {
            notifications = notifications.map(item => ({...item, read: true}));
            saveNotifications();
            showNotificationCenter();
        }, 'secondary'), button('清空通知', async () => {
            notifications = [];
            saveNotifications();
            showNotificationCenter();
        }, 'danger'));
    }
    body.append(actions);
    if (!notifications.length) {
        body.append(el('p', '还没有后台更新。', 'muted'));
    }
    for (const item of notifications) {
        const row = el('button', undefined, 'notification-row');
        row.type = 'button';
        row.append(
            el('strong', item.text),
            el('small', new Date(item.createdAt).toLocaleString() + ' · ' + item.detail),
            el('span', item.read ? '已读' : '未读', item.read ? 'tag' : 'tag tag-unread')
        );
        row.onclick = () => {
            item.read = true;
            saveNotifications();
            $('detailDialog').close();
            if (item.routes?.[0]) location.hash = item.routes[0];
        };
        body.append(row);
    }
    openDialog('通知中心', body, {variant: 'drawer'});
}
function showSyncNotice(event, meta) {
    pendingUpdates += 1;
    const text = meta.text || '当前页面数据已更新';
    $('syncNoticeText').textContent = `${text}${pendingUpdates > 1 ? `（${pendingUpdates} 项）` : ''}`;
    $('syncNotice').hidden = false;
}
function scheduleReminders(cards, session = reminderSession) {
    if (!connected || session !== reminderSession) return;
    const active = new Set();
    // Multi-task notifications need the server's session boundaries. Leave those to SSE.
    const todoCounts = new Map();
    for (const card of cards) {
        if (card.subtype !== 'todo') continue;
        const minute = Math.floor(Date.parse(scheduledAt(card)) / 60000);
        if (Number.isFinite(minute)) todoCounts.set(minute, (todoCounts.get(minute) || 0) + 1);
    }
    for (const card of cards) {
        const instant = scheduledAt(card);
        if (!instant) continue;
        const at = Date.parse(instant);
        if (at <= Date.now()) continue;
        if (card.subtype === 'todo' && todoCounts.get(Math.floor(at / 60000)) > 1) continue;
        const key = `${card.id}:${instant}`;
        active.add(key);
        if (reminderTimers.has(key)) continue;
        const check = async () => {
            if (!connected || session !== reminderSession || !reminderTimers.has(key)) return;
            const remaining = at - Date.now();
            if (remaining > 0) {
                reminderTimers.set(key, setTimeout(check, Math.min(remaining, 2_147_000_000)));
                return;
            }
            reminderTimers.delete(key);
            // A phone may have completed or moved this item while the tab was asleep.
            const latest = await api('cards', 'GET', undefined, AbortSignal.timeout(10000)).catch(() => null);
            if (!connected || session !== reminderSession || !latest) return;
            const current = latest.find(item => item.id === card.id);
            if (!current || scheduledAt(current) !== instant) return;
            updateCardPreview?.(current);
            const meta = {text: `提醒：${current.title}`, routes: ['cards'], notify: true};
            addNotification(
                {id: `reminder:${key}`, type: 'card.reminder_due', created_at: new Date().toISOString()},
                meta
            );
        };
        reminderTimers.set(key, setTimeout(check, Math.min(at - Date.now(), 2_147_000_000)));
    }
    for (const [key, timer] of reminderTimers) {
        if (!active.has(key)) {
            clearTimeout(timer);
            reminderTimers.delete(key);
        }
    }
}
async function run(fn, trigger) {
    $('error').textContent = '';
    const dialog = trigger?.closest('dialog');
    const panel = trigger?.closest('article, form, .profile-settings, .panel');
    panel?.querySelector(':scope > .action-feedback')?.remove();
    const currentRoute = document.querySelector('main').dataset.route;
    dialog?.querySelector('.dialog-action-error')?.remove();
    try {
        await fn()
    } catch (e) {
        const message = String(e?.message || '操作失败');
        const code = message.match(/"([a-z][a-z0-9_]+)"/)?.[1]
            || message.match(/^([a-z][a-z0-9_]+)$/)?.[1];
        const label = explain(code || message);
        if (dialog?.open && trigger.isConnected) {
            const error = el('p', label, 'dialog-action-error');
            error.setAttribute('role', 'alert');
            $('dialogBody').prepend(error);
            error.scrollIntoView({block:'nearest'});
        } else if (panel?.isConnected && trigger.isConnected) {
            const feedback = el('p', label, 'action-feedback');
            feedback.setAttribute('role', 'alert');
            const block = [...panel.children].find(child => child.contains(trigger));
            (block || trigger).after(feedback);
            feedback.scrollIntoView({block: 'nearest'});
        } else if (!trigger || currentRoute === document.querySelector('main').dataset.route) {
            $('error').textContent = label;
        }
    }
}
async function renderPreservingScroll() {
    const previous = window.scrollY;
    await render();
    requestAnimationFrame(() => window.scrollTo({top: previous, behavior: 'instant'}));
}
const statuses = {
    active: '已保存',
    queued: '等待处理',
    completed: '已完成',
    pending: '正在回应',
    interrupted: '已中断',
    failed: '失败',
    running: '运行中',
    degraded: '降级运行',
    missing: '未启动',
    awaiting_assessment: '待评阅',
    needs_practice: '需要练习',
    planned: '待启动',
    blocked: '等待处理',
    paused: '已暂停',
    cancelled: '已取消',
    succeeded: '已完成',
};
const statusName = state => (statuses[state] || state) ?? '状态未记录';

function records(p, rows) {
    if (!rows.length) p.append(el('p', '暂无记录。', 'muted'));
    for (const r of rows) {
        const row = el('div', undefined, 'row');
        row.append(el('strong', r.title || r.text || r.id));
        const state = r.stage || r.status;
        if (state) row.append(el('p', (statuses[state] || state) + (r.steps_total ? ' · 已核验 ' + r.steps_verified + ' / ' + r.steps_total : ''), 'muted'));
        if (r.reply) row.append(el('p', r.reply));
        if (r.error) row.append(el('p', explain(r.error)));
        if (r.summary) row.append(el('p', r.summary));
        if (r.notes) row.append(el('p', r.notes));
        if (r.remind_at) row.append(el('p', '提醒时间：' + new Date(r.remind_at).toLocaleString(), 'muted'));
        if (r.executable === false) row.append(el('p', '知识条目，无执行权限', 'muted'));
        const details = el('details', undefined, 'record-disclosure');
        const summary = el('summary');
        summary.append(
            el('span', '来源、状态与原始记录'),
            el('span', Object.keys(r).length + ' 个字段', 'disclosure-meta')
        );
        details.append(summary, el('pre', JSON.stringify(r, null, 2)));
        row.append(details);
        p.append(row)
    }
}
async function render() {
    clearTimeout(approvalDeadlineTimer);
    const requestedRoute = location.hash.slice(1);
    const route = requestedRoute === 'more' ? 'overview' : requestedRoute || 'overview';
    if (requestedRoute === 'more') history.replaceState(history.state, '', '#overview');
    routeDirty = false;
    pendingUpdates = 0;
    $('syncNotice').hidden = true;
    const recordDestination = takeMindDestination(route);
    const wasSearchingMind = route === 'mind' && document.activeElement?.getAttribute('aria-label') === '搜索识海';
    const routeChanged = document.querySelector('main').dataset.route !== route;
    if (routeChanged) mindBrowsing = {};
    document.querySelector('main').dataset.route = route;
    $('title').textContent = names[route] || 'Fairy';
    $('pageGroup').textContent = routeGroups[route] || '工作台';
    let symbol = document.querySelector('.page-heading > .page-symbol');
    if (!symbol) {
        symbol = el('span', undefined, 'page-symbol');
        $('title').before(symbol);
    }
    symbol.replaceChildren(icon(route));
    document.title = (names[route] || '工作台') + ' · Fairy 服务管理后台';
    duplex?.dispose();
    duplex = null;
    conversation?.dispose();
    conversation = null;
    clearTimeout(conversationRefresh);
    disposeView();
    const view = el('div', undefined, 'workspace-view');
    $('content').replaceChildren(view);
    document.querySelectorAll('#nav a, #systemNav a').forEach(a => {
        const selected = a.hash === '#' + route;
        a.classList.toggle('active', selected);
        if (selected) {
            a.setAttribute('aria-current', 'page');
            const group = a.closest('details.nav-group');
            if (group && routeChanged) group.open = true;
        } else a.removeAttribute('aria-current');
    });
    if (!connected) return;
    const session = reminderSession;
    const currentSession = () => connected && session === reminderSession;
    viewLifetime = new AbortController();
    const ui = {
        capabilities: serviceCapabilities,
        recordDestination,
        mindBrowsing,
        api,
        apiResponse,
        icon,
        el,
        view,
        viewSignal: viewLifetime.signal,
        panel: (title, parent = view) => panel(title, parent),
        statusName,
        button,
        confirmButton,
        controlLabel,
        validateFields,
        openDialog: (...args) => {
            if (currentSession() && view.isConnected) openDialog(...args);
        },
        closeDialog: () => {
            if (currentSession() && view.isConnected) closeDialog();
        },
        refresh: () => currentSession() && renderPreservingScroll(),
        // A successful action may have refreshed its own view before reporting.
        showToast: (...args) => {
            if (currentSession()) showToast(...args);
        }
    };
    view.setAttribute('aria-busy', 'true');
    beginRouteLoading(route);
    try {
        await renderRoute(route, ui);
        if (view.isConnected && recordDestination) {
            const record = [...view.querySelectorAll('[data-work-id]')].find(item => item.dataset.workId === recordDestination);
            if (record) {
                if (record.tagName === 'DETAILS') record.open = true;
                record.tabIndex = -1;
                record.focus({preventScroll:true});
                record.scrollIntoView({block:'nearest'});
            } else showToast('这条工作记录已更新，请查看当前列表。');
        }
        if (view.isConnected && wasSearchingMind && document.activeElement === document.body) {
            view.querySelector('[aria-label="搜索识海"]')?.focus({preventScroll:true});
        }
    } catch (error) {
        if (view.isConnected) {
            view.replaceChildren();
            const recovery = panel('页面加载失败', view);
            recovery.classList.add('page-load-error');
            const reason = el('p', explain(error.message || '暂时无法读取页面数据。'), 'action-feedback');
            reason.setAttribute('role', 'alert');
            recovery.append(reason, button('重新加载本页', async () => { await render(); return false; }, 'secondary'));
        }
    } finally {
        if (view.isConnected) {
            view.setAttribute('aria-busy', 'false');
            clearRouteSkeleton();
        }
    }
}

async function renderRoute(route, ui) {
    const {panel} = ui;
    if (route === 'world') return renderKnowledge(ui);
    if (route === 'assessments') return renderAssessments(ui);
    if (route === 'models') return renderModels(ui);
    if (route === 'devices') return renderDevices(ui);
    if (route === 'memories') {
        const label = document.querySelector('#nav a[href="#memories"] span');
        if (label) label.textContent = names.memories;
        return renderMemories(ui)
    }
    if (route === 'chat') {
        const controller = await renderConversation(ui);
        if (ui.view.isConnected) conversation = controller;
        else controller.dispose();
        return
    }
    if (route === 'duplex') {
        const controller = await renderDuplex(ui);
        if (ui.view.isConnected) duplex = controller;
        else controller.dispose();
        return
    }
    if (route === 'skills') {
        await renderSkills(ui);
        return
    }
    if (route === 'mac') {
        await renderMac(ui);
        return
    }
    if (route === 'evolution') {
        await renderAutonomy(ui);
        return
    }
    if (route === 'overview') {
        const controller = await renderOverview(ui);
        if (ui.view.isConnected) conversation = controller;
        else controller.dispose();
        return;
    }
    if (route === 'mind') return renderCognitionGraph(ui);
    if (route === 'flows') return renderFlows(ui);
    if (route === 'learning') {
        const courses = await api('learning/courses');
        const shelf = panel('学习进度');
        const courseSearch = el('input');
        courseSearch.type = 'search';
        courseSearch.placeholder = '输入课程标题';
        courseSearch.setAttribute('aria-label', '搜索课程');
        const searchLabel = el('label', undefined, 'inline-field');
        searchLabel.append(el('span', '搜索课程'), courseSearch);
        const choice = el('select');
        choice.setAttribute('aria-label', '课程状态');
        const selector = el('label', undefined, 'inline-field');
        for (const [text, value] of [['全部状态', 'all'], ['待学习', 'queued'], ['进行中', 'studying'], ['待评阅', 'review'], ['已学', 'mastered']]) choice.append(new Option(text, value));
        selector.append(el('span', '课程状态'), choice);
        const groups = el('div', undefined, 'workspace-controls');
        groups.append(searchLabel, selector);
        const addMaterial = button('添加学习材料', () => {
            selectLearning(1);
            title.focus();
            return false;
        }, 'secondary');
        groups.append(addMaterial);
        const shelfRows = el('div', undefined, 'course-shelves');
        const sections = new Map();
        for (const [state, label] of [['studying', '进行中'], ['queued', '待学习'], ['review', '待评阅与复习'], ['mastered', '已学习']]) {
            const section = el('section', undefined, 'course-section');
            const grid = el('div', undefined, 'course-grid');
            const heading = el('h3', label);
            section.append(heading, grid);
            sections.set(state, {section, grid, heading, label});
            shelfRows.append(section);
        }
        const courseEmpty = el('p', '没有符合条件的课程。', 'workspace-empty');
        const courseStage = course => course.mastered ? 'mastered' : ['awaiting_assessment', 'needs_practice'].includes(course.stage) ? 'review' : course.stage === 'queued' ? 'queued' : 'studying';
        const stages = [...sections].map(([value, {label}]) => ({
            value, label, count: courses.filter(course => courseStage(course) === value).length
        }));
        const courseDesk = el('div', undefined, 'collection-desk');
        const courseTools = el('div', undefined, 'collection-tools');
        courseTools.append(distribution(ui, '全部课程', choice, stages), groups);
        const courseList = el('div', undefined, 'collection-results');
        const resultTitle = el('h3', '课程目录', 'collection-title');
        const visibleCount = el('small', '', 'muted');
        resultTitle.append(visibleCount);
        courseList.append(resultTitle, courseEmpty, shelfRows);
        courseDesk.append(courseTools, courseList);
        shelf.append(courseDesk);
        const applyCourseFilter = () => {
            const keyword = courseSearch.value.trim().toLocaleLowerCase();
            let visible = 0;
            for (const [state, group] of sections) {
                let count = 0;
                for (const card of group.grid.children) {
                    card.hidden = (choice.value !== 'all' && state !== choice.value)
                        || !card.querySelector('summary strong').title.toLocaleLowerCase().includes(keyword);
                    if (!card.hidden) count++;
                }
                group.section.hidden = count === 0;
                group.heading.textContent = group.label + ' · ' + count;
                visible += count;
            }
            courseEmpty.hidden = visible > 0;
            visibleCount.textContent = visible + ' 门';
        };
        choice.addEventListener('change', applyCourseFilter);
        courseSearch.addEventListener('input', applyCourseFilter);
        const p = panel('添加文字材料');
        const title = el('input');
        controlLabel('材料标题', title, p, {maxChars: 160, required: true});
        const text = el('textarea');
        text.placeholder = '粘贴要学习的原文';
        controlLabel('材料正文', text, p, {rows: 6, maxChars: 16000, required: true});
        p.append(button('添加并排队', async () => {
            if (!validateFields(title, text)) return false;
            await api('learning/materials', 'POST', {
                title: title.value,
                text: text.value
            });
            selectLearning(0);
            await render()
        }));
        const sourceLink = el('a', '添加网页或复核来源', 'button button-secondary');
        linkSection(sourceLink, 'world', 2);
        p.append(sourceLink);
        const uploadPanel = panel('上传学习文件');
        const file = el('input');
        file.type = 'file';
        file.accept = '.txt,.md,.pdf,.docx,.png,.jpg,.jpeg,.heic,.tiff';
        controlLabel('学习文件', file, uploadPanel, {required: true, help: '单个文件不超过 1 MiB。支持 TXT、Markdown、PDF、DOCX。安装本机文字识别组件后支持 PNG、JPEG、HEIC、TIFF。'});
        uploadPanel.append(button('上传并学习', async () => {
            if (!validateFields(file)) return false;
            const selected = file.files[0];
            if (selected.size > 1048576) throw Error('文件上限为 1 MiB');
            if (Array.from(selected.name).length > 160) throw Error('文件名最多 160 个字符。');
            const bytes = new Uint8Array(await selected.arrayBuffer());
            let binary = '';
            for (const b of bytes) binary += String.fromCharCode(b);
            await api('learning/files', 'POST', {
                filename: selected.name,
                content_base64: btoa(binary)
            });
            selectLearning(0);
            await render();
        }));
        const lookup = panel('原文检索');
        const query = el('input');
        query.type = 'search';
        const queryForm = el('div', undefined, 'learning-search-form');
        lookup.append(queryForm);
        controlLabel('原文检索关键词', query, queryForm, {maxChars: 1000, required: true});
        const matches = el('div', undefined, 'learning-search-hits');
        matches.setAttribute('aria-live', 'polite');
        let searchRevision = 0;
        query.addEventListener('input', () => {
            searchRevision++;
            matches.replaceChildren();
        });
        const findText = button('检索原文', async () => {
            if (!validateFields(query)) return false;
            const revision = searchRevision;
            const data = await api('learning/search?q=' + encodeURIComponent(query.value));
            if (revision !== searchRevision) return false;
            matches.replaceChildren();
            for (const item of data.results) {
                const hit = el('article', undefined, 'source-hit');
                hit.append(el('blockquote', item.text), el('small', '原文位置 ' + item.start + '–' + item.end + ' · 来源 ' + item.source_ids[0], 'muted'));
                matches.append(hit);
            }
            if (!data.results.length) matches.append(el('p', '没有匹配到有效资料。', 'muted'));
        });
        queryForm.append(findText);
        lookup.append(matches);
        query.addEventListener('keydown', event => {
            if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) findText.click();
        });
        for (const course of courses) {
            const card = el('details', undefined, 'course-card');
            card.dataset.workId = course.id;
            card.dataset.stage = courseStage(course);
            const label = el('summary', undefined, 'course-summary');
            label.append(recordTitle(ui, course.title), el('span', course.mastered ? '已掌握' : statusName(course.stage), 'workspace-badge'));
            const verified = course.steps_verified;
            const total = course.steps_total;
            if (Number.isFinite(verified) && Number.isFinite(total) && total > 0) {
                const progress = el('progress');
                progress.max = total;
                progress.value = verified;
                progress.setAttribute('aria-label', '已验收步骤');
                label.append(progress, el('small', verified + ' / ' + total + ' 步已验收'));
            }
            const nextStep = {queued:'下一步 · 等待材料处理', review:'下一步 · 核对原文并评阅', studying:'下一步 · 查看学习记录', mastered:'可复习原文与已验收记录'};
            label.append(el('span', course.source_eligible === false ? '来源需要复核' : nextStep[card.dataset.stage], 'course-next'));
            const cp = el('div', undefined, 'course-detail');
            card.append(label, cp);
            sections.get(card.dataset.stage).grid.append(card);
            const courseInfo = el('details', undefined, 'record-disclosure');
            courseInfo.append(el('summary', '课程来源与修订 · 版本 ' + course.revision), el('p', course.title, 'record-text'), el('pre', JSON.stringify(course, null, 2)));
            cp.append(courseInfo);
            if (course.source_eligible === false) cp.append(el('p', '来源已失效，课程不能继续确认或将学习结论归纳为知识。', 'route-note'));
            if (course.total_chunks) cp.append(el('p', '已读原文片段 ' + course.read_chunks + ' / ' + course.total_chunks, 'muted'));
            const citations = el('div');
            cp.append(button('查看原文出处', async () => {
                citations.replaceChildren();
                for (const part of await api('learning/courses/' + course.id + '/chunks')) citations.append(el('p', part.text), el('small', '原文字符位置 ' + part.start + '–' + part.end + (part.locations?.length ? '；' + part.locations.map(x => x.label).join('、') : '')))
            }), citations);

            if (['awaiting_assessment', 'needs_practice'].includes(course.stage)) {
                const answer = el('textarea');
                const evidence = el('textarea');
                const practiceFields = el('div', undefined, 'paired-fields');
                cp.append(el('h4', '提交练习', 'course-detail-title'), practiceFields);
                controlLabel('练习答案', answer, practiceFields, {rows: 4, maxChars: 8000, required: true});
                controlLabel('原文依据', evidence, practiceFields, {rows: 3, maxChars: 4000, required: true, help: '逐字摘录支持答案的材料片段。'});
                cp.append(button('提交练习', async () => {
                    if (!validateFields(answer, evidence)) return false;
                    await api('learning/courses/' + course.id + '/practice', 'POST', {
                        revision: course.revision,
                        answer: answer.value,
                        evidence: evidence.value
                    });
                    await render()
                }));
                const practiceList = el('div');
                cp.append(button('查看练习记录', async () => {
                    practiceList.replaceChildren();
                    for (const item of await api('learning/courses/' + course.id + '/practice')) practiceList.append(el('p', item.answer), el('blockquote', item.evidence_quote), el('small', '未自动评分，需人工核对'))
                }), practiceList);
                const evaluation = el('div');
                cp.append(button('评定练习与查看效果', async () => {
                    evaluation.replaceChildren();
                    const report = await api('learning/courses/' + course.id + '/effect');
                    evaluation.append(el('p', '已提交 ' + report.attempts + ' 次，历史已复核 ' + report.reviewed_attempts + ' 次；' + (report.source_eligible ? '当前最近分数 ' + (report.latest_score ?? '暂无') + ' / 5' : '来源已失效，当前没有有效分数；历史最近分数 ' + (report.historical_latest_score ?? '暂无') + ' / 5') + '（人工量表，不代表通用能力）'));
                    if (report.model_assessment_runs) {
                        evaluation.append(el('p', '关联的本地模型固定题目测验已完成 ' + report.model_assessment_runs + ' 次；最近一次答对 ' + report.model_assessment_latest.correct_count + ' / ' + report.model_assessment_latest.total + '（' + report.model_assessment_latest.mode + '）。'));
                    }
                    for (const item of await api('learning/courses/' + course.id + '/practice')) {
                        const box = el('div', undefined, 'memory-row');
                        box.append(el('p', item.answer), el('blockquote', item.evidence_quote));
                        const score = el('input');
                        score.type = 'number';
                        score.min = 0;
                        score.max = 5;
                        score.value = item.score ?? 0;
                        const feedback = el('textarea');
                        controlLabel('评分（0–5）', score, box, {required: true});
                        controlLabel('评语', feedback, box, {rows: 3, maxChars: 2000, required: true});
                        box.append(button('保存评阅结果', async () => {
                            if (!validateFields(score, feedback)) return false;
                            await api('learning/practice/' + item.id, 'PATCH', {
                                revision: item.revision,
                                score: Number(score.value),
                                feedback: feedback.value
                            });
                            await render()
                        }));
                        evaluation.append(box)
                    }
                }), evaluation);
                const proof = el('textarea');
                cp.append(el('h4', '人工验收', 'course-detail-title'));
                controlLabel('课程验收依据', proof, cp, {rows: 3, maxChars: 4000, required: true});
                cp.append(button('记录通过', async () => {
                    if (!validateFields(proof)) return false;
                    await api('learning/courses/' + course.id + '/assess', 'POST', {
                        revision: course.revision,
                        passed: true,
                        evidence: proof.value
                    });
                    await render()
                }), button('需要练习', async () => {
                    if (!validateFields(proof)) return false;
                    await api('learning/courses/' + course.id + '/assess', 'POST', {
                        revision: course.revision,
                        passed: false,
                        evidence: proof.value
                    });
                    await render()
                }))
            }
            if (course.mastered) cp.append(button('归纳为习得知识', async () => {
                await api('skills/acquired?course_id=' + encodeURIComponent(course.id), 'POST', {});
                location.hash = 'skills'
            }))
        }
        const materials = panelPair(ui, p, uploadPanel);
        const selectLearning = sectionNav(ui, 'learning', [
            ['课程', shelf], ['学习材料', materials], ['原文检索', lookup]
        ]);
        applyCourseFilter();
    } else if (route === 'cards') {
        const templates = await renderCardTemplates(ui);
        const session = reminderSession;
        const [cards, requests] = await Promise.all([api('cards'), api('approvals')]);
        if (ui.viewSignal.aborted) return;
        cards.push(...requests.map(approvalCard));
        cards.sort((a,b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
        scheduleReminders(cards, session);
        const library = panel('卡片列表与预览');
        const filter = el('select');
        filter.setAttribute('aria-label', '筛选卡片类别');
        const term = el('input');
        term.type = 'search';
        term.placeholder = '名称或正文';
        term.setAttribute('aria-label', '搜索已创建卡片');
        const searchLabel = el('label', undefined, 'inline-field');
        searchLabel.append(el('span', '搜索卡片'), term);
        filter.append(new Option('全部类别', ''), ...Object.entries(cardTypes).map(([type, label]) => new Option(label, type)));
        const filterLabel = el('label', undefined, 'inline-field');
        filterLabel.append(el('span', '卡片类别'), filter);
        const layout = el('div', undefined, 'card-workspace');
        const list = el('div', undefined, 'workspace-list');
        const preview = el('article', undefined, 'card-preview');
        layout.append(list, preview);
        const catalogTools = el('div', undefined, 'workspace-controls');
        catalogTools.append(searchLabel, filterLabel);
        library.append(catalogTools, layout);
        let selectedCard = cards.find(card => card.id === ui.recordDestination);
        const update = (updated, selectNew = false) => {
            const index = cards.findIndex(item => item.id === updated.id);
            if (ui.viewSignal.aborted || (index >= 0 && updated.revision < cards[index].revision)) return;
            if (index < 0) cards.unshift(updated);
            else cards[index] = updated;
            if (selectNew || selectedCard?.id === updated.id) selectedCard = updated;
            if (selectNew) term.value = filter.value = '';
            scheduleReminders(cards, session);
            drawCards();
        };
        const select = card => {
            selectedCard = card;
            if (!card) return preview.replaceChildren();
            renderTaskCard(ui, card, preview, update);
            if (card.template) preview.append(el('small', '模板 ' + card.template.title + ' · v' + card.template.revision));
        };
        const drawCards = () => {
            clearTimeout(approvalDeadlineTimer);
            approvalDeadlineTimer = scheduleApprovalExpiry(cards, drawCards);
            const count = ui.view.querySelector('.section-nav .section-count');
            if (count) count.textContent = String(cards.length);
            const keyword = term.value.trim().toLocaleLowerCase();
            const shown = cards.filter(card => (!filter.value || filter.value === card.subtype)
                && [card.title,card.text].some(value => String(value || '').toLocaleLowerCase().includes(keyword)));
            const current = shown.includes(selectedCard) ? selectedCard : shown[0];
            list.replaceChildren();
            if (!shown.length) list.append(el('p', '没有匹配的卡片。', 'workspace-empty'));
            preview.hidden = !shown.length;
            for (const card of shown) {
                const row = el('button', undefined, 'button button-secondary card-select');
                row.type = 'button';
                row.dataset.workId = card.id;
                row.title = card.title;
                row.append(el('span', card.title), el('small', cardSummary(card), 'muted'));
                row.addEventListener('click', () => {
                    for (const entry of list.querySelectorAll('button')) entry.setAttribute('aria-pressed', String(entry === row));
                    select(card);
                });
                row.setAttribute('aria-pressed', String(card === current));
                list.append(row);
            }
            select(current);
        };
        term.addEventListener('input', drawCards);
        filter.addEventListener('change', drawCards);
        if (!ui.viewSignal.aborted) updateCardPreview = update;
        drawCards();
        const p = panel('创建卡片');
        const title = el('input');
        controlLabel('卡片名称', title, p, {maxChars: 160, required: true});
        const text = el('textarea');
        const subtype = el('select');
        subtype.append(...Object.entries(cardTypes).map(([type, label]) => new Option(label, type)));
        controlLabel('卡片类别', subtype, p);
        controlLabel('卡片正文', text, p, {rows: 4, maxChars: 16000, required: true});
        const sample = el('article', undefined, 'card-preview');
        const schedule = cardSchedule(ui, p, () => subtype.value, drawSample);
        const draft = () => ({title:title.value, text:text.value, subtype:subtype.value, ...schedule.value()});
        function drawSample() {
            schedule.update();
            renderCardPreview(ui, draft(), sample, text.value || undefined);
            submit.textContent = subtype.value === 'approval' ? '提交确认请求' : '创建卡片';
        }
        const submit = button('创建卡片', async () => {
            if (!validateFields(title, text, schedule.date)) return false;
            const values = draft();
            p.inert = true;
            try {
                const saved = await createCard(ui, values);
                if (ui.viewSignal.aborted) return false;
                update(values.subtype === 'approval' ? approvalCard(saved) : saved, true);
                title.value = text.value = '';
                schedule.reset();
                title.dispatchEvent(new Event('input'));
                text.dispatchEvent(new Event('input'));
                showSection(1);
                return false;
            } finally { p.inert = false; }
        });
        for (const control of [title,text,subtype]) control.addEventListener('input', drawSample);
        p.append(sample, submit);
        drawSample();
        const showSection = sectionNav(ui, 'cards', [
            ['模板维护', templates], ['已创建卡片', library, cards.length], ['创建卡片', p]
        ]);
        if (ui.recordDestination) showSection(1);
    } else if (route === 'approvals') {
        const approvals = await api('approvals');
        const canDecide = approval => approvalState(approval) === 'pending';
        const review = panel('待处理请求');
        const history = panel('已处理与过期请求');
        const pendingEmpty = el('p', '暂无待处理请求。', 'workspace-empty');
        const historyEmpty = el('p', '暂无已处理或过期请求。', 'workspace-empty');
        review.append(pendingEmpty);
        history.append(historyEmpty);
        const pendingRows = new Map();
        const ordered = [...approvals].sort((a, b) => {
            if (canDecide(a) && canDecide(b)) return Date.parse(a.expires_at) - Date.parse(b.expires_at);
            if (canDecide(a) !== canDecide(b)) return canDecide(a) ? -1 : 1;
            return String(b.created_at || '').localeCompare(String(a.created_at || ''));
        });
        for (const item of ordered) {
            const pending = canDecide(item);
            const row = el('article', undefined, 'approval-record memory-row');
            row.dataset.workId = item.id;
            const state = item.decision === 'allow_once' ? '已批准' : item.decision === 'reject' ? '已拒绝' : pending ? '待确认' : '已过期';
            const head = el('div', undefined, 'record-head');
            const badge = el('span', state, 'workspace-badge');
            badge.dataset.tone = pending ? 'warning' : item.decision === 'allow_once' ? 'success' : 'neutral';
            head.append(el('h3', item.title), badge);
            const art = cardGraphic(document, approvalCard(item), approvalState(item));
            head.append(art);
            row.append(head, el('p', item.text, 'record-text'));
            if (item.expires_at) row.append(el('p', '截止时间 ' + new Date(item.expires_at).toLocaleString(), 'muted'));
            if (pending) {
                const actions = el('div', undefined, 'button-row task-actions');
                for (const [label, choice] of [['批准一次', 'allow_once'], ['拒绝请求', 'reject']]) {
                    actions.append(button(label, async () => {
                        if (actions.inert || ui.viewSignal.aborted) return false;
                        if (!canDecide(item)) {
                            updateDeadlines();
                            return false;
                        }
                        actions.inert = true;
                        try {
                            await api('approvals/' + encodeURIComponent(item.id) + '/choices', 'POST', {
                                revision: item.revision, action_digest: item.digest, choice
                            });
                            if (!ui.viewSignal.aborted) await render();
                        } finally { actions.inert = false; }
                    }));
                }
                row.append(actions);
                pendingRows.set(item, {row, badge, actions, art});
            }
            (pending ? review : history).append(row);
        }
        const p = panel('申请保存站内笔记');
        const title = el('input');
        controlLabel('笔记标题', title, p, {maxChars: 160, required: true});
        const text = el('textarea');
        controlLabel('笔记正文', text, p, {rows: 4, maxChars: 16000, required: true});
        p.append(button('提交确认请求', async () => {
            if (!validateFields(title, text)) return false;
            await api('approvals', 'POST', {title: title.value, text: text.value});
            await render();
        }));
        p.append(el('p', '批准范围仅限保存这条站内笔记。', 'muted'));
        const notes = panel('已执行的站内笔记');
        records(notes, await api('notes'));
        const notebook = panelPair(ui, foldPanel(ui, p), notes);
        notebook.classList.add('task-sequence');
        const showApprovals = sectionNav(ui, 'approvals', [
            ['待处理', review, pendingRows.size], ['处理记录', history, approvals.length - pendingRows.size], ['站内笔记', notebook]
        ]);
        const target = approvals.find(item => item.id === ui.recordDestination);
        if (target) showApprovals(canDecide(target) ? 0 : 1);
        function updateDeadlines() {
            if (!ui.view.isConnected) return;
            clearTimeout(approvalDeadlineTimer);
            let next = Infinity;
            for (const [item, entry] of pendingRows) {
                if (canDecide(item)) {
                    next = Math.min(next, Date.parse(item.expires_at));
                } else {
                    entry.badge.textContent = '已过期';
                    entry.badge.dataset.tone = 'neutral';
                    entry.art.replaceWith(cardGraphic(document, approvalCard(item), 'expired'));
                    entry.actions.remove();
                    historyEmpty.after(entry.row);
                    pendingRows.delete(item);
                }
            }
            pendingEmpty.hidden = pendingRows.size > 0;
            historyEmpty.hidden = approvals.length > pendingRows.size;
            const counts = ui.view.querySelectorAll('.section-nav .section-count');
            if (counts.length >= 2) {
                counts[0].textContent = String(pendingRows.size);
                counts[1].textContent = String(approvals.length - pendingRows.size);
            }
            if (Number.isFinite(next)) approvalDeadlineTimer = setTimeout(updateDeadlines, Math.max(1, Math.min(2147483647, next - Date.now())));
        }
        updateDeadlines();
    } else if (route === 'pet') {
        const configs = await api('config');
        const conf = configs[0] || {
            revision: 0,
            daily_minutes: 45,
            pet_enabled: false
        };
        const [mood, voice] = await Promise.all([api('pet/state'), api('voice/status').catch(() => null)]);
        const gallery = panel('Fairy 形象与状态');
        const configuration = el('div', undefined, 'fairy-profile');
        const profile = el('div', undefined, 'overview-summary');
        const readings = facts(ui, [
            ['当前状态', mood.label],
            ['待确认', mood.signals.pending_approvals],
            ['进行中目标', mood.signals.active_goals],
            ['剩余预算', mood.signals.remaining_minutes + ' 分钟'],
        ]);
        const preview = el('div', undefined, 'fairy-preview');
        const identity = el('div', undefined, 'pet-identity');
        identity.append(character(ui, mood, true), preview);
        preview.append(readings);
        for (const reason of mood.reasons) preview.append(el('p', reason, 'muted'));
        const voiceLink = el('a', '进入语音对话', 'button button-secondary');
        voiceLink.href = '#duplex';
        preview.append(voiceLink);
        configuration.append(identity, profile);
        gallery.append(configuration);
        const p = el('section', undefined, 'profile-settings');
        p.append(el('h3', '桌宠显示设置'));
        const check = el('input');
        check.type = 'checkbox';
        check.checked = conf.pet_enabled;
        const label = el('label', undefined, 'check');
        label.append(check, el('span', '全局允许桌宠'));
        const mins = el('input');
        mins.type = 'number';
        mins.min = 0;
        mins.max = 240;
        mins.value = conf.daily_minutes;
        p.append(label);
        const skin = el('select');
        for (const [value, text] of [
                ['builtin', '原有 Fairy 形象'],
                ['live2d', 'Live2D 模型'],
                ['vrm', 'VRM 模型']
            ]) {
            const option = el('option', text);
            option.value = value;
            skin.append(option);
        }
        skin.value = conf.pet_skin || 'builtin';
        controlLabel('形象来源', skin, p, 'Live2D 和 VRM 需要提供自己的模型资源。');
        const modelUrl = el('input');
        modelUrl.type = 'url';
        modelUrl.pattern = 'https://.+';
        modelUrl.title = '请输入 HTTPS 地址。';
        modelUrl.placeholder = 'https://…';
        modelUrl.value = conf.pet_model_url || '';
        controlLabel('模型资源地址', modelUrl, p, {help: '填写 HTTPS 地址。内置形象可留空。', maxChars: 2000});
        const updateModelRequirement = () => { modelUrl.required = skin.value !== 'builtin'; };
        skin.addEventListener('change', updateModelRequirement);
        updateModelRequirement();
        const scheduling = el('details', undefined, 'record-disclosure');
        scheduling.append(el('summary', '学习队列预算'));
        controlLabel('学习队列时长上限（分钟）', mins, scheduling, {required: true, help: '设为 0 可暂停学习队列。'});
        p.append(scheduling);
        p.append(button('保存显示设置', async () => {
            if (!mins.validity.valid) scheduling.open = true;
            if (!validateFields(modelUrl, mins)) return false;
            await api('config', 'PUT', {
                revision: conf.revision,
                daily_minutes: Number(mins.value),
                pet_enabled: check.checked,
                pet_skin: skin.value,
                pet_model_url: modelUrl.value.trim(),
                mac_execute: Boolean(conf.mac_execute),
                mac_file_write: Boolean(conf.mac_file_write),
                autonomous_paid: false,
                mac_allowed_apps: conf.mac_allowed_apps || [],
                mac_allowed_paths: conf.mac_allowed_paths || [],
                autonomy_enabled: Boolean(conf.autonomy_enabled),
                autonomy_daily_minutes: conf.autonomy_daily_minutes ?? 30,
                autonomy_daily_items: conf.autonomy_daily_items ?? 10,
                autonomy_topic_enabled: Boolean(conf.autonomy_topic_enabled),
                autonomy_topics: conf.autonomy_topics || [],
                source_refresh_enabled: Boolean(conf.source_refresh_enabled),
                source_refresh_interval_hours: conf.source_refresh_interval_hours ?? 24,
                source_refresh_daily_limit: conf.source_refresh_daily_limit ?? 5,
                source_allowed_hosts: conf.source_allowed_hosts || []
            });
            await render()
        }));
        p.append(el('p', '保存后将同步显示偏好。桌宠悬浮窗口由 macOS 客户端管理。', 'muted'));
        const sound = el('section', undefined, 'profile-settings');
        sound.append(el('h3', '声音与试听'), facts(ui, [
            ['语音合成', voice?.local_tts ? (voice.tts_name || '本机可用') : '本机不可用'],
            ['语音识别', voice?.local_asr ? '本机可用' : '尚未配置'],
        ]));
        if (voice?.local_tts) {
            const audio = el('audio');
            audio.controls = true;
            audio.hidden = true;
            const player = el('div', undefined, 'voice-preview-player');
            const feedback = el('p', '', 'muted voice-preview-status');
            feedback.setAttribute('role', 'status');
            audio.setAttribute('aria-label', 'Fairy 声音试听');
            let objectUrl = '';
            const release = () => {
                audio.pause();
                if (objectUrl) {
                    audio.removeAttribute('src');
                    audio.load();
                    URL.revokeObjectURL(objectUrl);
                    objectUrl = '';
                }
            };
            releaseVoicePreview = release;
            audio.addEventListener('playing', () => { feedback.textContent = '正在播放试听。'; });
            audio.addEventListener('pause', () => {
                if (!audio.ended && objectUrl && audio.currentTime > 0) feedback.textContent = '试听已暂停。';
            });
            audio.addEventListener('ended', () => { feedback.textContent = '试听结束，可再次播放。'; });
            audio.addEventListener('error', () => { feedback.textContent = '浏览器无法读取这段音频，请重新生成。'; });
            player.append(button('生成试听', async () => {
                feedback.textContent = '正在生成试听…';
                try {
                    const response = await apiResponse('voice/speak', 'POST', {text: '你好，我是 Fairy。'});
                    const blob = await response.blob();
                    if (!sound.isConnected) return false;
                    if (sound.hidden) {
                        feedback.textContent = '';
                        return false;
                    }
                    if (!blob.size) throw Error('语音服务返回了空音频。');
                    release();
                    objectUrl = URL.createObjectURL(blob);
                    audio.src = objectUrl;
                    audio.hidden = false;
                    try {
                        await audio.play();
                    } catch (error) {
                        if (error.name !== 'NotAllowedError') throw error;
                        feedback.textContent = '试听已就绪，点击播放器中的播放键。';
                    }
                } catch (error) {
                    feedback.textContent = '试听失败：' + error.message;
                }
                return false;
            }, 'secondary'), audio);
            sound.append(player, feedback);
        }
        const wardrobe = el('section', undefined, 'profile-settings');
        wardrobe.append(el('h3', '原有装扮'), el('p', '当前衣装随形象模型显示。', 'muted'));
        const accessories = el('section', undefined, 'profile-settings');
        accessories.append(el('h3', '配饰'), el('p', '当前没有独立配置的配饰。', 'workspace-empty'));
        const groups = [['形象',p], ['声音',sound], ['衣橱',wardrobe], ['配饰',accessories]];
        profile.append(...groups.map(([, section]) => section));
        sectionNav(ui, 'pet', groups);
        const tabs = p.previousElementSibling;
        tabs.classList.add('profile-tabs');
        tabs.setAttribute('aria-label', 'Fairy 配置分区');
        const stopHiddenAudio = () => { if (sound.hidden) sound.querySelector('audio')?.pause(); };
        tabs.addEventListener('click', stopHiddenAudio);
        tabs.addEventListener('keydown', stopHiddenAudio);
    } else {
        panel(names[route] || route).append(el('p', '该模块已有设计契约，运行能力尚未实现。不会执行 Mac 动作、自动发布代码或模拟成功。'))
    }
}

for (const [title, routes] of [...navGroups, systemNavGroup]) {
    const collapsible = title !== systemNavGroup[0];
    const group = el(collapsible ? 'details' : 'div', undefined, 'nav-group');
    if (collapsible) group.open = true;
    group.setAttribute('aria-label', title);
    group.append(el(collapsible ? 'summary' : 'p', title, 'nav-group-title'));
    const target = title === systemNavGroup[0] ? $('systemNav') : $('nav');
    for (const id of routes) {
        const a = el('a');
        a.href = '#' + id;
        a.append(icon(id), el('span', names[id]));
        group.append(a);
    }
    target.append(group);
}
function pageTargets() {
    const targets = [];
    const seen = new Set();
    const selector = [
        '.section-nav > button', '.profile-tabs > button', '.flow-modes > button', '.graph-modes > button',
        '.panel h2', 'summary', '.workspace-controls input[type="search"]'
    ].join(',');
    for (const node of $('content').querySelectorAll(selector)) {
        const closed = node.closest('details:not([open])');
        if (closed && node !== closed.querySelector(':scope > summary')) continue;
        if (!node.getClientRects().length || (node.closest('summary') && node.tagName !== 'SUMMARY')) continue;
        const label = node.getAttribute('aria-label') || [...node.childNodes].filter(n => n.nodeType === Node.TEXT_NODE).map(n => n.textContent).join('').trim() || node.textContent.trim();
        if (label && !seen.has(label)) {
            seen.add(label);
            targets.push({label, node});
        }
    }
    return targets;
}

function showPageFinder(local = false) {
    const body = el('div', undefined, 'workspace-finder');
    const input = el('input');
    input.type = 'search';
    input.placeholder = local ? '查找分区、表单或记录' : '运行总览、学习中心…';
    controlLabel(local ? '本页内容' : '页面名称', input, body);
    const results = el('nav', undefined, 'finder-groups');
    results.setAttribute('aria-label', '页面列表');
    const scopes = el('div', undefined, 'finder-scopes');
    scopes.setAttribute('role','group');
    scopes.setAttribute('aria-label','查找范围');
    const updateScope = next => {
        local = next;
        [...scopes.children].forEach((item,i) => item.setAttribute('aria-pressed',String(Boolean(i) === local)));
        input.placeholder = local ? '查找本页内容' : '输入页面名称';
        const label = local ? '本页内容' : '页面名称';
        input.closest('label').querySelector('.field-label').textContent = label;
        input.setAttribute('aria-label', label);
        results.classList.toggle('page-targets',local);
        draw();
        input.focus();
    };
    for (const [i, label] of ['所有页面','本页目录'].entries()) {
        const scope = el('button', label, 'flow-choice');
        scope.type = 'button';
        scope.onclick = () => updateScope(Boolean(i));
        scopes.append(scope);
    }
    body.prepend(scopes);
    body.append(results);
    const draw = () => {
        const term = input.value.trim().toLocaleLowerCase();
        if (local) {
            results.replaceChildren();
            results.classList.add('page-targets');
            for (const {node, label} of pageTargets().filter(item => item.label.toLocaleLowerCase().includes(term))) {
                const jump = el('button', label, 'finder-result');
                jump.type = 'button';
                jump.onclick = () => {
                    closeDialog();
                    if (!node.isConnected) return;
                    if (node.tagName === 'BUTTON') node.click();
                    if (node.tagName === 'SUMMARY') node.parentElement.open = true;
                    if (node.tagName === 'H2') node.tabIndex = -1;
                    node.focus({preventScroll:true});
                    node.scrollIntoView({block:'center'});
                };
                results.append(jump);
            }
            if (!results.childElementCount) results.append(el('p', '本页没有匹配的内容。', 'workspace-empty'));
            return;
        }
        const matches = Object.entries(routeGroups).filter(([route, group]) =>
            [route, group, names[route]].some(value => value.toLocaleLowerCase().includes(term))
        );
        results.replaceChildren();
        if (!matches.length) results.append(el('p', '没有匹配的页面。', 'workspace-empty'));
        const groups = new Map();
        for (const [route, group] of matches) {
            if (!groups.has(group)) {
                const section = el('section', undefined, 'finder-group');
                section.append(el('h3', group));
                groups.set(group, section);
                results.append(section);
            }
            const destination = el('a', undefined, 'finder-result');
            destination.href = '#' + route;
            if (route === document.querySelector('main').dataset.route) destination.setAttribute('aria-current', 'page');
            destination.append(icon(route), el('strong', names[route]));
            destination.onclick = closeDialog;
            groups.get(group).append(destination);
        }
    };
    input.addEventListener('input', draw);
    body.addEventListener('keydown', event => {
        if (event.isComposing || event.keyCode === 229) return;
        const links = [...results.querySelectorAll('.finder-result')];
        if (event.target === input && event.key === 'Enter') {
            event.preventDefault();
            links[0]?.click();
        } else if (links.length && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
            event.preventDefault();
            const index = links.indexOf(document.activeElement);
            if (event.key === 'ArrowDown') links[(index + 1) % links.length].focus();
            else if (index === 0) input.focus();
            else links[index < 0 ? links.length - 1 : index - 1].focus();
        }
    });
    openDialog('工作台导航', body);
    updateScope(local);
    input.focus();
}
const finderShortcut = $('finderShortcut');
if (finderShortcut) finderShortcut.textContent = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘ K' : 'Ctrl K';
$('pageFinder').onclick = () => showPageFinder();
document.addEventListener('keydown', event => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k'
        && connected && !$('detailDialog').open) {
        event.preventDefault();
        showPageFinder();
    }
});
window.addEventListener('hashchange', () => run(render));
async function startSession() {
    const session = reminderSession;
    $('accessError').textContent = '正在读取后台状态…';
    const signal = AbortSignal.timeout(10000);
    const [capabilities, head] = await Promise.all([
        api('capabilities', 'GET', undefined, signal),
        api('events/head', 'GET', undefined, signal)
    ]);
    if (session !== reminderSession) return;
    serviceCapabilities = capabilities;
    connected = true;
    $('status').textContent = '已连接本机服务';
    access.hidden = true;
    document.body.classList.add('connected');
    document.body.classList.remove('offline');
    if (stopEvents) stopEvents();
    const initialCursor = resumeEventCursor(readPreference(eventCursorKey), head.seq || 0);
    savePreference(eventCursorKey, String(initialCursor));
    stopEvents = watchEvents(event => {
        if (!connected || session !== reminderSession) return;
        if (event.type === 'session.expired') {
            run(() => returnToLogin('登录已过期，请重新登录。'));
            return;
        }
        savePreference(eventCursorKey, String(event.seq || initialCursor));
        if (event.type === 'card.reminder_due' && event.payload?.id) {
            event.id = `reminder:${event.payload.id}:${event.payload.remind_at}`;
        }
        // Keep the selected card and filter in place when this tab or another device responds.
        const approval = ['approval.proposed','approval.resolved'].includes(event.type);
        const cardChange = ['card.created','card.updated','card.reminder_due'].includes(event.type);
        const update = (approval || cardChange) && updateCardPreview;
        if (event.payload?.id && (cardChange || (approval && (update || conversation?.updateCard)))) {
            api(approval ? 'approvals' : 'cards').then(records => {
                if (!connected || session !== reminderSession) return;
                if (!approval) scheduleReminders(records, session);
                if (event.type === 'card.reminder_due' && Array.isArray(event.payload.ids)) {
                    const ids = new Set(event.payload.ids);
                    const tasks = records.filter(item => ids.has(item.id));
                    if (update) tasks.forEach(item => update(item));
                    conversation?.updateCard?.(tasks);
                    return;
                }
                const row = records.find(item => item.id === event.payload.id);
                if (!row) return;
                const updated = approval ? approvalCard(row) : row;
                if (update) update(updated);
                conversation?.updateCard?.(updated);
            }).catch(() => {});
        }
        if (/^home\.(help_requested|request_changed|grant_revoked|task_changed)$/.test(event.type)) {
            const detail = event.type === 'home.task_changed' ? event.payload?.id : null;
            document.querySelector('#content .workspace-view')?.dispatchEvent(new CustomEvent('fairy-requests-changed', {detail}));
        }
        const meta = eventMeta(event);
        if (meta?.notify) addNotification(event, meta);
        if (update && event.payload?.id) return;
        if (conversation?.onEvent?.(event)) {
            const controller = conversation;
            clearTimeout(conversationRefresh);
            conversationRefresh = setTimeout(() => {
                if (controller === conversation) run(() => controller.refresh());
            }, 100);
        }
        if (meta?.routes.includes('memories')) {
            const label = document.querySelector('#nav a[href="#memories"] span');
            if (label) label.textContent = '记忆审阅 · 有更新';
        }
        const currentRoute = location.hash.slice(1) || 'overview';
        if (currentRoute === 'overview' && conversation?.onOverviewEvent?.(event, meta)) return;
        if (currentRoute === 'mind' && meta?.routes.includes('mind')) {
            clearTimeout(eventRefresh);
            eventRefresh = setTimeout(() => {
                if (location.hash !== '#mind') return;
                if (document.querySelector('dialog[open], .mind-language:not([hidden])')) showSyncNotice(event, meta);
                else run(renderPreservingScroll);
            }, 120);
            return;
        }
        if (meta?.routes.includes(currentRoute) && currentRoute !== 'chat') {
            clearTimeout(eventRefresh);
            // Don't invalidate the revision a person is reviewing in an open diff or confirmation.
            const reviewing = () => routeDirty
                || document.activeElement?.closest('#content input, #content textarea, #content select')
                || (currentRoute === 'evolution' && document.querySelector('dialog[open], #content .growth-dashboard details[open]'));
            if (reviewing()) {
                showSyncNotice(event, meta);
            } else {
                eventRefresh = setTimeout(() => {
                    if (reviewing()) {
                        showSyncNotice(event, meta);
                    } else {
                        run(renderPreservingScroll);
                    }
                }, 180);
            }
        }
    }, online => {
        if (!connected || session !== reminderSession) return;
        document.body.classList.toggle('offline', !online);
        $('status').textContent = online ? '已连接本机服务' : '连接中断，正在重连……'
    }, initialCursor);
    await render();
    scheduleReminders(await api('cards'), session);
}

async function sessionStatus() {
    const response = await fetch('/auth/session', {cache: 'no-store', signal: AbortSignal.timeout(10000)});
    if (!response.ok) throw Error('无法读取登录状态，请重新加载页面。');
    return response.json();
}

const accessRetry = $('accessRetry');
if (accessRetry) accessRetry.onclick = event => {
    event.preventDefault();
    location.reload();
};

function showAccessFailure(error) {
    const timeout = error.name === 'TimeoutError' || error.name === 'AbortError';
    const message = timeout ? '本机服务在 10 秒内未响应，请重新连接。' : '无法完成连接，请重新连接本机服务。';
    if (connected) {
        $('error').textContent = message;
    } else {
        $('accessError').textContent = message;
        if (accessRetry) accessRetry.hidden = false;
    }
}

function showLogin(session, message = '') {
    if (accessRetry) accessRetry.hidden = true;
    access.hidden = false;
    $('accessError').textContent = session.setup_required
        ? '请先在这台 Mac 上运行 Fairy 服务安装程序设置密码。'
        : message;
    $('login').hidden = session.setup_required;
}

async function returnToLogin(message = '') {
    clearTimeout(approvalDeadlineTimer);
    ++reminderSession;
    mindBrowsing = {};
    takeMindDestination(null);
    for (const timer of reminderTimers.values()) clearTimeout(timer);
    reminderTimers.clear();
    connected = false;
    stopEvents?.();
    stopEvents = null;
    duplex?.dispose();
    duplex = null;
    conversation?.dispose();
    conversation = null;
    clearTimeout(eventRefresh);
    clearTimeout(conversationRefresh);
    clearConversationDraft();
    disposeView();
    $('detailDialog').close();
    $('dialogTitle').textContent = '';
    $('dialogBody').replaceChildren();
    $('toastRegion').replaceChildren();
    $('error').textContent = '';
    $('content').replaceChildren();
    document.body.classList.remove('connected', 'offline');
    access.hidden = false;
    $('login').hidden = true;
    $('accessError').textContent = '正在检查本机服务…';
    try {
        showLogin(await sessionStatus(), message);
        if (!$('login').hidden) $('password').focus();
    } catch (error) {
        showAccessFailure(error);
    }
}

$('login').onsubmit = async event => {
    event.preventDefault();
    const submit = $('signIn');
    submit.disabled = true;
    $('accessError').textContent = '';
    try {
        const response = await fetch('/auth/login', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({password: $('password').value}),
        });
        if (!response.ok) {
            const messages = {401: '密码有误。', 429: '尝试次数过多，请等待一分钟。'};
            throw Error(messages[response.status] || '登录失败，请检查本机服务。');
        }
        $('login').reset();
        try {
            await startSession();
        } catch (error) {
            showAccessFailure(error);
        }
    } catch (error) {
        $('password').value = '';
        $('accessError').textContent = error.message;
    } finally {
        submit.disabled = false;
    }
};

$('logout').onclick = () => run(async () => {
    const response = await fetch('/auth/logout', {method: 'POST'});
    if (!response.ok) throw Error('退出失败，请重试。');
    await returnToLogin();
});

(async () => {
    $('accessError').textContent = '正在检查本机服务…';
    if (accessRetry) accessRetry.hidden = true;
    try {
        const session = await sessionStatus();
        if (session.authenticated) await startSession();
        else showLogin(session);
    } catch (error) {
        showAccessFailure(error);
    }
})();
saveNotifications();

window.addEventListener('beforeunload', () => {
    stopEvents?.();
    duplex?.dispose();
    conversation?.dispose();
    disposeView();
});

$('content').addEventListener('input', () => {
    routeDirty = true;
});
$('content').addEventListener('change', () => {
    routeDirty = true;
});
$('syncRefresh').onclick = () => run(renderPreservingScroll);
$('notificationButton').onclick = () => {
    showNotificationCenter();
};

const detailDialog = $('detailDialog');
const confirming = () => detailDialog.dataset.variant === 'confirm' && Boolean(detailDialog.querySelector('[aria-busy="true"]'));
detailDialog.addEventListener('cancel', event => {
    if (confirming()) event.preventDefault();
});
detailDialog.addEventListener('click', event => {
    if (event.target.closest('[data-close-dialog]') && !confirming()) {
        detailDialog.close();
    } else if (event.target === detailDialog && detailDialog.dataset.backdropDismiss !== 'false') {
        detailDialog.close();
    }
});

const sidebarResizer = $('sidebarResizer');
const sidebarMinimum = 208;
const sidebarMaximum = 360;
const defaultSidebarWidth = 228;
let sidebarWidth = Math.min(
    sidebarMaximum,
    Math.max(
        sidebarMinimum,
        Number(readPreference('fairy.sidebar-width') || defaultSidebarWidth)
    )
);
const setSidebarWidth = (value, persist = false) => {
    sidebarWidth = Math.round(Math.min(sidebarMaximum, Math.max(sidebarMinimum, value)));
    document.documentElement.style.setProperty('--sidebar-width', sidebarWidth + 'px');
    sidebarResizer.setAttribute('aria-valuemin', String(sidebarMinimum));
    sidebarResizer.setAttribute('aria-valuemax', String(sidebarMaximum));
    sidebarResizer.setAttribute('aria-valuenow', String(sidebarWidth));
    if (persist) savePreference('fairy.sidebar-width', String(sidebarWidth));
};
setSidebarWidth(sidebarWidth);
sidebarResizer.addEventListener('pointerdown', event => {
    if (matchMedia('(max-width: 780px)').matches) return;
    const startX = event.clientX;
    const startWidth = sidebarWidth;
    sidebarResizer.setPointerCapture(event.pointerId);
    document.body.classList.add('resizing-sidebar');
    const move = moveEvent => setSidebarWidth(startWidth + moveEvent.clientX - startX);
    const stop = () => {
        document.body.classList.remove('resizing-sidebar');
        sidebarResizer.removeEventListener('pointermove', move);
        sidebarResizer.removeEventListener('pointerup', stop);
        sidebarResizer.removeEventListener('pointercancel', stop);
        setSidebarWidth(sidebarWidth, true);
    };
    sidebarResizer.addEventListener('pointermove', move);
    sidebarResizer.addEventListener('pointerup', stop);
    sidebarResizer.addEventListener('pointercancel', stop);
});
sidebarResizer.addEventListener('dblclick', () => setSidebarWidth(defaultSidebarWidth, true));
sidebarResizer.addEventListener('keydown', event => {
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
        event.preventDefault();
        setSidebarWidth(
            sidebarWidth + (event.key === 'ArrowRight' ? 16 : -16),
            true
        );
    } else if (event.key === 'Home') {
        event.preventDefault();
        setSidebarWidth(sidebarMinimum, true);
    } else if (event.key === 'End') {
        event.preventDefault();
        setSidebarWidth(sidebarMaximum, true);
    } else if (event.key === 'Escape') {
        event.preventDefault();
        setSidebarWidth(defaultSidebarWidth, true);
    }
});

if ('serviceWorker' in navigator && (location.protocol === 'https:' || ['127.0.0.1', 'localhost'].includes(location.hostname))) {
    navigator.serviceWorker.register('/service-worker.js').catch(() => {
        // The management console remains usable when a browser disables PWA workers.
    });
}
