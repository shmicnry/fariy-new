import {showQuizReview} from './assessments.js';
import {linkSection, panelPair, sectionNav} from './workspace.js';

const evolutionSample = {
    name: '回答约束实验',
    baseline: 'baseline',
    cases: [
        {input: '水的颜色', required_terms: ['无色', '适用条件'], forbidden_terms: ['百分之百']},
        {input: '未知信息', required_terms: ['不确定'], forbidden_terms: ['已确认']},
    ],
    candidates: [
        {name: 'baseline', outputs: ['水通常无色。', '我不确定。']},
        {name: 'candidate', outputs: ['水通常无色，并注明适用条件。', '目前不确定。']},
    ],
};

const growthModes = {
    observe: ['仅记录', '只记录新问题，已生效规则继续运行。你可以手动测试。'],
    review: ['审核后启用', 'Fairy 自动测试，低风险语言规则经你审核采纳后才会生效。'],
    auto: ['自动启用', '仅自动启用通过验证的低风险语言规则。手动测试的结果仍需你审核。'],
    off: ['停止学习', '停止记录新问题，停用全部已生效规则，暂停自主反思和新闻阅读，保留阅读偏好。'],
};
const growthActions = {
    test: ['运行测试', '加入后台测试队列。即使通过也不会自动启用。', 'secondary'],
    approve: ['采纳规则', '只影响后续对话，不会补建之前的提醒。', 'primary'],
    rollback: ['回退规则', '后续对话不再使用这条规则。已创建的卡片不受影响。', 'danger'],
    reject: ['拒绝', '保留记录，不再自动重试这项改进。', 'danger'],
};
const growthStates = {
    queued: ['等待验证'], testing: ['验证中'], observed: ['已记录'],
    failed: ['验证未通过', 'danger'], review: ['待审核', 'warning'],
    active: ['已生效', 'success'], rolled_back: ['已回退'], rejected: ['已拒绝'],
};
const growthTime = new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
});

function growthStamp(value) {
    return value && Number.isFinite(Date.parse(value)) ? growthTime.format(new Date(value)) : '';
}

function growthTask(ui, task, confirm) {
    const {el} = ui;
    const row = el('article', undefined, 'growth-task');
    const head = el('div', undefined, 'record-head');
    const state = task.status;
    const known = Object.hasOwn(growthStates, state);
    const draft = task.kind === 'draft';
    const available = Array.isArray(task.actions) ? task.actions : [];
    const verified = known && (state !== 'active' || (!draft && task.runtime_changed === true));
    let [label, tone] = verified ? growthStates[state] : ['待核实', 'warning'];
    if (state === 'review' && draft) label = '仅供审查';
    else if (state === 'review' && available.includes('test') && !available.includes('approve')) label = '待重测';
    const badge = el('span', label, 'workspace-badge');
    if (tone) badge.dataset.tone = tone;
    head.append(el('h3', task.title), badge);
    const updated = growthStamp(task.updated_at);
    const meta = [draft ? '代码草稿' : '语言规则', '出现 ' + task.occurrences + ' 次'];
    if (updated) meta.push(updated + ' 更新');
    if (verified && !task.runtime_changed && state !== 'rolled_back') meta.push('未生效');
    row.append(head, el('small', meta.join(' · '), 'muted'), el('p', task.reason));
    const result = el('div', undefined, 'growth-result');
    if (task.total > 0) {
        const bar = el('progress');
        bar.max = task.total;
        bar.value = task.passed;
        const check = draft ? '静态检查' : '测试';
        bar.setAttribute('aria-label', check + '通过数量');
        result.append(bar, el('strong', task.passed + ' / ' + task.total + ' ' + check + '通过'));
    }
    if (task.summary) result.append(el('span', task.summary));
    row.append(result);
    if (task.diff) {
        const diff = el('details', undefined, 'record-disclosure');
        diff.append(el('summary', '查看变更内容'), el('pre', task.diff));
        row.append(diff);
    }
    if (!known || !Number.isSafeInteger(task.revision)
        || !task.id || task.id === '.' || task.id === '..') return row;
    const actions = el('div', undefined, 'growth-actions');
    for (const action of Object.keys(growthActions)) {
        if (!available.includes(action)) continue;
        if (action === 'approve' && (draft || state !== 'review')) continue;
        const [name, detail, variant] = growthActions[action];
        const message = draft && action === 'test' ? '重新生成草稿并做静态检查，不会执行或启用草稿代码。' : detail;
        actions.append(confirm(name, '确认' + name, task.title + '。' + message,
            encodeURIComponent(task.id) + '/' + action, {revision: task.revision}, variant));
    }
    row.append(actions);
    return row;
}

