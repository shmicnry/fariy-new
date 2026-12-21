import {displayTime} from './display-time.js';
import {createActivityChart} from './activity-chart.js';
import {renderTodoSky} from './todo-sky.js';

const designs = [
    ['公开文档阅读', ['登记来源', '检查可访问性', '提取原文', '分段阅读', '等待评阅']],
    ['练习与测验', ['选用题目', '校验训练来源', '提交答案', '评阅证据', '记录结论']],
    ['对话请求', ['输入接入', '组装上下文', '选择模型', '提交回复', '登记回执']],
    ['技能执行', ['选用技能', '校验权限', '执行步骤', '核对结果', '保存回执']],
    ['卡片确认', ['加载实例', '校验期限', '提交选择', '登记结果', '同步多端']],
    ['记忆写入与召回', ['接入证据', '产生提案', '审阅确认', '门控检索', '引用来源']],
    ['本机动作链', ['识别设备', '复核任务范围', '执行或安全停止', '核对回执']],
];

// PUT replaces the complete configuration. Keep the revision and only editable fields.
export function saveConfig(api, config, changes) {
    return api('config', 'PUT', {
        revision: config.revision,
        daily_minutes: config.daily_minutes ?? 45,
        pet_enabled: config.pet_enabled ?? false,
        pet_skin: config.pet_skin ?? 'builtin',
        pet_model_url: config.pet_model_url ?? '',
        mac_execute: config.mac_execute ?? false,
        mac_installed_apps: config.mac_installed_apps ?? false,
        mac_file_write: config.mac_file_write ?? false,
        mac_allowed_apps: config.mac_allowed_apps || [],
        mac_allowed_paths: config.mac_allowed_paths || [],
        autonomous_paid: false,
        autonomy_enabled: config.autonomy_enabled ?? false,
        autonomy_daily_minutes: config.autonomy_daily_minutes ?? 30,
        autonomy_daily_items: config.autonomy_daily_items ?? 10,
        autonomy_topic_enabled: config.autonomy_topic_enabled ?? false,
        autonomy_topics: config.autonomy_topics || [],
        source_refresh_enabled: config.source_refresh_enabled ?? false,
        source_refresh_interval_hours: config.source_refresh_interval_hours ?? 24,
        source_refresh_daily_limit: config.source_refresh_daily_limit ?? 5,
        source_allowed_hosts: config.source_allowed_hosts || [],
        ...changes,
    });
}

function link(ui, title, route, variant = 'secondary') {
    const a = ui.el('a', title, 'button button-' + variant);
    a.href = '#' + route;
    return a;
}

// Preserve the selected task across data refreshes without rebuilding its forms on tab changes.
const selectedSections = new Map();

export function linkSection(anchor, route, index, sectionKey = route) {
    anchor.href = '#' + route;
    anchor.onclick = event => {
        if (!event.defaultPrevented && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
            selectedSections.set(sectionKey, index);
        }
    };
}

// One same-tab navigation may reveal a specific record, without starting it.
let mindDestination;

export function linkMindRecord(anchor, route, section, id) {
    linkSection(anchor, route, section);
    anchor.addEventListener('click', event => {
        if (!event.defaultPrevented && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
            mindDestination = {route, id};
        }
    });
}

export function takeMindDestination(route) {
    const id = mindDestination?.route === route ? mindDestination.id : null;
    mindDestination = undefined;
    return id;
}

