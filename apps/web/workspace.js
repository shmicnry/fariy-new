const designs = [
    ['公开文档阅读', ['登记来源', '检查可访问性', '提取原文', '分段阅读', '等待评阅']],
    ['练习与测验', ['选用题目', '校验训练来源', '提交答案', '评阅证据', '记录结论']],
    ['对话请求', ['输入接入', '组装上下文', '选择模型', '提交回复', '登记回执']],
    ['技能执行', ['选用技能', '校验权限', '执行步骤', '核对结果', '保存回执']],
    ['卡片确认', ['加载实例', '校验期限', '提交选择', '登记结果', '同步多端']],
    ['记忆写入与召回', ['接入证据', '产生提案', '审阅确认', '门控检索', '引用来源']],
    ['本机动作链', ['识别设备', '复核任务范围', '执行或安全停止', '核对回执']],
];

function link(ui, title, route, variant = 'secondary') {
    const a = ui.el('a', title, 'button button-' + variant);
    a.href = '#' + route;
    return a;
}

export function fact(ui, label, value, tone) {
    const block = ui.el('div', undefined, 'workspace-fact');
    if (tone) block.dataset.tone = tone;
    block.append(ui.el('span', label), ui.el('strong', String(value ?? '—')));
    return block;
}

export function facts(ui, entries) {
    const row = ui.el('div', undefined, 'workspace-facts');
    for (const entry of entries) row.append(fact(ui, ...entry));
    return row;
}

export function recordTitle(ui, title) {
    const file = title.match(/^(.*)(\.(?:txt|md|pdf|docx|png|jpe?g|heic|tiff))$/i);
    const stem = file && Array.from(file[1]);
    const short = stem && stem.length > 54 ? stem.slice(0, 32).join('') + '…' + stem.slice(-14).join('') + file[2] : title;
    const heading = ui.el('strong', short);
    heading.title = title;
    if (short !== title) heading.setAttribute('aria-label', title);
    return heading;
}