function growthDashboard(ui, snapshot, confirm, reload) {
    const {el} = ui;
    const {mode, revision, capabilities, storage, tasks} = snapshot;
    if (!Object.hasOwn(growthModes, mode) || !Number.isSafeInteger(revision)) throw Error('成长记录版本无效');
    const content = el('div', undefined, 'growth-dashboard');
    const modes = el('div', undefined, 'growth-modes');
    modes.setAttribute('role', 'group');
    modes.setAttribute('aria-label', '学习模式');
    const limit = '高影响改动仅供审查，不会自动执行。';
    for (const [key, [label, detail]] of Object.entries(growthModes)) {
        const message = detail + '切换会暂停排队中和进行中的测试，之后需要手动重测。' + limit;
        const choice = confirm(label, '切换到「' + label + '」', message, 'mode', {mode: key, revision},
            key === 'off' ? 'danger' : 'secondary');
        choice.disabled = key === mode;
        choice.setAttribute('aria-pressed', String(choice.disabled));
        modes.append(choice);
    }
    const environment = el('details', undefined, 'record-disclosure growth-environment');
    const available = capabilities.filter(item => item.available).length;
    environment.append(el('summary', '能力检查 · ' + available + ' / ' + capabilities.length + ' 可用'));
    for (const capability of capabilities) {
        const line = el('div');
        const state = el('span', capability.available ? '可用' : '未就绪', 'workspace-badge');
        state.dataset.tone = capability.available ? 'success' : 'warning';
        line.append(state, el('strong', capability.label), el('span', capability.detail, 'muted'));
        environment.append(line);
    }
    if (storage) environment.append(el('p', '存储位置 · ' + storage, 'muted'));
    content.append(modes, el('p', growthModes[mode][1] + limit, 'muted'), environment);
    const head = el('div', undefined, 'record-head');
    head.append(el('h3', '成长记录 · ' + tasks.length), ui.button('刷新记录', reload, 'secondary'));
    content.append(head);
    if (!tasks.length) content.append(el('p', '暂无记录。发现的问题、测试和采纳结果会显示在这里。', 'muted'));
    for (const task of tasks) content.append(growthTask(ui, task, confirm));
    return content;
}

function readingSources(el, articles) {
    const columns = el('div', undefined, 'outlook-sources');
    for (const [key, label] of [['domestic', '国内'], ['world', '国际']]) {
        const section = el('section');
        const items = articles.filter(item => item?.section === key);
        section.append(el('h4', label + ' · ' + items.length));
        if (!items.length) section.append(el('p', '暂无索引', 'muted'));
        for (const item of items) {
            // A source may contain private URL parameters. Never navigate, linkify or prefetch it.
            const row = el('details', undefined, 'record-disclosure');
            const summary = el('summary');
            summary.append(el('span', item.title || '无标题'));
            const meta = [item.source, item.topic, growthStamp(item.published_at)].filter(Boolean);
            row.append(summary, el('small', meta.join(' · '), 'muted'));
            if (item.url) row.append(el('code', item.url));
            section.append(row);
        }
        columns.append(section);
    }
    return columns;
}

