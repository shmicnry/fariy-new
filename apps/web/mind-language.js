const endpoint = 'cognition/language';
const scopes = {general:'通用词', place:'地名', book:'书名', app:'应用', person:'人名', project:'项目'};

function supported(data) {
    const count = n => Number.isSafeInteger(n) && n >= 0;
    const text = s => typeof s === 'string' && s.trim().length > 0;
    return typeof data?.enabled === 'boolean' && count(data.revision) && count(data.samples)
        && (data.continuations === undefined || count(data.continuations))
        && count(data.pause_ms) && count(data.endpoint_ms)
        && Number.isFinite(data.syllables_per_second) && data.syllables_per_second >= 0
        && Array.isArray(data.corrections) && data.corrections.every(item =>
            text(item?.id) && text(item.heard) && text(item.correct) && Object.hasOwn(scopes, item.domain)
            && (item.usage === undefined || ['speech','alias'].includes(item.usage))
            && ['active','pending'].includes(item.status) && count(item.confirmations)
            && text(item.updated_at) && Number.isFinite(Date.parse(item.updated_at)));
}

export function languageSection(ui, snapshot) {
    // Awareness is projected exclusively for the owner by cognition/snapshot.
    if (!snapshot.awareness || snapshot.embodiment?.state !== '运行中' || ui.viewSignal.aborted) return;
    const panel = ui.el('section', undefined, 'mind-language');
    const doc = panel.ownerDocument;
    panel.hidden = true;
    ui.view.append(panel);
    let visit;
    function stop() {
        visit?.abort();
        visit = undefined;
        panel.replaceChildren();
    }
    function sync() {
        if (panel.hidden || doc.hidden || ui.viewSignal.aborted || !panel.isConnected) return stop();
        if (!visit) {
            visit = new AbortController();
            showLanguage(ui, panel, visit.signal);
        }
    }
    const observer = new doc.defaultView.MutationObserver(sync);
    observer.observe(panel, {attributes:true, attributeFilter:['hidden']});
    doc.addEventListener('visibilitychange', sync, {signal:ui.viewSignal});
    ui.viewSignal.addEventListener('abort', () => { observer.disconnect(); stop(); }, {once:true});
    return ['语言与理解', panel];
}

function showLanguage(ui, panel, signal) {
    const {el, button, api} = ui;
    const notice = el('p', '正在读取语言偏好…', 'language-notice');
    notice.setAttribute('role', 'status');
    const body = el('div', undefined, 'language-body');
    panel.append(notice, body);
    const active = () => !signal.aborted && panel.isConnected && !panel.hidden && !panel.ownerDocument.hidden;
    const denied = error => /^(401|403)\b/.test(error?.message);
    let generation = 0;
    function unavailable(error) {
        generation++;
        notice.textContent = denied(error) ? '仅主人可以查看，请重新登录。'
            : !error || /^404\b/.test(error.message) ? '当前服务版本暂不支持语言与理解，请更新 Fairy 服务。'
            : '暂时无法核对语言偏好，请检查连接后重新读取。';
        body.replaceChildren(button('重新读取', read, 'secondary'));
    }
    async function read(message = '') {
        if (!active() || body.inert) return false;
        generation++;
        body.replaceChildren();
        body.inert = true;
        notice.textContent = '正在读取语言偏好…';
        try {
            const data = await api(endpoint, 'GET', undefined, signal);
            if (active()) render(data, message);
        } catch (error) {
            if (active()) unavailable(error);
        } finally {
            body.inert = false;
        }
        return false;
    }
    function render(data, message) {
        if (!supported(data)) return unavailable();
        const {enabled, revision} = data;
        const version = ++generation;
        notice.textContent = message;
        async function change(action, details = {}) {
            // Feedback lives in this panel. Dismiss the confirmation even on a conflict.
            if (!active() || version !== generation || body.inert) return false;
            if (['confirm', 'forget', 'reset_rhythm', 'teach'].includes(action)) ui.closeDialog();
            body.inert = true;
            notice.textContent = '正在保存…';
            try {
                const next = await api(endpoint, 'POST', {action, revision, ...details}, signal);
                if (active()) render(next, '已更新语言偏好。');
            } catch (error) {
                if (!active()) return false;
                if (denied(error)) unavailable(error);
                else if (/^422\b/.test(error.message)) {
                    notice.textContent = '请检查词对，只填写简短词语，避开电话、密码、指令和整句。';
                } else {
                    // Even a lost response may mean the write succeeded. Never replay it.
                    body.inert = false;
                    await read(/language_profile_full/.test(error.message) ? '词对已满，请先忘记不再使用的词对。'
                        : /^(404|409)\b/.test(error.message)
                        ? '记录已变化，请核对最新内容后再操作。'
                        : '未收到保存确认，请核对最新内容。没有自动重试。');
                }
            } finally {
                body.inert = false;
            }
            return false;
        }
        body.replaceChildren(rhythm(ui, data, change, read));
        if (enabled) body.append(teach(ui, change, notice));
        body.append(words(ui, data, change));
    }
    void read();
}