export function character(ui, mood) {
    const stage = ui.el('div', undefined, 'character-stage');
    const figure = ui.el('button', undefined, 'character-figure');
    figure.type = 'button';
    figure.setAttribute('aria-label', '和 Fairy 打招呼');
    const body = ui.el('span', undefined, 'character-body');
    const portrait = ui.el('img');
    portrait.src = '/assets/fairy-character.png';
    portrait.alt = '';
    portrait.width = 271;
    portrait.height = 780;
    portrait.draggable = false;
    portrait.addEventListener('error', () => { portrait.src = '/assets/fairy-icon.svg'; }, {once:true});
    const face = kind => {
        const layer = ui.el('img', undefined, 'character-face face-' + kind);
        layer.src = '/assets/fairy-' + kind + '.png';
        layer.addEventListener('error', () => { layer.hidden = true; }, {once:true});
        layer.alt = '';
        layer.draggable = false;
        return layer;
    };
    const blink = face('blink');
    body.append(portrait, blink, face('speak'));
    figure.append(body);
    const profile = ui.el('div', undefined, 'character-profile');
    profile.append(ui.el('strong', 'Fairy'), ui.el('span', mood?.label || '状态暂不可用', 'workspace-badge'));
    const feedback = ui.el('p', '待命', 'character-greeting');
    feedback.setAttribute('role', 'status');
    stage.append(profile, figure, feedback);

    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    const states = {
        idle: '待命', listening: '正在听你说', transcribing: '正在转写',
        thinking: '正在思考', speaking: '正在说话',
    };
    let state = 'idle';
    let greeting;
    let blinkTimer;
    let visible = false;
    let lastMouth = 0;
    const stopBlink = () => clearTimeout(blinkTimer);
    const scheduleBlink = () => {
        stopBlink();
        if (!visible || !stage.isConnected || document.hidden || reduced.matches) return;
        blinkTimer = setTimeout(() => {
            blink.animate([{opacity:0}, {opacity:1,offset:.4}, {opacity:0}], {duration:160});
            scheduleBlink();
        }, 3200 + Math.random() * 2800);
    };
    const observer = new IntersectionObserver(([entry]) => {
        visible = entry.isIntersecting;
        scheduleBlink();
    }, {threshold: .15});
    queueMicrotask(() => {
        if (stage.isConnected) observer.observe(stage);
    });
    document.addEventListener('visibilitychange', scheduleBlink);
    reduced.addEventListener('change', scheduleBlink);

    const updateMouth = value => {
        const level = reduced.matches || state !== 'speaking' ? 0 : Math.min(1, Math.max(0, value));
        if (Math.abs(level - lastMouth) < .025 && level !== 0) return;
        lastMouth = level;
        stage.style.setProperty('--mouth', String(level));
    };
    stage.updateInteraction = next => {
        if (state === next) return;
        state = next;
        clearTimeout(greeting);
        stage.dataset.interaction = next;
        feedback.textContent = states[next];
        if (next !== 'speaking') updateMouth(0);
    };
    stage.updateMouth = updateMouth;
    stage.dispose = () => {
        clearTimeout(greeting);
        stopBlink();
        observer.disconnect();
        document.removeEventListener('visibilitychange', scheduleBlink);
        reduced.removeEventListener('change', scheduleBlink);
        [...body.getAnimations(), ...blink.getAnimations()].forEach(animation => animation.cancel());
    };

    let pointer;
    let suppressClick = false;
    const clamp = (value, range) => Math.max(-range, Math.min(range, value));
    const recenter = () => {
        figure.style.removeProperty('--lean-x');
        figure.style.removeProperty('--lean-y');
        figure.style.removeProperty('--lean-tilt');
        stage.removeAttribute('data-dragging');
    };
    stage.addEventListener('pointermove', event => {
        if (reduced.matches) return;
        if (pointer?.id === event.pointerId) {
            const dx = event.clientX - pointer.x;
            const dy = event.clientY - pointer.y;
            if (!pointer.drag && Math.hypot(dx, dy) > 7) {
                pointer.drag = true;
                stage.dataset.dragging = '';
            }
            if (pointer.drag) {
                figure.style.setProperty('--lean-x', clamp(dx * .55, 32) + 'px');
                figure.style.setProperty('--lean-y', clamp(dy * .34, 17) + 'px');
                figure.style.setProperty('--lean-tilt', clamp(dx * .10, 5) + 'deg');
            }
        } else if (event.pointerType === 'mouse') {
            const bounds = stage.getBoundingClientRect();
            const x = 2 * (event.clientX - bounds.left) / bounds.width - 1;
            const y = 2 * (event.clientY - bounds.top) / bounds.height - 1;
            figure.style.setProperty('--lean-x', x * 6 + 'px');
            figure.style.setProperty('--lean-y', y * 2 + 'px');
            figure.style.setProperty('--lean-tilt', x * 2.4 + 'deg');
        }
    });
    stage.addEventListener('pointerleave', () => { if (!pointer?.drag) recenter(); });
    figure.addEventListener('pointerdown', event => {
        if (event.button !== 0 || reduced.matches) return;
        figure.setPointerCapture(event.pointerId);
        suppressClick = false;
        pointer = {id:event.pointerId,x:event.clientX,y:event.clientY,drag:false};
    });
    const release = event => {
        if (pointer?.id !== event.pointerId) return;
        suppressClick = pointer.drag;
        pointer = null;
        recenter();
    };
    stage.addEventListener('pointerup', release);
    stage.addEventListener('pointercancel', release);
    figure.addEventListener('lostpointercapture', release);
    figure.addEventListener('click', event => {
        if (event.detail && suppressClick) {
            suppressClick = false;
            return;
        }
        if (!reduced.matches) {
            body.getAnimations().forEach(animation => animation.cancel());
            body.animate([
                {transform:'translateY(0) scale(1)'},
                {transform:'translateY(1px) scale(1.014,.98)',offset:.16},
                {transform:'translateY(-7px) rotate(-2deg)',offset:.42},
                {transform:'translateY(1px) rotate(.7deg)',offset:.78},
                {transform:'translateY(0) scale(1)'},
            ], {duration:530,easing:'ease-out'});
        }
        if (state === 'idle') {
            feedback.textContent = '你好，我在。';
            clearTimeout(greeting);
            greeting = setTimeout(() => { feedback.textContent = states[state]; }, 2200);
        }
    });
    stage.dataset.interaction = 'idle';
    return stage;
}