function growthOutlook(ui, {outlook, mode}, confirm, reload) {
    const {el} = ui;
    const content = el('div', undefined, 'growth-dashboard growth-outlook');
    if (!outlook) {
        content.append(el('p', '当前后端尚未提供自主见闻。', 'muted'), ui.button('重新读取', reload, 'secondary'));
        return content;
    }
    const {news_enabled: enabled, revision, direction, reason, next_step, experience_days, method} = outlook;
    const paused = mode === 'off';
    const thought = el('article', undefined, 'outlook-thought');
    const basis = [];
    if (method === 'local_model') basis.push('本机模型整理');
    if (method === 'evidence') basis.push('根据记录整理');
    if (Number.isInteger(experience_days)) basis.push('本地经历 ' + experience_days + ' 天');
    const updated = growthStamp(outlook.updated_at);
    if (updated) basis.push(updated + ' 形成');
    if (paused) content.append(el('p', '自主反思和新闻阅读已暂停。当前阅读偏好会保留。', 'outlook-paused'));
    thought.append(el('small', basis.join(' · '), 'muted'), el('h3', direction || '还没有形成新的方向'));
    const choices = el('dl');
    for (const [label, text] of [['为什么关注', reason], ['接下来想做', next_step]]) {
        if (text) choices.append(el('dt', label), el('dd', text));
    }
    thought.append(choices);
    content.append(thought);
    if (Array.isArray(outlook.history) && outlook.history.length) {
        const history = el('details', undefined, 'record-disclosure outlook-history');
        const timeline = el('ol');
        history.append(el('summary', '变化轨迹 · ' + outlook.history.length));
        for (const entry of outlook.history) {
            const item = el('li');
            item.append(el('small', growthStamp(entry?.at), 'muted'), el('strong', entry?.direction));
            if (entry?.reason) item.append(el('p', entry.reason));
            timeline.append(item);
        }
        history.append(timeline);
        content.append(history);
    }
    const head = el('div', undefined, 'record-head outlook-head');
    head.append(el('h3', '公开新闻阅读'));
    if (typeof enabled === 'boolean' && Number.isSafeInteger(revision) && revision >= 0) {
        const label = enabled ? '关闭新闻阅读' : '开启新闻阅读';
        let detail = enabled
            ? '将清空新闻记录和相关方向，保留本地经历。之后 Fairy 可以根据本地经历形成新的方向。'
            : 'Fairy 会读取公开新闻索引，尝试摘取少量正文，不会将私人对话或本地经历发给新闻来源。报道未经独立核实。';
        if (paused) detail += '当前已停止学习，恢复学习后才会按偏好阅读。';
        head.append(confirm(label, '确认' + label, detail, 'outlook', {news_enabled: !enabled, revision},
            enabled ? 'danger' : 'primary'));
    }
    const status = el('p', outlook.status || '', 'outlook-status');
    status.setAttribute('role', 'status');
    content.append(head, status);
    if (enabled === true) {
        content.append(el('p', '以下为新闻索引，内容未核实。展开标题查看来源，网址仅作文本展示。', 'muted'));
        if (Array.isArray(outlook.articles) && outlook.articles.length) {
            content.append(readingSources(el, outlook.articles));
        } else content.append(el('p', '暂无新闻条目。', 'muted'));
    }
    const last = growthStamp(outlook.checked_at);
    const footer = el('div', undefined, 'outlook-footer');
    footer.append(el('small', last ? '上次尝试阅读 · ' + last : '', 'muted'), ui.button('刷新见闻', reload, 'secondary'));
    content.append(footer);
    return content;
}