function rhythm(ui, data, change, read) {
    const {el, button, confirmButton} = ui;
    const {enabled, samples, syllables_per_second, pause_ms, endpoint_ms} = data;
    const section = el('section', undefined, 'panel language-rhythm');
    const head = el('div', undefined, 'awareness-heading');
    const title = el('h2', '说话节奏');
    title.append(el('span', enabled ? '学习中' : '已暂停', enabled ? 'mind-state' : 'mind-state attention'));
    const actions = el('div', undefined, 'action-strip');
    actions.append(button('刷新', read, 'secondary'), button(enabled ? '暂停学习' : '恢复学习',
        () => change(enabled ? 'disable' : 'enable'), enabled ? 'secondary' : 'primary'));
    head.append(title, actions);
    const metrics = el('dl', undefined, 'language-metrics');
    for (const [label, value] of [
        ['语音样本', samples + ' 次'], ['平均语速', samples ? syllables_per_second.toFixed(1) + ' 音节/秒' : '—'],
        ['句中停顿', samples ? pause_ms + ' 毫秒' : '—'], ['句末等待', endpoint_ms + ' 毫秒']
    ]) {
        const group = el('div');
        group.append(el('dt', label), el('dd', value));
        metrics.append(group);
    }
    const note = el('div', undefined, 'awareness-heading');
    note.append(el('p', !enabled ? '已暂停学习和使用，原有词对与统计仍保留。'
        : samples ? 'Fairy 根据你说话时的停顿调整等待时间。这里只保存汇总统计，不保留录音。'
        : '通话后会逐步积累节奏统计，这里不保留录音。'));
    if (data.continuations !== undefined) note.append(el('p', '可能提前断句 · ' + data.continuations + ' 次', 'muted'));
    if (samples || data.continuations) note.append(confirmButton('清空节奏', '清空说话节奏？',
        '语速和停顿统计将清空，句末等待恢复默认值。已添加的词对会保留。', () => change('reset_rhythm')));
    section.append(head, metrics, note);
    return section;
}

function teach(ui, change, notice) {
    const {el, controlLabel, button} = ui;
    const section = el('section', undefined, 'panel language-teach');
    const fields = el('div', undefined, 'language-fields');
    function input(label, hint) {
        const field = el('input');
        field.autocomplete = 'off';
        field.spellcheck = false;
        field.setAttribute('autocorrect', 'off');
        field.setAttribute('autocapitalize', 'none');
        field.placeholder = hint;
        controlLabel(label, field, fields, {required:true});
        return field;
    }
    const heard = input('听成了', '例如 沙海经'), correct = input('实际是', '例如 山海经');
    const domain = el('select');
    for (const [value, label] of Object.entries(scopes)) {
        const option = el('option', label);
        option.value = value;
        domain.append(option);
    }
    controlLabel('适用范围', domain, fields);
    const word = field => field.value.normalize('NFKC').trim();
    const valid = s => s.length <= 24 && /^[\u3400-\u9fffA-Za-z0-9]+(?:[ ·-][\u3400-\u9fffA-Za-z0-9]+)*$/u.test(s)
        && /[\u3400-\u9fffA-Za-z]/u.test(s) && s.replace(/\D/g, '').length <= 4
        && !/密码|口令|验证码|密钥|令牌|身份证|银行卡|password|passcode|secret|token|apikey/i.test(s.replace(/[ ·-]/g, ''));
    fields.append(button('添加纠正', () => {
        const from = word(heard), to = word(correct);
        if (!valid(from) || !valid(to) || from.toLowerCase() === to.toLowerCase() || !Object.hasOwn(scopes, domain.value)) {
            notice.textContent = '请输入两个不同的简短词语，每个最多 24 个字。请避开密码、号码和特殊符号。';
            (!valid(from) ? heard : correct).focus();
            return false;
        }
        return change('teach', {heard:from, correct:to, domain:domain.value});
    }));
    section.append(el('h2', '教 Fairy 听懂一个词'), fields,
        el('p', '手动添加的别名用于语音和文字。请勿输入密码或电话。词对不会授权操作。'));
    return section;
}

function words(ui, data, change) {
    const {el, confirmButton} = ui;
    const section = el('section', undefined, 'panel language-words');
    section.append(el('h2', '我的词对'));
    if (!data.corrections.length) section.append(el('p', '还没有词对。下次听错时，可以在这里纠正。'));
    for (const pending of [true, false]) {
        const items = data.corrections.filter(item => (item.status === 'pending') === pending);
        if (!items.length) continue;
        const header = el('h3', (pending ? '待确认' : data.enabled ? '使用中' : '已保存') + ' · ' + items.length);
        if (pending) header.append(el('small', '请逐条核对，新候选保留 24 小时。'));
        const list = el('ul');
        for (const {id, heard, correct, domain, updated_at, confirmations, usage} of items) {
            const row = el('li');
            const pair = el('div', undefined, 'language-pair');
            pair.append(el('span', scopes[domain], pending ? 'mind-state attention' : 'mind-state'),
                el('span', heard), el('span', '→'), el('strong', correct));
            const scope = usage === 'speech' ? '仅语音' : usage === 'alias' ? '语音和文字' : '';
            if (scope) pair.append(el('small', scope));
            if (pending && confirmations) pair.append(el('small', '原词对'));
            const date = new Date(updated_at).toLocaleString('zh-CN', {dateStyle:'medium', timeStyle:'short'});
            const actions = el('div', undefined, 'action-strip');
            if (usage === 'speech' && data.enabled && !pending) actions.append(confirmButton('用于文字',
                '扩展为长期别名？', '也用于手打文字中的匹配。敏感词仍需单独确认。',
                () => change('teach', {heard, correct, domain}), 'primary'));
            if (pending && data.enabled) actions.append(confirmButton('确认使用', '确认使用这个词对？',
                (scope ? scope + ' · ' : '') + '在「' + scopes[domain] + '」范围内使用。若有冲突，只保留确认的这一条。',
                () => change('confirm', {id}), 'primary'));
            actions.append(confirmButton(pending ? '丢弃' : '忘记', pending ? '丢弃这个候选词对？' : '忘记这个词对？',
                '这条纠正会被删除，其他词对和说话节奏不受影响。', () => change('forget', {id})));
            row.append(pair, el('small', date + (confirmations ? ' · 已确认 ' + confirmations + ' 次' : '')), actions);
            list.append(row);
        }
        section.append(header, list);
    }
    return section;
}