export function trackMouth(actor, buffer, playbackTime) {
    if (!actor || matchMedia('(prefers-reduced-motion: reduce)').matches) return () => {};
    const samples = buffer.getChannelData(0);
    const windowSize = Math.max(1, Math.round(buffer.sampleRate * .035));
    let value = 0;
    let frame;
    const stop = () => {
        cancelAnimationFrame(frame);
        actor.updateMouth(0);
    };
    const update = () => {
        const position = playbackTime();
        if (!Number.isFinite(position) || !actor.isConnected) return stop();
        const start = Math.max(0, Math.floor(position * buffer.sampleRate));
        const end = Math.min(start + windowSize, samples.length);
        let energy = 0;
        let count = 0;
        for (let i = start; i < end; i += 6) {
            energy += samples[i] ** 2;
            count++;
        }
        const level = Math.min(1, Math.max(0, (Math.sqrt(energy / Math.max(1, count)) - .015) * 9));
        value += (level - value) * (level > value ? .55 : .35);
        actor.updateMouth(value < .025 ? 0 : value);
        frame = requestAnimationFrame(update);
    };
    frame = requestAnimationFrame(update);
    return stop;
}

function eventLabel(e) {
    return String(e.type || '事件').split('.').join(' · ');
}

function stamp(value) {
    const time = new Date(value);
    return value && !Number.isNaN(time.valueOf()) ? time.toLocaleString() : '时间未记录';
}

function details(ui, heading, entries, json) {
    const body = ui.el('div', undefined, 'workspace-evidence');
    for (const [key, val] of entries) body.append(fact(ui, key, val));
    if (json !== undefined) {
        const disclosure = ui.el('details', undefined, 'record-disclosure');
        disclosure.append(ui.el('summary', '原始记录'), ui.el('pre', JSON.stringify(json, null, 2)));
        body.append(disclosure);
    }
    ui.openDialog(heading, body, {variant: 'drawer'});
}