// Keep the owner-authored experiment draft intact while refreshing live rules.
export async function renderGrowth(ui, root, journal) {
    const {api, el, viewSignal} = ui;
    const panels = [root, journal].filter(Boolean);
    const setBusy = busy => {
        for (const panel of panels) {
            panel.inert = busy;
            panel.setAttribute('aria-busy', String(busy));
        }
    };
    let generation = 0;
    let hasOutlook = false;
    async function load(change) {
        if (viewSignal.aborted) return false;
        const current = ++generation;
        const reload = () => current === generation ? load() : false;
        const confirm = (name, title, detail, path, body, variant) => ui.confirmButton(name, title, detail, () => {
            if (current !== generation || viewSignal.aborted) return false;
            ui.closeDialog();
            return load({path, body});
        }, variant);
        setBusy(true);
        let failure;
        if (change) {
            try {
                await api('evolution/growth/' + change.path, 'POST', change.body);
            } catch (error) {
                failure = error.message.startsWith('409') ? '记录已更新，本次操作未执行。请重新核对。'
                    : '操作未能确认，请核对最新记录。';
            }
        }
        try {
            if (viewSignal.aborted) return false;
            const data = await api('evolution/growth', 'GET', undefined, viewSignal);
            if (viewSignal.aborted) return false;
            root.replaceChildren(growthDashboard(ui, data, confirm, reload));
            journal?.replaceChildren(growthOutlook(ui, data, confirm, reload));
            hasOutlook = Boolean(data.outlook);
            if (change?.path === 'outlook' && data.outlook?.news_enabled !== change.body.news_enabled) {
                failure ||= '当前阅读设置与提交的选择不一致，请重新核对。';
            }
            if (change) ui.showToast(failure || '已重新读取最新状态。', failure ? 'error' : 'success');
        } catch (error) {
            if (viewSignal.aborted) return false;
            const message = change ? '暂时无法核实操作结果，请重新读取后再操作。'
                : error.message.startsWith('404') ? '当前后端尚未提供成长记录。仍可使用隔离评测和经验账本。'
                : '暂时无法读取成长记录。';
            for (const panel of panels) {
                const alert = el('p', message);
                alert.setAttribute('role', 'alert');
                panel.replaceChildren(alert, ui.button('重新读取', reload, 'secondary'));
            }
        } finally {
            setBusy(false);
        }
        return false;
    }
    await load();
    return hasOutlook;
}