export function sectionNav(ui, key, sections, initial = 0) {
    const nav = ui.el('div', undefined, 'section-nav');
    nav.setAttribute('role', 'group');
    nav.setAttribute('aria-label', '切换工作区');
    const select = index => {
        selectedSections.set(key, index);
        const entry = history.state?.fairySection;
        if (ui.view.isConnected && (entry?.key !== key || entry.index !== index)) {
            try {
                history.replaceState({...history.state, fairySection: {key, index}}, '');
            } catch { /* The section still works in restricted embedded previews. */ }
        }
        sections.forEach(([, content], i) => {
            content.hidden = i !== index;
            nav.children[i].setAttribute('aria-pressed', String(i === index));
        });
    };
    sections.forEach(([label, content, count], index) => {
        const button = ui.el('button', label);
        button.type = 'button';
        content.id = key + '-section-' + index;
        button.setAttribute('aria-controls', content.id);
        if (count != null) button.append(ui.el('span', String(count), 'section-count'));
        button.addEventListener('click', () => select(index));
        nav.append(button);
    });
    nav.addEventListener('keydown', event => {
        if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        const index = [...nav.children].indexOf(event.target);
        if (index < 0) return;
        const last = sections.length - 1;
        const next = {ArrowLeft: (index + last) % sections.length,
            ArrowRight: (index + 1) % sections.length, Home: 0, End: last}[event.key];
        if (next === undefined) return;
        event.preventDefault();
        select(next);
        nav.children[next].focus();
    });
    sections[0][1].before(nav);
    const saved = history.state?.fairySection;
    const remembered = saved?.key === key && Number.isInteger(saved.index) && sections[saved.index]
        ? saved.index : selectedSections.get(key);
    select(sections[remembered] ? remembered : initial);
    return select;
}

export function evidenceDrawer(ui, title, read, render) {
    const body = ui.el('div', undefined, 'evidence-drawer');
    const status = ui.el('p', '正在读取记录…', 'muted');
    status.setAttribute('role', 'status');
    body.append(status);
    ui.openDialog(title, body, {variant:'drawer'});
    const load = async () => {
        body.replaceChildren(status);
        status.textContent = '正在读取记录…';
        try {
            const data = await read();
            if (!body.closest('dialog')?.open) return false;
            body.replaceChildren(render(data));
        } catch (error) {
            if (!body.closest('dialog')?.open) return false;
            status.textContent = String(error.message).startsWith('404')
                ? '这条记录已不可用。' : '暂时无法读取记录。';
        }
        if (body.closest('dialog')?.open) body.append(ui.button('重新读取', load, 'secondary'));
        return false;
    };
    return load();
}

export function foldPanel(ui, panel) {
    const disclosure = ui.el('details', undefined, 'panel task-disclosure');
    const summary = ui.el('summary');
    panel.before(disclosure);
    summary.append(panel.querySelector(':scope > h2'));
    disclosure.append(summary, panel);
    return disclosure;
}