export async function renderOverview(ui, mountConversation) {
    const {api, el, panel} = ui;
    const [capability, backup] = await Promise.allSettled([
        api('capabilities'), api('maintenance/backup/status'),
    ]);
    const p = panel('Fairy 与运行状态');
    p.classList.add('overview-stage');
    const layout = el('div', undefined, 'overview-console');
    const summary = el('div', undefined, 'overview-summary');
    const actor = character(ui);
    const current = el('section', undefined, 'overview-current');
    const connection = el('div');
    summary.append(current, connection);
    const actions = el('div', undefined, 'button-row');
    actions.append(link(ui, '完整对话记录', 'chat'), link(ui, '全双工对话', 'duplex'), link(ui, '查看任务与预算', 'evolution'));
    summary.append(actions);
    const apiDetail = el('details', undefined, 'record-disclosure');
    const endpoint = (location.origin === 'null' ? '' : location.origin) + '/v2/turns';
    apiDetail.append(el('summary', '服务及对话接口'), el('code', 'POST ' + endpoint));
    if (navigator.clipboard?.writeText) apiDetail.append(ui.button('复制接口地址', () => navigator.clipboard.writeText(endpoint), 'secondary'));
    summary.append(apiDetail);
    const left = el('div', undefined, 'overview-character-column');
    const right = el('div', undefined, 'overview-conversation-column');
    left.append(actor, summary);
    layout.append(left, right);
    p.append(layout);

    const queue = panel('任务活动');
    const filters = el('div', undefined, 'button-row activity-filters');
    const list = el('div', undefined, 'workspace-list');
    const updated = el('p', '', 'muted');
    updated.setAttribute('role', 'status');
    const categories = [
        ['working', '进行中', state => ['active','running'].includes(state)],
        ['waiting', '待处理', state => ['queued','planned','paused'].includes(state)],
        ['done', '已结束', state => ['completed','succeeded','failed','cancelled'].includes(state)],
    ];
    let selection;
    let jobs = null;
    let goals = [];
    let mood;
    let courses = new Map();
    let worker;
    let refreshed = false;
    let refreshTimer;
    let request = 0;
    const filterButtons = categories.map(([id, title]) => {
        const button = el('button', title, 'flow-choice');
        button.type = 'button';
        button.onclick = () => { selection = id; draw(); };
        filters.append(button);
        return button;
    });
    filters.append(ui.button('刷新任务', refreshActivity, 'secondary'));
    queue.append(filters, updated, list);
    function draw() {
        const grouped = [...(jobs || []).map(record => ({record, goal:false})), ...goals.map(record => ({record, goal:true}))];
        const working = grouped.filter(item => categories[0][2](item.record.status));
        if (!selection) selection = working.length ? 'working' : grouped.some(item => categories[1][2](item.record.status)) ? 'waiting' : 'done';
        current.replaceChildren(el('h3', '当前工作'));
        if (mood?.reasons?.length) current.append(el('p', mood.reasons.join('。'), 'overview-reason'));
        for (const {record} of working.slice(0, 3)) current.append(el('strong', jobName(record)));
        if (mood?.signals?.pending_approvals) current.append(link(ui, '处理待确认事项', 'approvals'));
        actor.querySelector('.character-profile .workspace-badge').textContent = mood?.label || '状态暂不可用';
        connection.replaceChildren(facts(ui, [
            ['本机对话', capability.status === 'rejected' ? '暂不可用' : capability.value.text_model ? '模型已配置' : '待配置'],
            ['后台服务', !worker ? '状态未知' : worker.status === 'running' ? '运行中' : worker.status === 'degraded' ? '降级运行' : '未启动'],
            ['队列任务', jobs ? jobs.filter(job => ['queued','running','active'].includes(job.status)).length : '状态未知'],
            ['备份状态', backup.status === 'rejected' ? '状态未知' : backup.value?.healthy ? '验证通过' : backup.value?.status === 'missing' ? '暂无记录' : '待核对'],
        ]));
        const visible = categories.map(([, , matches]) => grouped.filter(item => matches(item.record.status)));
        filterButtons.forEach((button, index) => {
            const [id, title] = categories[index];
            button.setAttribute('aria-pressed', String(selection === id));
            button.textContent = title + ' ' + visible[index].length;
        });
        const focused = list.contains(document.activeElement);
        list.replaceChildren();
        const matching = visible[categories.findIndex(([id]) => id === selection)];
        if (!matching.length) list.append(el('p', '这一分类暂无任务。', 'workspace-empty'));
        for (const {record, goal} of matching.sort((a,b) => String(b.record.created_at || '').localeCompare(String(a.record.created_at || ''))).slice(0, 8)) {
            const row = el('div', undefined, 'workspace-record activity-row');
            const name = el('div', undefined, 'activity-name');
            name.append(el('strong', jobName(record)), el('small', goal ? '自主目标' : '后台队列', 'muted'));
            const statusName = goal && record.status === 'active' ? '执行中' : ui.statusName(record.status);
            const status = el('span', statusName, 'workspace-badge');
            if (record.status === 'completed') status.dataset.tone = 'success';
            else if (record.status === 'failed') status.dataset.tone = 'danger';
            else if (record.status === 'queued' || record.status === 'paused') status.dataset.tone = 'warning';
            row.append(name, status, ui.button('查看任务记录', () => details(ui, jobName(record), [
                ['当前状态', statusName], ['创建时间', stamp(record.created_at)],
                ['结束时间', record.completed_at ? stamp(record.completed_at) : '—'],
                ['学习课程', courses.get(record.course_id)?.title],
                ['任务标识', record.id],
            ], record), 'secondary'));
            list.append(row);
        }
        if (focused && document.activeElement === document.body) filterButtons.find(button => button.getAttribute('aria-pressed') === 'true')?.focus();
    }
    function jobName(record) {
        return record.title || courses.get(record.course_id)?.title
            || (record.type === 'study_text' ? '学习材料处理' : record.type || '后台任务');
    }
    async function refreshActivity() {
        const stampRequest = ++request;
        const [newJobs, newGoals, newMood, newCourses, newWorker] = await Promise.allSettled([
            api('jobs'), api('autonomy/goals'), api('pet/state'), api('learning/courses'), api('worker/status'),
        ]);
        if (!queue.isConnected || stampRequest !== request) return false;
        if (newJobs.status === 'fulfilled') jobs = newJobs.value;
        if (newGoals.status === 'fulfilled') goals = newGoals.value;
        if (newMood.status === 'fulfilled') mood = newMood.value;
        if (newCourses.status === 'fulfilled') courses = new Map(newCourses.value.map(course => [course.id, course]));
        if (newWorker.status === 'fulfilled') worker = newWorker.value;
        const complete = [newJobs, newGoals, newMood, newCourses, newWorker].every(result => result.status === 'fulfilled');
        updated.textContent = complete ? '更新于 ' + new Date().toLocaleTimeString()
            : refreshed ? '部分状态暂不可用，保留上次结果。' : '部分状态暂不可用，可刷新重试。';
        refreshed ||= complete;
        draw();
        return false;
    }
    await refreshActivity();
    const controller = await mountConversation(right, actor);
    return {
        ...controller,
        onOverviewEvent(event, meta) {
            if (!meta?.routes.includes('overview') && event.type !== 'learning.chunk_read') return false;
            clearTimeout(refreshTimer);
            refreshTimer = setTimeout(refreshActivity, 180);
            return true;
        },
        dispose() {
            clearTimeout(refreshTimer);
            controller.dispose();
        },
    };
}