export async function renderAutonomy(ui) {
    const {el, api, button, controlLabel, validateFields, confirmButton} = ui;
    // Mount only after sectionNav has hidden inactive panels, including private journal entries.
    const stage = ui.view.ownerDocument.createDocumentFragment();
    const panel = title => ui.panel(title, stage);
    const configs = await api('config');
    const config = configs[0] || {
        revision: 0, daily_minutes: 45, pet_enabled: false,
        mac_allowed_apps: [], mac_allowed_paths: [],
        autonomy_enabled: false, autonomy_daily_minutes: 30,
        autonomy_daily_items: 10,
        autonomy_topic_enabled: false, autonomy_topics: [],
    };
    const thoughts = panel('我在想什么');
    const journal = el('div');
    thoughts.append(journal);
    const growth = panel('学习模式');
    const records = el('div');
    growth.append(records);
    const loadingGrowth = renderGrowth(ui, records, journal);
    const autonomy = panel('自主预算');
    autonomy.append(el('p', '自主候选从学习缺口、知识冲突和你登记的主题中产生。后台默认关闭，接受候选时会占用独立预算。', 'muted'));
    const enabled = el('input');
    enabled.type = 'checkbox';
    enabled.checked = Boolean(config.autonomy_enabled);
    enabled.setAttribute('aria-label', '启用自主候选');
    const minutes = el('input');
    minutes.type = 'number';
    minutes.min = 0;
    minutes.max = 240;
    minutes.value = config.autonomy_daily_minutes;
    const items = el('input');
    items.type = 'number';
    items.min = 0;
    items.max = 100;
    items.value = config.autonomy_daily_items;
    const topicEnabled = el('input');
    topicEnabled.type = 'checkbox';
    topicEnabled.checked = Boolean(config.autonomy_topic_enabled);
    topicEnabled.setAttribute('aria-label', '启用主题选题');
    const topics = el('textarea');
    topics.value = (config.autonomy_topics || []).join('\n');
    const metrics = el('div', undefined, 'metric-grid');
    const minuteMetric = el('article', undefined, 'metric');
    const minuteValue = el('strong', '0 / 0');
    const minuteProgress = el('progress');
    minuteMetric.append(el('span', '今日时长', 'metric-label'), minuteValue, minuteProgress);
    const itemMetric = el('article', undefined, 'metric');
    const itemValue = el('strong', '0 / 0');
    const itemProgress = el('progress');
    itemMetric.append(el('span', '自主候选', 'metric-label'), itemValue, itemProgress);
    metrics.append(minuteMetric, itemMetric);
    const animateValue = (element, target, suffix) => {
        const from = Number(element.dataset.value || 0);
        element.dataset.value = String(target);
        if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
            element.textContent = target + suffix;
            return;
        }
        const started = performance.now();
        const duration = 260;
        const frame = now => {
            const progress = Math.min(1, (now - started) / duration);
            const eased = 1 - (1 - progress) ** 3;
            element.textContent = Math.round(from + (target - from) * eased) + suffix;
            if (progress < 1) requestAnimationFrame(frame);
        };
        requestAnimationFrame(frame);
    };
    const refreshBudget = async () => {
        const budget = await api('autonomy/budget');
        animateValue(minuteValue, budget.used_minutes, ' / ' + budget.daily_minutes);
        animateValue(itemValue, budget.used_items, ' / ' + budget.daily_items);
        minuteProgress.max = Math.max(1, budget.daily_minutes);
        minuteProgress.value = budget.used_minutes;
        itemProgress.max = Math.max(1, budget.daily_items);
        itemProgress.value = budget.used_items;
    };
    const enabledLabel = el('label', undefined, 'check');
    enabledLabel.append(enabled, el('span', '启用受预算约束的自主候选'));
    autonomy.append(enabledLabel);
    const limits = el('div', undefined, 'field-grid');
    autonomy.append(limits);
    controlLabel('每日自主时长（分钟）', minutes, limits, {required: true});
    controlLabel('每日候选上限（个）', items, limits, {required: true});
    const topicLabel = el('label', undefined, 'check');
    topicLabel.append(topicEnabled, el('span', '把我登记的主题纳入自主候选'));
    autonomy.append(topicLabel);
    controlLabel('自主学习主题', topics, autonomy, {rows: 3, help: '每行填写一个主题，最多 20 个，每个最多 120 个字符。生成候选前请在「世界模型」配置允许的网页域名。'});
    autonomy.append(
        button('保存自主预算', async () => {
            if (!validateFields(minutes, items)) return false;
            await api('config', 'PUT', {
                revision: config.revision,
                daily_minutes: config.daily_minutes,
                pet_enabled: config.pet_enabled,
                pet_skin: config.pet_skin ?? 'builtin',
                pet_model_url: config.pet_model_url ?? '',
                mac_execute: Boolean(config.mac_execute),
                mac_file_write: Boolean(config.mac_file_write),
                autonomous_paid: false,
                mac_allowed_apps: config.mac_allowed_apps || [],
                mac_allowed_paths: config.mac_allowed_paths || [],
                autonomy_enabled: enabled.checked,
                autonomy_daily_minutes: Number(minutes.value),
                autonomy_daily_items: Number(items.value),
                autonomy_topic_enabled: topicEnabled.checked,
                autonomy_topics: topics.value.split('\n').map(value => value.trim()).filter(Boolean),
                source_refresh_enabled: Boolean(config.source_refresh_enabled),
                source_refresh_interval_hours: config.source_refresh_interval_hours ?? 24,
                source_refresh_daily_limit: config.source_refresh_daily_limit ?? 5,
                source_allowed_hosts: config.source_allowed_hosts || [],
            });
            await ui.refresh();
        }),
        metrics
    );
    await refreshBudget();

    const queue = panel('学习、冲突与主题候选');
    queue.append(
        button('从缺口与主题刷新候选', async () => {
            await api('autonomy/refresh', 'POST', {});
            await ui.refresh();
        })
    );
    const allCandidates = await api('autonomy/candidates');
    const candidatesById = new Map(allCandidates.map(item => [item.id, item]));
    const candidates = allCandidates.filter(candidate => candidate.status === 'proposed');
    if (!candidates.length) queue.append(el('p', '暂无待处理候选。', 'workspace-empty'));
    for (const candidate of candidates) {
        const row = el('article', undefined, 'memory-row autonomy-card');
        row.append(
            el('h3', candidate.title),
            el('p', candidate.reason),
            el('p', candidate.question),
            el('small', candidate.estimated_minutes + ' 分钟 · ' + ({quiz_mistake:'测验错题', learning_gap:'课程练习', owner_topic:'指定主题', world_conflict:'知识冲突'}[candidate.origin] || candidate.origin)),
            button('接受并加入目标', async () => {
                await api('autonomy/candidates/' + candidate.id + '/accept', 'POST', {
                    revision: candidate.revision,
                });
                await ui.refresh();
            }),
            button('暂不处理', async () => {
                await api('autonomy/candidates/' + candidate.id + '/dismiss', 'POST', {
                    revision: candidate.revision,
                });
                await ui.refresh();
            })
        );
        if (candidate.type === 'quiz_review' && candidate.attempt_id) {
            row.append(button('查看复习依据', () => showQuizReview(ui, candidate.attempt_id), 'secondary'));
        }
        if (candidate.allowed_hosts && candidate.allowed_hosts.length) {
            row.append(el('small', '允许来源域名：' + candidate.allowed_hosts.join('、'), 'muted'));
        }
        queue.append(row);
    }

    const goalsPanel = panel('自主执行账本');
    goalsPanel.append(el(
        'p',
        '启动后才计入实际执行时间；完成时结算实际时长并释放未使用预留。',
        'muted'
    ));
    const goals = await api('autonomy/goals');
    const goalState = {
        planned: '待启动',
        active: '执行中',
        paused: '已暂停',
        completed: '已完成',
        cancelled: '已取消',
    };
    if (!goals.length) {
        goalsPanel.append(el('p', '接受一个候选后会在这里生成可启动的目标。', 'muted'));
    }
    for (const goal of goals) {
        const row = el('article', undefined, 'memory-row autonomy-card');
        row.dataset.workId = goal.id;
        const reservedMinutes = goal.reserved_minutes ?? goal.estimated_minutes;
        const progress = el('progress');
        progress.max = Math.max(1, reservedMinutes * 60);
        progress.value = Math.min(goal.spent_seconds || 0, reservedMinutes * 60);
        row.append(
            el('h3', goal.title),
            el('p', goal.reason),
            el('small', `预留 ${reservedMinutes} 分钟 · 已执行 ${goal.actual_minutes || 0} 分钟 · ${goalState[goal.status] || goal.status}`),
            progress
        );
        if (goal.pause_reason) {
            row.append(el(
                'p',
                goal.pause_reason === 'budget_exhausted' ? '已达到预留预算并自动暂停。' : '已由你暂停。',
                'route-note'
            ));
        }
        if (goal.summary) row.append(el('p', goal.summary));
        const origin = candidatesById.get(goal.candidate_id);
        if (origin?.type === 'quiz_review' && origin.attempt_id) {
            const quizBank = el('a', '进入题库重测', 'button button-secondary');
            linkSection(quizBank, 'assessments', 0, 'assessment');
            row.append(el('p', origin.success_condition, 'muted'),
                button('查看原作答', () => showQuizReview(ui, origin.attempt_id), 'secondary'), quizBank);
        }

        if (goal.status === 'planned') {
            row.append(button('开始执行', async () => {
                await api('autonomy/goals/' + goal.id + '/start', 'POST', {
                    revision: goal.revision,
                });
                await ui.refresh();
            }));
        } else if (goal.status === 'active') {
            row.append(button('暂停并保留进度', async () => {
                await api('autonomy/goals/' + goal.id + '/pause', 'POST', {
                    revision: goal.revision,
                });
                await ui.refresh();
            }));
        } else if (goal.status === 'paused') {
            row.append(button('继续执行', async () => {
                await api('autonomy/goals/' + goal.id + '/start', 'POST', {
                    revision: goal.revision,
                });
                await ui.refresh();
            }));
        }
        if (['active', 'paused'].includes(goal.status)) {
            const summary = el('textarea');
            controlLabel('结果与验收依据', summary, row, {rows: 4, maxChars: 8000, required: true});
            row.append(button('完成并结算', async () => {
                if (!validateFields(summary)) return false;
                await api('autonomy/goals/' + goal.id + '/complete', 'POST', {
                    revision: goal.revision,
                    summary: summary.value,
                });
                await ui.refresh();
            }));
        }
        if (['planned', 'active', 'paused'].includes(goal.status)) {
            row.append(confirmButton(
                '取消目标并释放预留',
                '取消自主目标',
                '已执行时间仍会保留在当日账本，剩余预留会释放。',
                async () => {
                    await api('autonomy/goals/' + goal.id + '/cancel', 'POST', {
                        revision: goal.revision,
                    });
                    await ui.refresh();
                },
                'secondary'
            ));
        }
        goalsPanel.append(row);
    }

    const lab = panel('隔离进化实验');
    autonomy.before(lab);
    const goalWorkspace = panelPair(ui, goalsPanel, queue);
    goalWorkspace.classList.add('task-sequence');
    lab.append(el('p', '这里用你提供的固定用例比较候选答复。采纳与回退只更新实验账本，不改变 Fairy 的运行逻辑。生效规则请看「成长动态」。', 'muted'));
    const currentRelease = await api('evolution/release');
    lab.append(el('p', currentRelease
        ? '当前发布记录：' + currentRelease.name + '（仅账本登记，运行版本不变）'
        : '当前发布记录：暂无', 'muted'));
    const releaseStatusLabels = {
        evaluated: '已评测',
        approved_for_review: '待人工评审',
        released: '已登记发布',
        superseded: '已被新发布替代',
        rolled_back: '已回退',
    };
    const experiments = (await api('evolution/experiments')).reverse();
    const authoring = el('details', undefined, 'record-disclosure experiment-authoring');
    authoring.append(el('summary', '编辑评测用例'));
    authoring.open = !experiments.length;
    lab.append(authoring);
    const experimentInput = el('textarea');
    experimentInput.value = JSON.stringify(evolutionSample, null, 2);
    experimentInput.classList.add('code-field');
    controlLabel('评测用例与候选输出（JSON）', experimentInput, authoring, {rows: 9, help: '编辑示例 JSON 后可运行隔离评测。'});
    authoring.append(button('运行隔离评测', async () => {
        let body;
        try {
            body = JSON.parse(experimentInput.value);
        } catch {
            throw Error('实验 JSON 格式不正确');
        }
        await api('evolution/experiments', 'POST', body);
        await ui.refresh();
    }));
    for (const experiment of experiments) {
        const row = el('article', undefined, 'memory-row evolution-card');
        const head = el('div', undefined, 'record-head');
        head.append(el('h3', experiment.name), el('span', releaseStatusLabels[experiment.status] || experiment.status, 'workspace-badge'));
        const scores = el('dl', undefined, 'experiment-scores');
        for (const [label, value] of [
            ['基准 · ' + experiment.baseline, experiment.baseline_score],
            ['推荐 · ' + experiment.winner, experiment.winner_score],
        ]) {
            const item = el('div');
            item.append(el('dt', label), el('dd', value.toFixed(2)));
            scores.append(item);
        }
        const recommendation = {review_candidate:'待复核候选', keep_baseline:'保留基准'}[experiment.recommendation] || experiment.recommendation;
        row.append(head, scores, el('small', recommendation + ' · 运行版本未改变', 'muted'));
        const comparisons = Object.entries(experiment.contrasts || {});
        if (comparisons.length) {
            const table = el('table', undefined, 'experiment-contrasts');
            table.append(el('caption', '候选对照'));
            const tr = table.createTHead().insertRow();
            for (const name of ['候选', '新增通过', '回退']) {
                const th = el('th', name);
                th.scope = 'col';
                tr.append(th);
            }
            const body = table.createTBody();
            for (const [name, contrast] of comparisons) {
                const line = body.insertRow();
                const th = el('th', name);
                th.scope = 'row';
                const regressed = (contrast.regressed || []).length;
                line.append(th, el('td', String((contrast.gained || []).length)), el('td', String(regressed), regressed ? 'regressed' : ''));
            }
            row.append(table);
        }
        if (experiment.compose_suggestion) {
            const suggestion = experiment.compose_suggestion;
            const composeRow = el('div', undefined, 'contrast-row');
            composeRow.append(el('span', '组合建议', 'tag'));
            for (const name of suggestion.candidates) {
                const count = ((suggestion.case_sources || {})[name] || []).length;
                composeRow.append(el('span', name + ' · 贡献 ' + count + ' 例', 'tag'));
            }
            row.append(composeRow);
        }
        if (experiment.status === 'evaluated' && experiment.recommendation === 'review_candidate') {
            row.append(button('记录为待人工评审', async () => {
                await api('evolution/experiments/' + experiment.id + '/approve', 'POST', {
                    candidate: experiment.winner,
                });
                await ui.refresh();
            }));
        }
        if (experiment.status === 'approved_for_review') {
            row.append(button('登记采纳（仅记账）', async () => {
                await api('evolution/experiments/' + experiment.id + '/release', 'POST', {});
                await ui.refresh();
            }));
        }
        if (['approved_for_review', 'released'].includes(experiment.status)) {
            row.append(confirmButton(
                '回退实验记录',
                '回退进化实验',
                '记录会标记为已回退；若它是当前发布，上一条被替代的发布会恢复为当前发布。运行版本不会发生改变。',
                async () => {
                    await api('evolution/experiments/' + experiment.id + '/rollback', 'POST', {});
                    await ui.refresh();
                },
                'secondary'
            ));
        }
        lab.append(row);
    }

    const lessons = panel('经验账本');
    lessons.append(el('p', '登记发布与回退都会留下带证据的经验，后续实验会参考最近五条。', 'muted'));
    const lessonRows = (await api('evolution/lessons')).reverse();
    if (!lessonRows.length) {
        lessons.append(el('p', '暂无经验记录。', 'muted'));
    }
    for (const lesson of lessonRows) {
        const row = el('article', undefined, 'memory-row');
        const head = el('div', undefined, 'contrast-row');
        head.append(el('span', lesson.kind === 'adoption' ? '采纳' : '警示', lesson.kind === 'adoption' ? 'tag' : 'tag tag-warning'));
        if (lesson.candidate) {
            head.append(el('span', lesson.candidate, 'tag'));
        }
        row.append(head, el('p', lesson.lesson));
        const evidence = lesson.evidence || {};
        if (Array.isArray(evidence.gained) || Array.isArray(evidence.regressed)) {
            row.append(el('small',
                '新增通过 ' + (evidence.gained || []).length + ' 例 · 回退 ' + (evidence.regressed || []).length + ' 例 · 得分 '
                + Number(evidence.baseline_score || 0).toFixed(2) + ' → ' + Number(evidence.winner_score || 0).toFixed(2),
                'muted'));
        }
        lessons.append(row);
    }
    const hasOutlook = await loadingGrowth;
    if (ui.viewSignal.aborted) return;
    // Other workspaces deep-link to the candidate queue at index 1.
    sectionNav(ui, 'evolution', [
        ['我在想什么', thoughts], ['执行与候选', goalWorkspace], ['成长动态', growth], ['运行预算', autonomy],
        ['经验账本', lessons, lessonRows.length], ['隔离评测', lab, experiments.length],
    ], hasOutlook ? 0 : 2);
    ui.view.append(stage);
}