export function panelPair(ui, first, second) {
    const pair = ui.el('div', undefined, 'panel-pair');
    first.before(pair);
    pair.append(first, second);
    return pair;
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

// The ring summarizes the whole collection. Its legend shares the list's state filter.
export function distribution(ui, title, select, states) {
    const box = ui.el('section', undefined, 'distribution');
    box.setAttribute('aria-label', title);
    const total = states.reduce((sum, state) => sum + state.count, 0);
    const ring = ui.el('div', undefined, 'distribution-ring');
    const center = ui.el('div');
    center.append(ui.el('strong', String(total)), ui.el('small', title));
    ring.append(center);
    let end = 0;
    const stops = states.map(({count}, index) => {
        const start = end;
        end += total ? count / total * 100 : 0;
        return 'var(--series-' + index + ') ' + start + '% ' + end + '%';
    });
    if (total) ring.style.backgroundImage = 'conic-gradient(' + stops.join(',') + ')';
    const legend = ui.el('div', undefined, 'distribution-legend');
    const all = select.options[0].value;
    states.forEach(({label, value, count}, index) => {
        const item = ui.el('button');
        item.type = 'button';
        item.style.setProperty('--series-color', 'var(--series-' + index + ')');
        item.append(ui.el('span', label), ui.el('strong', String(count)));
        const sync = () => item.setAttribute('aria-pressed', String(select.value === value));
        select.addEventListener('change', sync);
        sync();
        item.onclick = () => {
            select.value = select.value === value ? all : value;
            select.dispatchEvent(new Event('change', {bubbles:true}));
        };
        legend.append(item);
    });
    box.append(ring, legend);
    return box;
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

export function character(ui, mood, preferPortrait = false, animate = false) {
    const stage = ui.el('div', undefined, 'character-stage');
    const figure = ui.el('button', undefined, 'character-figure');
    figure.type = 'button';
    figure.setAttribute('aria-label', '和 Fairy 打招呼');
    const body = ui.el('span', undefined, 'character-body');
    const fallback = () => {
        body.classList.add('character-sprite');
        renderTodoSky(ui, body, 'focus', 'portrait');
    };
    const artwork = ui.capabilities?.character_art;
    let blink;
    if (artwork?.character) {
        for (const kind of ['character','blink','speak']) {
            if (!artwork[kind]) continue;
            const base = kind === 'character';
            const layer = ui.el('img', undefined, base ? 'character-portrait' : 'character-face face-' + kind);
            layer.alt = '';
            layer.draggable = false;
            layer.width = 271;
            layer.height = 780;
            layer.addEventListener('error', () => {
                layer.remove();
                if (base) fallback();
            }, {once:true});
            layer.src = '/assets/fairy-' + kind + '.png';
            body.append(layer);
            if (kind === 'blink') blink = layer;
        }
    } else fallback();
    figure.append(body);
    const profile = ui.el('div', undefined, 'character-profile');
    profile.append(ui.el('strong', 'Fairy'), ui.el('span', mood?.label || '状态暂不可用', 'workspace-badge'));
    const feedback = ui.el('p', '', 'character-greeting');
    feedback.setAttribute('role', 'status');
    let closePortrait;
    let retired = false;
    let brightness = 0;
    if (ui.capabilities?.identity_portrait) {
        const photo = ui.el('img', undefined, 'identity-photo');
        const url = '/v2/identity/portrait';
        if (animate && globalThis.FairyPortrait && globalThis.crypto?.subtle) {
            // Validate the exact bytes displayed. Never attach a calibrated mesh to a custom photo.
            (async () => {
                const res = await fetch(url, {cache:'no-store'});
                if (!res.ok) throw Error('portrait unavailable');
                const blob = await res.blob();
                if (retired) return;
                if (blob.size > 4194304) { photo.src = url; return; }
                photo.src = await new Promise((resolve,reject)=>{
                    const reader = new FileReader();
                    reader.onload = () => resolve(reader.result);
                    reader.onerror = reject;
                    reader.readAsDataURL(blob);
                });
                const hash = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
                const digest = Array.from(new Uint8Array(hash), n=>n.toString(16).padStart(2,'0')).join('');
                await photo.decode();
                if (retired || !FairyPortrait.known(digest)) return;
                const canvas = ui.el('canvas',undefined,'living-portrait');
                canvas.width = canvas.height = 448;
                canvas.setAttribute('aria-hidden','true');
                closePortrait = FairyPortrait.mount(canvas,photo,digest,
                    ()=>[lastMouth,brightness,state], ()=>visible && showPhoto);
                if (closePortrait) body.append(canvas);
            })().catch(()=>{ if (!retired && !photo.src) photo.src = url; });
        } else photo.src = url;
        photo.alt = "Fairy 当前形象";
        photo.draggable = false;
        body.append(photo);
        const toggle = ui.el('button', undefined, 'button button-secondary');
        toggle.type = 'button';
        let showPhoto = preferPortrait;
        const draw = () => {
            stage.classList.toggle('portrait-view', showPhoto);
            toggle.textContent = showPhoto ? (body.classList.contains('character-sprite') ? '切换精灵形象' : '切换全身形象') : '查看当前肖像';
        };
        toggle.onclick = () => { showPhoto = !showPhoto; draw(); };
        photo.addEventListener('error', () => { showPhoto = false; draw(); toggle.remove(); });
        profile.append(toggle);
        draw();
    }
    stage.append(profile, figure, feedback);

    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    const states = {
        idle: '', listening: '正在听你说', transcribing: '正在转写',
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
        if (!visible || !blink?.isConnected || document.hidden || reduced.matches) return;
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

    const updateMouth = (value, color = 0) => {
        brightness = color;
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
        retired = true;
        closePortrait?.();
        clearTimeout(greeting);
        stopBlink();
        observer.disconnect();
        document.removeEventListener('visibilitychange', scheduleBlink);
        reduced.removeEventListener('change', scheduleBlink);
        [...body.getAnimations(), ...(blink?.getAnimations() || [])].forEach(animation => animation.cancel());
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

export function trackMouth(actor, buffer, playbackTime, track) {
    if (!actor || matchMedia('(prefers-reduced-motion: reduce)').matches) return () => {};
    const pose = globalThis.FairyPortrait?.decode(track,buffer.duration);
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
        if (pose) {
            actor.updateMouth(...pose(position));
            frame = requestAnimationFrame(update);
            return;
        }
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
    return value && !Number.isNaN(time.valueOf()) ? displayTime(time) : '时间未记录';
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

export async function renderOverview(ui) {
    const {api, el, panel} = ui;
    const [capability, backup] = await Promise.allSettled([
        api('capabilities'), api('maintenance/backup/status'),
    ]);
    const p = panel('当前工作');
    const heading = p.querySelector('h2');
    p.classList.add('overview-stage');
    const layout = el('div', undefined, 'overview-console');
    const summary = el('div', undefined, 'overview-summary');
    const actor = character(ui);
    const current = el('section', undefined, 'overview-current');
    const connection = el('div', undefined, 'overview-readings');
    summary.append(heading, current);
    const actions = el('div', undefined, 'button-row');
    const talk = link(ui, '文字对话', 'chat', 'primary');
    const approvals = link(ui, '待确认事项', 'approvals', 'primary');
    approvals.hidden = true;
    actions.append(approvals, talk, link(ui, '语音对话', 'duplex'), link(ui, '任务与预算', 'evolution'));
    summary.append(actions);
    const apiDetail = el('details', undefined, 'record-disclosure');
    const endpoint = (location.origin === 'null' ? '' : location.origin) + '/v2/turns';
    apiDetail.append(el('summary', '服务及对话接口'), el('code', 'POST ' + endpoint));
    if (navigator.clipboard?.writeText) apiDetail.append(ui.button('复制接口地址', () => navigator.clipboard.writeText(endpoint), 'secondary'));
    apiDetail.classList.add('overview-endpoint');
    const left = el('div', undefined, 'overview-character-column');
    left.append(actor, summary);
    if (ui.capabilities?.wardrobe_rendering) left.append(wardrobePanel(ui, actor));
    layout.classList.add('overview-brief');
    layout.append(left, connection);
    p.append(layout, apiDetail);
    const activity = el('div', undefined, 'overview-activity');
    const chart = createActivityChart(ui);
    chart.element.classList.add('panel');
    ui.view.append(activity);
    const queue = panel('任务活动', activity);
    activity.prepend(chart.element);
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
    let goals = null;
    let mood;
    let courses = new Map();
    let worker;
    let refreshed = false;
    let refreshTimer;
    let request = 0;
    const filterButtons = categories.map(([id, title]) => {
        const button = el('button', title, 'flow-choice');
        button.type = 'button';
        button.onclick = () => { selection = id; visibleLimit = 8; draw(); };
        filters.append(button);
        return button;
    });
    filters.append(ui.button('刷新任务', refreshActivity, 'secondary'));
    let visibleLimit = 8;
    const more = el('button', '', 'button button-secondary');
    more.type = 'button';
    more.hidden = true;
    more.onclick = () => { visibleLimit += 8; draw(); };
    queue.append(filters, updated, list, more);
    function draw() {
        const grouped = [...(jobs || []).map(record => ({record, goal:false})), ...(goals || []).map(record => ({record, goal:true}))];
        const working = grouped.filter(item => categories[0][2](item.record.status));
        if (!selection) selection = working.length ? 'working' : grouped.some(item => categories[1][2](item.record.status)) ? 'waiting' : 'done';
        const lead = working[0];
        const name = lead ? jobName(lead.record)
            : jobs && goals ? 'Fairy 正在待命' : '暂时无法确认当前任务';
        const title = el('h3', name);
        current.replaceChildren(title);
        if (lead) {
            const other = working.length > 1 ? ' · 另有 ' + (working.length - 1) + ' 项进行中' : '';
            current.append(el('p', (lead.goal ? '自主目标' : '后台任务') + ' · 执行中' + other, 'overview-reason'));
        } else if (mood?.reasons?.length) {
            current.append(el('p', mood.reasons.join('。'), 'overview-reason'));
        }
        const pending = mood?.signals?.pending_approvals || 0;
        approvals.hidden = !pending;
        approvals.textContent = '待确认事项 · ' + pending;
        talk.className = 'button button-' + (pending ? 'secondary' : 'primary');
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
        const remaining = Math.max(0, matching.length - visibleLimit);
        more.hidden = remaining === 0;
        more.textContent = '再显示 ' + Math.min(8, remaining) + ' 项';
        if (!matching.length) list.append(el('p', '这一分类暂无任务。', 'workspace-empty'));
        for (const {record, goal} of matching.sort((a,b) => String(b.record.created_at || '').localeCompare(String(a.record.created_at || ''))).slice(0, visibleLimit)) {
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
        chart.update(jobs, {stale: newJobs.status === 'rejected'});
        if (newGoals.status === 'fulfilled') goals = newGoals.value;
        if (newMood.status === 'fulfilled') mood = newMood.value;
        if (newCourses.status === 'fulfilled') courses = new Map(newCourses.value.map(course => [course.id, course]));
        if (newWorker.status === 'fulfilled') worker = newWorker.value;
        const complete = [newJobs, newGoals, newMood, newCourses, newWorker].every(result => result.status === 'fulfilled');
        updated.textContent = complete ? '更新于 ' + displayTime(new Date(),{clock:true})
            : refreshed ? '部分状态暂不可用，保留上次结果。' : '部分状态暂不可用，可刷新重试。';
        refreshed ||= complete;
        draw();
        return false;
    }
    await refreshActivity();
    return {
        onOverviewEvent(event, meta) {
            if (!meta?.routes.includes('overview') && event.type !== 'learning.chunk_read') return false;
            clearTimeout(refreshTimer);
            refreshTimer = setTimeout(refreshActivity, 180);
            return true;
        },
        dispose() {
            clearTimeout(refreshTimer);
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
    controls.classList.add('flow-modes');
    controls.setAttribute('role', 'group');
    controls.setAttribute('aria-label', '流程视图');
    display.classList.add('flow-content');
    work.append(display, inspector);
    grid.append(catalog, work);
    p.append(controls, grid);

    const select = (text, handler, css = 'flow-choice') => {
        const node = el('button', text, css);
        node.type = 'button';
        node.addEventListener('click', handler);
        return node;
    };
    let picked = 0;
    let mode = 'design';
    const runButton = select('运行轨迹', () => setMode('activity'));
    const designButton = select('设计图', () => setMode('design'));
    controls.append(designButton, runButton);
    const routes = designs.map(([name], index) => select(name, () => {
        picked = index;
        setMode('design');
    }));
    catalog.append(el('h3', '流程目录'), ...routes);

    const selectedSteps = new Map();
    function drawDesign() {
        const [title, steps] = designs[picked];
        const list = el('ol', undefined, 'flow-steps');
        list.setAttribute('aria-label', title + '的步骤');
        const heading = el('div', undefined, 'flow-diagram-heading');
        heading.append(el('h3', title), el('small', steps.length + ' 步', 'muted'));
        display.replaceChildren(heading, list);
        const nodes = [];
        const chooseStep = (index, moveFocus = false) => {
            selectedSteps.set(picked, index);
            nodes.forEach((node, i) => node.setAttribute('aria-pressed', String(i === index)));
            const neighbors = el('dl', undefined, 'flow-relations');
            for (const [name, adjacent] of [['上一步', index - 1], ['下一步', index + 1]]) {
                if (adjacent < 0 || adjacent >= steps.length) continue;
                const value = el('dd');
                value.append(select(steps[adjacent], () => chooseStep(adjacent, true), 'flow-neighbor'));
                neighbors.append(el('dt', name), value);
            }
            inspector.replaceChildren(el('small', '设计节点 · ' + (index + 1) + ' / ' + steps.length, 'muted'),
                el('h3', steps[index]), neighbors);
            if (moveFocus) nodes[index].focus();
        };
        steps.forEach((step, index) => {
            const item = el('li');
            const node = select(step, () => chooseStep(index));
            const number = el('span', String(index + 1), 'flow-node-number');
            number.setAttribute('aria-hidden', 'true');
            node.prepend(number);
            node.addEventListener('keydown', event => {
                if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
                const next = {ArrowDown: Math.min(index + 1, steps.length - 1),
                    ArrowUp: Math.max(index - 1, 0), Home: 0, End: steps.length - 1}[event.key];
                if (next === undefined) return;
                event.preventDefault();
                chooseStep(next, true);
            });
            nodes.push(node);
            item.append(node);
            list.append(item);
        });
        chooseStep(selectedSteps.get(picked) ?? 0);
    }

    const tail = await api('events/head').catch(() => null);
    const events = tail?.seq ? await api('events?after=' + Math.max(0, tail.seq - 100) + '&limit=100').then(rows => rows.reverse()) : [];
    const search = el('input');
    search.type = 'search';
    search.placeholder = '事件类型、序号或轨迹 ID';
    search.setAttribute('aria-label', '搜索运行事件');
    const list = el('div', undefined, 'flow-event-list');
    const traceOf = event => event.trace_id || event.payload?.trace_id;
    let trace = '';
    let activeSeq;
    const resetTrace = select('清除轨迹筛选', () => {
        trace = '';
        drawRuns();
        search.focus();
    });
    const filterBar = el('div', undefined, 'event-filters');
    filterBar.append(search, resetTrace);
    const showEvent = event => {
        activeSeq = event.seq;
        const {payload = {}} = event;
        for (const entry of list.children) entry.setAttribute('aria-pressed', String(entry.dataset.seq === String(event.seq)));
        inspector.replaceChildren(el('h3', eventLabel(event)), facts(ui, [
            ['事件序号', event.seq],
            ['发生时间', stamp(event.created_at)],
            ['轨迹 ID', event.trace_id || payload.trace_id || '当前事件未关联轨迹'],
        ]));
        const eventTrace = traceOf(event);
        if (eventTrace && !trace) {
            const relatedCount = events.filter(item => traceOf(item) === eventTrace).length;
            if (relatedCount > 1) inspector.append(select('查看同轨迹事件 · ' + relatedCount, () => {
                trace = eventTrace;
                search.value = '';
                drawRuns();
                resetTrace.focus();
            }));
        }
        const duration = payload.duration_ms ?? payload.elapsed_ms;
        if (Number.isFinite(duration)) inspector.append(el('p', '耗时 ' + duration + ' ms', 'muted'));
        if (payload.error) inspector.append(el('p', '错误 · ' + String(payload.error), 'route-note'));
        const context = el('details', undefined, 'record-disclosure');
        context.append(el('summary', '事件回执'), el('pre', JSON.stringify(payload, null, 2)));
        inspector.append(context);
    };
    const drawRuns = () => {
        const term = search.value.trim().toLocaleLowerCase();
        resetTrace.hidden = !trace;
        const match = events.filter(event => (!trace || traceOf(event) === trace)
            && [event.type,event.seq,traceOf(event)].some(value => String(value ?? '').toLocaleLowerCase().includes(term)));
        list.replaceChildren();
        for (const event of match) {
            const row = select(eventLabel(event), () => showEvent(event), 'flow-choice');
            row.dataset.seq = event.seq;
            row.append(el('small', '#' + event.seq + ' · ' + stamp(event.created_at), 'muted'));
            list.append(row);
        }
        if (match.length) showEvent(match.find(item => item.seq === activeSeq) || match[0]);
        else inspector.replaceChildren(el('h3', '运行详情'), el('p', tail === null ? '无法读取运行事件。' : term ? '没有匹配的事件。' : '暂无运行事件。', 'muted'));
    };
    search.addEventListener('input', drawRuns);
    function setMode(next) {
        mode = next;
        grid.dataset.mode = mode;
        catalog.hidden = mode !== 'design';
        designButton.setAttribute('aria-pressed', String(mode === 'design'));
        runButton.setAttribute('aria-pressed', String(mode === 'activity'));
        routes.forEach((route, index) => route.setAttribute('aria-pressed', String(mode === 'design' && index === picked)));
        if (mode === 'design') drawDesign();
        else {
            display.replaceChildren(filterBar, list);
            drawRuns();
        }
    }
    setMode(mode);
}

export function appearancePreview(id) {
    return typeof id === 'string' && /^[a-z0-9]{1,32}$/.test(id)
        ? '/v2/identity/style/preview/' + id : null;
}

function wardrobePanel(ui, actor) {
    const {el, api} = ui;
    const panel = el('details', undefined, 'record-disclosure');
    const result = el('div', undefined, 'appearance-options');
    const hint = el('p', '', 'character-greeting');
    panel.append(el('summary','Fairy 的衣橱'),result,hint);
    let busy = false;
    let value;
    const update = async (action, layers) => {
        if (busy) return;
        busy = true;
        result.inert = true;
        try {
            const path = 'identity/style';
            value = action ? await api(path,'POST',{action, revision:value.revision, layers}) : await api(path);
            if (!panel.isConnected) return;
            result.replaceChildren();
            hint.textContent = value.reason || '正在使用原肖像。由 Fairy 自主搭配后，每天选择一次。';
            for (const [name, look] of Object.entries(value.catalog)) {
                const url = appearancePreview(name);
                if (!url) continue;
                const button = ui.button(look.outfit, () => update('wear',look),'secondary');
                const img = el('img');
                img.src = url;
                img.alt = [look.hair,look.accessory,look.expression].join(' · ');
                img.width = img.height = 72;
                button.prepend(img);
                button.title = '固定这套造型';
                result.append(button);
            }
            const controls = !Object.keys(value.catalog).length ? [] : value.mode === 'auto' ? [['hold','固定当前造型']] : [['auto','由 Fairy 自主搭配']];
            if (value.look) {
                if (Object.keys(value.catalog).length > 1) controls.push(['next','换一套']);
                controls.push(['exclude','不像 Fairy，排除这套']);
                if (value.learning) {
                    controls.push(['like',value.liked ? '已喜欢':'喜欢'],['forget','忘记反馈']);
                    if (Object.keys(value.catalog).length > 1) controls.push(['dislike','不喜欢，换一套']);
                }
            }
            if (value.history.length) controls.push(['reset','恢复原肖像并重置衣橱']);
            for (const [key,label] of controls) {
                result.append(ui.button(label, () => {
                    if (key === 'reset' && !confirm('恢复原肖像并清除全部穿搭记录、排除项和反馈？')) return;
                    if (key === 'exclude' && !confirm('不再使用这套造型？重置衣橱可恢复。')) return;
                    update(key);
                },'secondary'));
            }
            const photo = actor.querySelector('.identity-photo');
            if (photo && action) {
                photo.src = '/v2/identity/portrait?revision=' + value.revision;
                actor.classList.add('portrait-view');
            } else if (action && !photo) {
                location.reload();
            }
        } catch {
            hint.textContent = '未能同步形象。请重新展开衣橱核实。';
        } finally {
            result.inert = false;
            busy = false;
        }
    };
    panel.ontoggle = () => { if (panel.open) update(); };
    return panel;
}