export async function renderFlows(ui) {
    const {el, panel, api} = ui;
    const p = panel('流程工作区');
    const grid = el('div', undefined, 'flow-console');
    const catalog = el('nav', undefined, 'flow-catalog');
    catalog.setAttribute('aria-label', '流程目录');
    const work = el('div', undefined, 'flow-work');
    const controls = el('div', undefined, 'button-row');
    const display = el('div');
    const inspector = el('aside', undefined, 'explorer-inspector');
    inspector.setAttribute('aria-live', 'polite');
    work.append(controls, display, inspector);
    grid.append(catalog, work);
    p.append(grid);

    const select = (text, handler, css = 'flow-choice') => {
        const node = el('button', text, css);
        node.type = 'button';
        node.addEventListener('click', handler);
        return node;
    };
    let picked = 0;
    let mode = 'activity';
    const runButton = select('运行轨迹', () => setMode('activity'));
    const designButton = select('设计图', () => setMode('design'));
    controls.append(runButton, designButton);
    const routes = designs.map(([name], index) => select(name, () => {
        picked = index;
        setMode('design');
    }));
    catalog.append(...routes);

    const stepDescriptions = ['输入与前置条件', '检查与准备', '主要处理', '结果确认', '收尾'];
    function drawDesign() {
        const [title, steps] = designs[picked];
        const list = el('ol', undefined, 'flow-steps');
        display.replaceChildren(el('h3', title), list);
        for (const [index, step] of steps.entries()) {
            const item = el('li');
            item.append(select(step, () => {
                inspector.replaceChildren(el('h3', step), el('p', '第 ' + (index + 1) + ' 步 · ' + stepDescriptions[index]), el('p', '流程设计定义', 'muted'));
            }));
            list.append(item);
        }
        inspector.replaceChildren(el('h3', '设计节点'), el('p', '选择步骤查看它在流程中的位置。', 'muted'));
    }

    const tail = await api('events/head').catch(() => null);
    const events = tail?.seq ? await api('events?after=' + Math.max(0, tail.seq - 100) + '&limit=100').then(rows => rows.reverse()) : [];
    const search = el('input');
    search.type = 'search';
    search.placeholder = '事件类型、序号或轨迹 ID';
    search.setAttribute('aria-label', '搜索运行事件');
    const list = el('div', undefined, 'flow-event-list');
    const showEvent = event => {
        const {payload = {}} = event;
        for (const entry of list.children) entry.setAttribute('aria-pressed', String(entry.dataset.seq === String(event.seq)));
        inspector.replaceChildren(el('h3', eventLabel(event)), facts(ui, [
            ['事件序号', event.seq],
            ['发生时间', stamp(event.created_at)],
            ['轨迹 ID', event.trace_id || payload.trace_id || '当前事件未关联轨迹'],
        ]));
        const duration = payload.duration_ms ?? payload.elapsed_ms;
        if (Number.isFinite(duration)) inspector.append(el('p', '耗时 ' + duration + ' ms', 'muted'));
        if (payload.error) inspector.append(el('p', '错误 · ' + String(payload.error), 'route-note'));
        const context = el('details', undefined, 'record-disclosure');
        context.append(el('summary', '事件回执'), el('pre', JSON.stringify(payload, null, 2)));
        inspector.append(context);
    };
    const drawRuns = () => {
        const term = search.value.trim().toLocaleLowerCase();
        const match = events.filter(event => [event.type,event.seq,event.trace_id || event.payload?.trace_id]
            .some(value => String(value ?? '').toLocaleLowerCase().includes(term)));
        list.replaceChildren();
        for (const event of match) {
            const row = select(eventLabel(event), () => showEvent(event), 'flow-choice');
            row.dataset.seq = event.seq;
            row.append(el('small', '#' + event.seq + ' · ' + stamp(event.created_at), 'muted'));
            list.append(row);
        }
        if (match.length) showEvent(match[0]);
        else inspector.replaceChildren(el('h3', '运行详情'), el('p', tail === null ? '无法读取运行事件。' : term ? '没有匹配的事件。' : '暂无运行事件。', 'muted'));
    };
    search.addEventListener('input', drawRuns);
    function setMode(next) {
        mode = next;
        designButton.setAttribute('aria-pressed', String(mode === 'design'));
        runButton.setAttribute('aria-pressed', String(mode === 'activity'));
        routes.forEach((route, index) => route.setAttribute('aria-pressed', String(mode === 'design' && index === picked)));
        if (mode === 'design') drawDesign();
        else {
            display.replaceChildren(search, list);
            drawRuns();
        }
    }
    setMode(mode);
}
