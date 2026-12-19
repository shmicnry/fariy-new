import {growthPanel} from './home_growth.js';
import {spacePanel} from './home_spaces.js';
import {matchPanel} from './home_match.js';
import {activitySummary, mediaPanel} from './home_media.js';
import {feedPanel} from './home_feed.js';
import {wechatPanel} from './home_wechat.js';
import {clipPanel} from './home_clips.js';
import {gapPanel} from './home_gaps.js';
import {studyPanel} from './home_study.js';
import {comparePanel} from './home_compare.js';
import {lifePanel} from './home_life.js';
import {continuityPanel} from './home_continuity.js';
import {desktopPanel} from './home_desktop.js';

const activities = {
    game: '玩游戏', read: '看书', music: '听歌', video: '看视频', douyin: '浏览抖音', desktop: '操作应用'
};
const controls = {
    douyin: ['next', 'previous', 'play_pause', 'scan'], read: ['next', 'previous'],
    music: ['play_pause'], video: ['play_pause'], game: ['up', 'down', 'left', 'right', 'scan'],
    desktop: ['click']
};
const actions = {
    open: '打开', observe: '核对前台', next: '下一项', previous: '上一项', scan: '识别窗口状态',
    play_pause: '播放或暂停', up: '上', down: '下', left: '左', right: '右', click: '计算器按键'
};
const states = {
    running: '进行中', completed: '已执行', cancelled: '已停止', unknown: '待核实',
    blocked: '待协助', revoked: '已撤回'
};

const evidence = {
    playback_unverified: '播放未核实', feed_unverified: '浏览未完全核实',
    feed_verified: '已核对作品', input_posted_effect_unverified: '操作效果未核实'
};
const receipt = item => evidence[item.verification] || states[item.status];

const quietModes = {adaptive: '跟随作息（推荐）', fixed: '固定时段', off: '不设置安静时段'};
const quietHints = {
    adaptive: '这段时间默认安静。持续文字聊天，或告诉 Fairy「我还醒着」「我在熬夜」，她可以暂时在聊天里主动联系你。' +
        '说「晚安」「我去睡了」或停聊一阵后，恢复安静。夜间例外不触发锁屏推送或自动播放。',
    fixed: '在设定的时段内，Fairy 不会主动发消息。你仍然可以随时找她聊天。',
    off: '如果允许主动消息，Fairy 在夜间也可能联系你。下方的时段会保留，重新启用时可继续使用。'
};

function contactFrequencyHint(mode, {daily_limit: daily, weekly_limit: weekly}) {
    if (mode === 'adaptive') {
        return 'Fairy 会根据近期互动调整联系间隔，不设固定的每日、每周次数。上条主动消息未回复时，普通话题不会连发。同一条分享不会重复发。';
    }
    const limits = Number.isInteger(daily) && Number.isInteger(weekly)
        ? `每天最多 ${daily} 次，每周最多 ${weekly} 次。` : '按已设的每日和每周上限联系。';
    return limits + '自主活动分享每天最多一次，计入联系上限。上条主动消息未回复时，先不分享。';
}

export function resourceLines(data) {
    if (!data.active) return ['当前设备未启用居家活动'];
    const outcomes = {video_candidates: '找到候选', playback_progress_verified: '已核实播放进度',
        public_login: '需登录，已停止', public_verification: '需验证，已停止', video_timeout: '加载超时',
        browser_unavailable: '浏览器组件不可用', feed_verified: '已核实作品页面', game_finished:'已完成一局',
        no_new_source:'没有新内容', payment_required:'遇到付费内容，已停止', text_extracted: '已读到正文', source_indexed: '已收录', book_extract_failed: '解析失败',
        no_media_evidence: '缺少证据', media_extract_failed: '提取失败',
        reader_only_format: '仅可阅读', home_source_too_large: '超出大小限制'};
    return [
        '执行中 ' + data.running + ' · 排队 ' + data.waiting + ' · 待处理求助 ' + data.pending,
        ...data.resources.map(r => r.label + ' · ' + r.count + ' 份 · ' + r.state),
        '已配对书目设备 ' + data.peers + ' 台', ...data.tools, ...data.skills,
        ...data.experience.map(e => '近期经验 · ' + e.method + ' ' + e.score),
        ...data.recent.map(p => [
            new Date(p.at).toLocaleString('zh-CN'),
            p.goal === p.selected ? p.goal : p.goal + ' → ' + p.selected,
            p.status === 'blocked' && p.attempts.some(a => ['站内搜索','隔离播放','公开检索'].includes(a.method)) ?
                '已停止' : p.verified ? p.selected + '已验证' : p.status === 'completed' ? '待核实' : states[p.status] || '待核实',
            p.missing.length ? '缺少素材 · ' + p.missing.join('、') : '',
            p.learned ? '参考了以往经验' : '',
            ...p.attempts.map(a => a.method + ' ' + (outcomes[a.result] || '待核实'))
        ].filter(Boolean).join(' · '))
    ];
}

const origin = {rehearsal:'练习迁移', explore:'自主探索', reuse:'复用', transfer:'迁移', repair:'自主修复',
    revalidate:'版本复核', correct:'已纠正', failed:'验证未通过'};
const levels = {candidate:'待复验',verified:'已验证',recheck:'需重新核实'};

export function softwareLines(item) {
    return [
        item.application + ' · ' + item.goal + (item.training ? ' · 隔离练习' : ''),
        (levels[item.level] || levels.recheck) + ' · ' + (origin[item.origin] || '待复核') + ' · ' + item.evidence + ' 次证据',
        item.proof, item.steps.join(' → '),
        '上次观察 ' + item.observations + ' 次，操作 ' + item.attempts + ' 步，复用 ' + item.reused + ' 步，修复 ' + item.repairs + ' 步'
    ].filter(Boolean);
}

export function studyApps(inventory = [], query = '') {
    const rank = {ready:0, busy:1, blocked:2};
    const filter = query.trim().toLowerCase();
    return inventory.filter(item => item.application.toLowerCase().includes(filter))
        .sort((a, b) => (rank[a.state] ?? 3) - (rank[b.state] ?? 3))
        .map(item => item.application + ' · ' + item.detail + (item.lab ? '｜' + item.lab : '') +
            (item.next_step && ![item.lab,item.detail].includes(item.next_step) ? '｜' + item.next_step : ''));
}

export function studyLines(study) {
    const summary = '可隔离练习 ' + study.ready + ' 个应用 · 已验证 ' + study.verified + ' 项操作';
    const plans = study.plans.map(p => p.application + ' · ' + p.goal + '｜' + p.reason);
    const recent = study.recent.map(r => {
        const date = new Date(r.at);
        const time = Number.isFinite(+date) ?
            date.toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}) + ' · ' : '';
        return time + r.application + ' · ' + r.goal + '｜' + r.result + (r.explanation ? ' · ' + r.explanation : '');
    });
    return [study.reason, summary, ...plans, ...recent];
}

export function labLines(lab) {
    if (!lab) return [];
    return [
        Math.floor(lab.seconds/60) + ' 分 ' + lab.seconds%60 + ' 秒 / ' + lab.minutes + ' 分钟',
        '复验结果仅适用于虚拟 Mac，正式任务仍需单独核实。' + (lab.preparing?.length ? ' 另有 ' + lab.preparing.length + ' 个环境按需构建。' : ''),
        ...lab.skills.map(item => [
            item.application, item.goal, levels[item.level] || levels.recheck,
            item.evidence + ' 次证据', item.repaired ? '已修复' : null
        ].filter(Boolean).join(' · '))
    ];
}

function virtualLab(study, ui, run, bar, note) {
    const {el, button, confirmButton, api} = ui;
    const lab = study.lab;
    const card = el('article', undefined, 'software-method study-progress learning-lab');
    const [time, explanation, ...skillLines] = labLines(lab);
    const progress = el('progress');
    progress.setAttribute('aria-label','今日虚拟机练习时间');
    progress.max = Math.max(1,lab.minutes * 60);
    progress.value = lab.seconds;
    card.append(bar(el('strong','独立练习 · 虚拟 Mac'), el('span',time,'software-evidence')), progress,
        note(lab.reason), note(lab.ready + ' 个应用具备条件 · ' + lab.verified + ' 项通过隔离复验'));
    const settings = el('details');
    settings.append(el('summary','时间与资源'),note('仅在空闲时练习。通话和正式任务优先，不占日常自主活动额度。'));
    const select = el('select');
    select.setAttribute('aria-label','虚拟机每日练习时长');
    for (const value of new Set([0,15,30,60,90,120, lab.minutes])) {
        const opt=el('option',value ? '每天 ' + value + ' 分钟' : '关闭虚拟机练习');
        opt.value=String(value);
        select.append(opt);
    }
    select.value=String(lab.minutes);
    settings.append(bar(select,button('保存时长',()=>run(async()=>{
        const minutes = Number(select.value);
        const receipt = await api('home/software/study','PUT',{revision:study.revision,enabled:study.enabled,minutes});
        if (receipt.revision !== study.revision+1 || receipt.minutes !== minutes) throw new Error('study_state_changed');
        return minutes ? '已更新虚拟机练习时长。' : '已关闭虚拟机练习。';
    }),'secondary')));
    card.append(settings);
    const section=(title,items)=>{
        if (!items.length) return;
        const group=el('details');
        group.append(el('summary', title + ' · ' + items.length), ...items.map(note));
        card.append(group);
    };
    if (lab.coverage) card.append(note('待核实或暂停 ' + lab.coverage.waiting + ' · 尚无环境 ' + lab.coverage.unavailable));
    for (const item of lab.assistance || []) {
        const group = el('details');
        const resolve = op => run(async()=>{
            if (!/^[a-zA-Z0-9_-]{1,64}$/.test(item.id)) throw new Error('invalid_id');
            const receipt = await api('home/software/lab/'+item.id+'/'+op,'POST',{revision:item.revision});
            if (!receipt.ok) throw new Error('unverified');
            return op === 'retry' ? '已交给空闲调度重新核实。' : '这个应用保持暂停。';
        });
        const choices = [button('已处理，重新排队',()=>resolve('retry'),'secondary')];
        if (!item.dismissed) choices.push(button('保持暂停',()=>resolve('dismiss'),'secondary'));
        group.append(el('summary',item.application+(item.dismissed ? ' · 已暂停' : ' · 需要处理')),
            note(item.detail),note('复检只会重新排队，不会更改系统权限。'),bar(...choices));
        card.append(group);
    }
    section('可练习的应用', lab.applications);
    section('按需构建的环境', lab.preparing || []);
    section('自主课程', lab.plans.map(p => p.application+' · '+p.goal+'｜'+p.reason));
    section('练习回顾', lab.recent.map(p => p.application+' · '+p.goal+'｜'+p.detail));
    lab.skills.forEach((skill,index)=>{
        const entry=el('details');
        const change = op => run(async()=>{
            if (!/^[a-zA-Z0-9_-]{1,64}$/.test(skill.id)) throw new Error('invalid_id');
            const receipt=await api('home/software/lab/'+skill.id+'/'+op,'POST',{revision:skill.revision});
            if (!receipt.ok) throw new Error('unverified');
            return op==='forget' ? '已遗忘并排除这项练习。' : '已停用旧方法，下次从头探索。';
        });
        entry.append(el('summary',skillLines[index]),note(skill.reason+' · '+skill.steps.join(' → ')),
            bar(confirmButton('纠正','重新探索','清除旧方法及依赖的迁移记录。',()=>change('correct'),'secondary'),
                confirmButton('遗忘','不再练习此项','同时清除依赖的迁移记录。',()=>change('forget'))));
        card.append(entry);
    });
    card.append(note(explanation));
    return card;
}

function softwarePanel({section, note, select, input, bar, ui}) {
    const {el, api, button, confirmButton} = ui;
    const group = section('软件技能');
    group.classList.add('software-center');
    const output = el('div'), message = note('');
    message.setAttribute('role', 'status');
    let busy = false;
    const run = async change => {
        if (busy) return false;
        busy = true;
        refresh.disabled = true;
        message.textContent = change ? '正在核对…' : '正在读取技能…';
        try {
            const result = change ? await change() : '';
            const data = await api('home/software');
            output.replaceChildren();
            message.textContent = result || '';
            if (data.study) {
                const study = data.study;
                const box = el('article', undefined, 'software-method study-progress');
                const progress = el('progress');
                progress.max = Math.max(1, study.limit);
                progress.value = study.used;
                progress.setAttribute('aria-label', '今日空闲练习次数');
                const [reason, summary, ...lines] = studyLines(study);
                const toggle = button(study.enabled ? '暂停空闲学习' : '恢复空闲学习', () => run(async () => {
                    const changed = await api('home/software/study', 'PUT', {
                        revision:study.revision, enabled:!study.enabled
                    });
                    if (changed.enabled !== !study.enabled || changed.revision !== study.revision + 1)
                        throw new Error('study_state_changed');
                    return changed.enabled ? '已恢复，将在空闲时核对条件。' : '已暂停，不影响手动练习。';
                }), 'secondary');
                box.append(bar(el('strong', study.lab ? '本机临时资料练习' : '技能成长'), toggle),
                    note('今日练习 ' + study.used + ' / ' + study.limit + ' · ' + summary), progress, note(reason));
                const addList = (title, items) => {
                    if (!items.length) return;
                    const details = el('details');
                    details.append(el('summary', title + ' · ' + items.length));
                    for (const line of items) details.append(note(line));
                    box.append(details);
                };
                addList('下一步计划', lines.slice(0, study.plans.length));
                addList('最近练习', lines.slice(study.plans.length));
                if (study.inventory?.length) {
                    const apps = el('details'), list = el('div', undefined, 'study-apps');
                    const search = el('input');
                    search.type = 'search';
                    search.placeholder = '搜索应用名称';
                    search.setAttribute('aria-label', search.placeholder);
                    const render = () => {
                        const items = studyApps(study.inventory, search.value);
                        list.replaceChildren(...(items.length ? items : ['没有匹配的应用']).map(line => note(line)));
                        list.scrollTop = 0;
                    };
                    search.addEventListener('input', render);
                    apps.addEventListener('toggle', () => { if (apps.open) render(); });
                    apps.append(el('summary', '应用练习条件 · ' + study.inventory.length), search, list);
                    box.append(apps);
                }
                box.append(note('只用临时资料练习，换样本复验后才标为已验证。'));
                output.append(box);
                if (study.lab) output.append(virtualLab(study,ui,run,bar,note));
            }
            if (data.desktop?.running || data.desktop?.paused || !data.latest) {
                if (data.desktop) output.append(note(data.desktop.summary));
            } else output.append(note('上次练习 · ' + data.latest));
            if (data.active && data.applications.length && !data.desktop?.paused) {
                const fields = el('fieldset');
                fields.append(el('legend', '新练习'));
                if (!data.learning) fields.append(note('学习已关闭。本次操作不会产生新技能。'));
                const app = select(fields, '应用', Object.fromEntries([['', '请选择应用'], ...data.applications.map(a => [a,a])]));
                const goal = select(fields, '目标', data.goals);
                const suggestion = note('');
                const suggest = () => {
                    const name = data.recommended?.[goal.value];
                    suggestion.textContent = name ? '根据已验证的方法，建议使用 ' + name + '。' : '';
                };
                goal.addEventListener('change', suggest);
                suggest();
                fields.append(suggestion);
                const term = input(fields, '公开关键词、标题或栏目');
                term.maxLength = 80;
                term.autocomplete = 'off';
                term.spellcheck = false;
                const submit = button('提交练习', () => {
                    if (!app.value || !term.value.trim()) {
                        message.textContent = '请选择应用并填写目标。';
                        return false;
                    }
                    const request = {application: app.value, goal: goal.value, subject: term.value.trim()};
                    return run(async () => {
                        const task = await api('home/software/practice', 'POST', request);
                        if (task.status === 'awaiting_approval' && ui.requests) await ui.requests.open();
                        return task.status === 'queued' ? '已排队，等待空闲。' : '请在求助中核对本次操作。';
                    });
                });
                fields.append(note('搜索词可能发送给目标应用，请勿输入账号、口令或私人资料。'), submit);
                output.append(fields);
            } else output.append(note(data.desktop?.paused ? '已接管 Mac。可在桌面操作区解除接管。' :
                '请核实居家活动、桌面操作和 Mac 应用授权范围。'));
            if (!data.skills.length) output.append(note('还没有通过验证的操作记录。'));
            for (const item of data.skills) {
                const [title, state, ...lines] = softwareLines(item);
                const row = el('article', undefined, 'software-method');
                const edit = (op, success) => run(async () => {
                    await api('home/software/' + encodeURIComponent(item.id) + '/' + op, 'POST', {revision:item.revision});
                    return success;
                });
                row.append(bar(el('strong', title), el('span', state, 'software-evidence')), ...lines.map(note), bar(
                    confirmButton('纠正', '停用这个方法', '丢弃旧步骤及迁移副本。下次练习将重新探索。', () => edit('correct','下次将重新探索。'), 'secondary'),
                    confirmButton('遗忘', '遗忘该技能', '同时清除依赖它的迁移副本。保留任务历史。', () => edit('forget','已遗忘该方法。'))));
                output.append(row);
            }
        } catch {
            output.replaceChildren();
            message.textContent = '未能核实，请检查后端版本和任务记录后再试。';
            return false;
        } finally {
            refresh.disabled = false;
            busy = false;
        }
    };
    const refresh = button('查看与刷新技能', () => run(), 'secondary');
    group.append(refresh, message, output);
}

export async function homePanel(ui, config) {
    const {el, api, panel, button, confirmButton, controlLabel, validateFields} = ui;
    const home = panel('Fairy 的家');
    home.classList.add('home-panel');
    const note = text => el('p', text, 'muted');
    const bar = (...items) => {
        const div = el('div', undefined, 'button-row');
        div.append(...items);
        return div;
    };
    const input = (group, label, tag = 'input', options = {}) => {
        const item = el(tag);
        controlLabel(label, item, group, options);
        return item;
    };
    const check = (group, label, value) => {
        const box = el('input');
        box.type = 'checkbox';
        box.checked = value;
        const row = el('label', undefined, 'check');
        row.append(box, el('span', label));
        group.append(row);
        return box;
    };
    const number = (group, label, value, min, max) => {
        const item = input(group, label);
        Object.assign(item, {type: 'number', min, max, value, required: true});
        return item;
    };
    const select = (group, label, values) => {
        const item = input(group, label, 'select');
        for (const [value, name] of Object.entries(values)) item.append(new Option(name, value));
        return item;
    };
    const section = (label, open = false) => {
        const area = el('details', undefined, 'record-disclosure');
        area.open = open;
        area.append(el('summary', label));
        home.append(area);
        return area;
    };

    // Stop stays usable while an action or a media import is in flight.
    const stop = button('立即停止', async () => {
        await api('home/stop', 'POST');
        await ui.refresh();
    }, 'danger');
    const reload = button('刷新家中状态', ui.refresh, 'secondary');
    const toolbar = bar(stop, reload);
    if (ui.requests) toolbar.append(button('查看求助与授权', () => ui.requests.open(), 'secondary'));
    home.append(toolbar);
    let state, contact;
    try {
        [state, contact] = await Promise.all([api('home/status'), api('initiative/preferences')]);
    } catch {
        home.append(note('暂时读不到家庭设置。请检查后端版本和主人登录状态。'));
        return home;
    }

    const prefs = state.preferences;
    const active = prefs.enabled && state.same_machine;
    const env = state.environment;
    const status = !state.same_machine ? '已换机，重新授权前不会执行' :
        !active ? '未启用' : prefs.autonomous ? '可自主活动' : '只听你的指令';
    home.append(el('h3', status), note(state.directory),
        note([env.system, env.architecture, env.cores + ' 核', '可用内存 ' + env.memory_mib + ' MiB',
            '可用空间 ' + env.free_mib + ' MiB', env.gui ? '有桌面会话' : '无桌面会话'].join(' · ')));
    if (state.desktop) desktopPanel({ui, home, note}, state.desktop);

    if (active) {
        const plans = section('资源规划与验证');
        const output = el('div');
        const refresh = button('核实当前资源', async () => {
            refresh.disabled = true;
            output.replaceChildren(note('正在核实…'));
            try {
                output.replaceChildren(...resourceLines(await api('home/resources')).map(note));
            } catch {
                output.replaceChildren(note('暂时无法核实，请稍后重试。'));
            } finally {
                refresh.disabled = false;
            }
        }, 'secondary');
        plans.append(refresh, output);
        softwarePanel({section, note, select, input, bar, ui});
    }

    const update = async (path, method = 'POST', data) => {
        const result = await api('home/' + path, method, data);
        if (home.isConnected) await ui.refresh();
        return result;
    };

    const settings = section('我的日常与性格', !active);
    const enabled = check(settings, '启用居家活动', active);
    const autonomous = check(settings, '允许自主活动', active && prefs.autonomous);
    const autoLearn = check(settings, '自动学习', active && prefs.auto_learn);
    settings.append(note('同时允许自主活动后，Fairy 可以从生活空间里获准的书籍和影音中收录并学习资料。'));
    const localChoice = check(settings, '让本机模型在相近的兴趣中选择', prefs.local_choice);
    const desktop = check(settings, '允许操作这台 Mac 的桌面', active && prefs.desktop_enabled);
    settings.append(note('允许桌面操作后，Fairy 可在设备授权范围内打开应用、核对窗口及执行限定按键。自行安排时会避开静默时段和正在使用的桌面。'));
    settings.append(note('已登记的应用 · ' + (config.mac_execute && config.mac_allowed_apps?.join('、') || '请先到“授权范围”配置并保存')));
    const style = select(settings, '表达习惯', {curious: '好奇爱钻研', quiet: '安静简洁', playful: '俏皮，有点小脾气'});
    style.value = prefs.temperament;
    const limits = el('div', undefined, 'home-grid');
    const interval = number(limits, '最短间隔（分钟）', prefs.interval_minutes, 10, 1440);
    const daily = number(limits, '每天最多自主活动（次）', prefs.daily_limit, 0, 48);
    const choices = el('div', undefined, 'home-grid');
    settings.append(limits, note('勾选允许的活动。兴趣从 0 到 5，0 代表只在你明确要求时执行。通用应用操作只接受手动请求。'), choices);
    const boxes = {}, weights = {};
    for (const [kind, label] of Object.entries(activities)) {
        const cell = el('div');
        boxes[kind] = check(cell, label, prefs.activities.includes(kind));
        if (kind !== 'desktop') weights[kind] = number(cell, label + '兴趣', prefs.interests[kind] ?? 3, 0, 5);
        choices.append(cell);
    }
    settings.append(button('保存居家设置', async () => {
        const selected = Object.keys(boxes).filter(k => boxes[k].checked);
        if (!selected.length) {
            ui.showToast('请至少选择一种活动。');
            return false;
        }
        for (const control of [interval, daily, ...Object.values(weights)]) {
            if (!control.reportValidity()) return false;
        }
        await update('preferences', 'PUT', {
            revision: prefs.revision, enabled: enabled.checked, autonomous: enabled.checked && autonomous.checked,
            auto_learn: enabled.checked && autoLearn.checked, local_choice: localChoice.checked,
            desktop_enabled: enabled.checked && desktop.checked, activities: selected, temperament: style.value,
            daily_limit: daily.valueAsNumber, interval_minutes: interval.valueAsNumber,
            interests: Object.fromEntries(Object.entries(weights).map(([k, w]) => [k, w.valueAsNumber]))
        });
    }));

    const contactArea = section('求助与安静时段');
    const allow = check(contactArea, '允许 Fairy 主动发消息', contact.enabled);
    const frequency = select(contactArea, '联系频率', {limited: '固定上限', adaptive: '按近期互动调整'});
    frequency.disabled = !['limited', 'adaptive'].includes(contact.contact_mode);
    frequency.value = frequency.disabled ? 'limited' : contact.contact_mode;
    if (frequency.disabled) contactArea.append(note('更新后端后可选择联系频率。'));
    const hint = note(contactFrequencyHint(frequency.value, contact));
    hint.setAttribute('aria-live', 'polite');
    frequency.addEventListener('change', () => {
        hint.textContent = contactFrequencyHint(frequency.value, contact);
    });
    contactArea.append(hint);
    if (contact.daily_limit === 0 || contact.weekly_limit === 0) {
        contactArea.append(note('当前每日或每周上限为 0，两种模式都不会主动发消息。'));
    }
    const share = check(contactArea, '分享自主活动中的发现', contact.share_experiences ?? false);
    contactArea.append(note('分享需要同时开启主动消息和自主活动。关闭主动消息后仍可在「求助与授权」查看。'));
    const quiet = Object.hasOwn(quietModes, contact.quiet_mode) ? select(contactArea, '安静模式', quietModes) : null;
    const quietHint = note('');
    if (quiet) {
        quiet.value = contact.quiet_mode;
        quietHint.setAttribute('aria-live', 'polite');
        contactArea.append(quietHint, note('安静时段按北京时间计算。所有模式都遵守暂停和防连发设置，' +
            '不影响你设置的定时提醒，也不会开启手机推送。'));
    } else {
        contactArea.append(note('两种模式都遵守安静时段（北京时间）和暂停设置。'));
    }
    const hours = ['quiet_start', 'quiet_end'].map((key, i) => {
        const item = input(contactArea, i ? '结束静默' : '开始静默');
        Object.assign(item, {type: 'time', required: true, value: contact[key]});
        return item;
    });
    if (quiet) {
        const updateQuiet = () => {
            quietHint.textContent = quietHints[quiet.value];
            for (const item of hours) item.disabled = quiet.value === 'off';
        };
        quiet.addEventListener('change', updateQuiet);
        updateQuiet();
    }
    const contactValues = () => ({
        enabled: allow.checked, share_experiences: share.checked,
        quiet_mode: quiet?.value,
        quiet_start: hours[0].disabled ? contact.quiet_start : hours[0].value,
        quiet_end: hours[1].disabled ? contact.quiet_end : hours[1].value,
        contact_mode: frequency.disabled ? undefined : frequency.value
    });
    const initialContact = contactValues();
    contactArea.append(button('保存联系设置', async () => {
        if (!hours.every(item => item.disabled || item.reportValidity())) return false;
        const changes = Object.fromEntries(Object.entries(contactValues())
            .filter(([key, value]) => initialContact[key] !== value));
        if (!Object.keys(changes).length) {
            ui.showToast('联系设置没有变化。');
            return false;
        }
        await api('initiative/preferences', 'PATCH', changes);
        await ui.refresh();
    }));
    if (!active) return home;

    const run = async args => {
        const item = await update('actions', 'POST', args);
        const ok = item.status === 'completed' && !item.verification?.includes('unverified');
        ui.showToast(activitySummary(item) || receipt(item), ok ? 'success' : 'error');
        return false;
    };
    if (state.day) {
        const day = el('div', undefined, 'home-day');
        const mode = !prefs.autonomous ? '按指令活动' : state.day.quiet ? '静默中' :
            !state.day.remaining ? '今日额度已用完' : '可自主安排';
        day.append(el('strong', '今天 · ' + mode),
            el('span', '自主活动 ' + state.day.used + ' / ' + prefs.daily_limit + ' 次'),
            ui.requests?.summary || el('span', state.help.length ? state.help.length + ' 件事需要你帮忙' : '没有待处理的求助'));
        home.append(day);
    }
    const quick = bar();
    if (prefs.activities.includes('game')) quick.append(button('玩一局消星棋', () => run({activity: 'game'})));
    if (prefs.activities.includes('read')) quick.append(button('读一本书', () => run({activity: 'read'})));
    if (prefs.desktop_enabled && prefs.activities.includes('douyin')) {
        quick.append(button('打开抖音', () => run({activity: 'douyin'})));
    }
    home.append(quick);
    const controlsUI = {ui, section, bar, note, input, select, check};
    const panels = [];
    if (prefs.activities.includes('game')) panels.push(matchPanel(controlsUI));
    if (prefs.desktop_enabled && prefs.activities.includes('douyin')) feedPanel({...controlsUI, state, run});
    if (prefs.desktop_enabled && prefs.activities.includes('desktop')) panels.push(wechatPanel(controlsUI));
    await Promise.all(panels);
    if (prefs.desktop_enabled) {
        const desk = section('桌面操作');
        desk.append(note('请保持目标应用在前台。输入只允许固定的播放器控制、翻页、游戏方向键和计算器按键。'));
        const activity = select(desk, '使用场景', Object.fromEntries(prefs.activities.map(k => [k, activities[k]])));
        const application = select(desk, '目标应用', {'': '自动匹配', ...Object.fromEntries((config.mac_allowed_apps || []).map(k => [k, k]))});
        const command = select(desk, '执行动作', {});
        const key = select(desk, '计算器按键', Object.fromEntries([...Array.from('0123456789+-×÷=.'), 'AC'].map(k => [k, k])));
        const toggle = () => { key.closest('label').hidden = command.value !== 'click'; };
        const draw = () => {
            command.replaceChildren(...['open', 'observe', ...controls[activity.value]].map(k => new Option(actions[k], k)));
            toggle();
        };
        activity.addEventListener('change', draw);
        command.addEventListener('change', toggle);
        draw();
        desk.append(button('执行一次', async () => {
            if (activity.value === 'desktop' && !application.value) {
                ui.showToast('请指定一个已授权应用。');
                return false;
            }
            return run({activity: activity.value, action: command.value, application: application.value,
                control: command.value === 'click' ? key.value : ''});
        }));
    }

    const recent = state.recent;
    if (recent.length) {
        const last = recent[0];
        home.append(el('h3', '最近一次 · ' + receipt(last)), el('p', activitySummary(last) || '正在执行…'), note(last.reason));
        if (last.wish) home.append(note('当时的想法 · ' + last.wish));
        if (last.lesson) home.append(note(last.lesson));
        if (last.observation) home.append(note(last.observation));
        const log = section('查看活动与调整偏好');
        for (const item of recent) {
            const row = el('article', undefined, 'memory-row');
            row.append(el('h3', activities[item.activity] + ' · ' + receipt(item)),
                note(new Date(item.created_at).toLocaleString() + ' · ' + item.reason), el('p', activitySummary(item) || '处理中…'));
            if (item.wish) row.append(note(item.wish));
            if (item.lesson) row.append(note(item.lesson));
            if (item.status === 'completed') {
                row.append(note('当前反馈 ' + (state.feedback[item.activity] ?? 0)),
                    bar(...[['多做', 2], ['少做', -2], ['重置偏好', 0]].map(([name, score]) =>
                        button(name, () => update('actions/' + item.id + '/feedback', 'POST', {score}), 'secondary'))));
            }
            log.append(row);
        }
    }

    const compartment = await spacePanel({ui, home, bar, note, section, select, input, check, update});
    if (!compartment) return home;
    const {space, path, payload, original, sharing, canSearch, canImport} = compartment;
    state = {...state, ...compartment.state};
    const context = {...controlsUI, state, space, update};
    await Promise.all([
        space === 'life' && lifePanel(context),
        continuityPanel(context),
        canImport && clipPanel(context),
        gapPanel(context),
        studyPanel(context),
        canSearch && comparePanel(context),
        mediaPanel(context),
    ]);
    if (canImport) {
        const title = input(home, '笔记标题', 'input', {required: true, maxChars: 160});
        const text = input(home, '笔记正文', 'textarea', {required: true, maxChars: 256000, rows: 3});
        home.append(note('同名笔记会更新版本，只检索当前版本。'), button('收录笔记', async () => {
            if (!validateFields(title, text)) return false;
            await update('knowledge', 'POST', payload({title: title.value, text: text.value}));
        }));
        const article = section('收录公开网页');
        const webTitle = input(article, '网页标题', 'input', {required: true, maxChars: 160});
        const url = input(article, '公开网页地址', 'input', {required: true, maxChars: 2000});
        url.type = 'url';
        article.append(note('只读取授权域名的公开 HTTPS 正文。请使用不含查询参数的文章原址。视频、登录页和跳转短链请改用有权处理的原文件。'),
            button('收录网页', async () => {
                if (!validateFields(webTitle, url) || !url.reportValidity()) return false;
                await update('knowledge/link', 'POST', payload({title: webTitle.value, url: url.value}));
            }));
    }

    if (space === 'life' && canSearch) {
        const topics = section('专题草稿与批注');
        topics.append(note('草稿从当前有效的原文中提取。手写批注单独保存，原文撤回后请自行检查批注和已下载的副本。'));
        const showTopic = async id => {
            const endpoint = 'home/topics/' + id;
            const topic = await api(endpoint);
            const body = el('div', undefined, 'home-original');
            const notes = input(body, '手写批注', 'textarea', {maxChars: 16000, rows: 5});
            notes.value = topic.notes;
            notes.dispatchEvent(new Event('input'));
            const download = el('a', '导出 Markdown', 'button button-secondary');
            download.href = '/v2/' + endpoint + '/export';
            download.download = 'fairy-' + id + '.md';
            body.append(bar(button('保存批注', async () => {
                if (!validateFields(notes)) return false;
                const saved = await api(endpoint + '/notes', 'PUT', {revision: topic.revision, notes: notes.value});
                topic.revision = saved.revision;
            }), download), el('h3', '自动草稿'));
            if (!topic.draft.length) body.append(note('还没有相关的原文。'));
            for (const change of topic.changes.filter(item => item.previous_version)) {
                body.append(note(change.title + ' 已从第 ' + change.previous_version + ' 版更新到第 ' + change.version + ' 版。'));
            }
            for (const item of topic.draft) {
                body.append(el('h4', item.title + ' · 第 ' + item.version + ' 版'), note(item.location), el('p', item.quote));
            }
            ui.openDialog(topic.title, body, {variant: 'drawer', dismissOnBackdrop: false});
        };
        topics.append(bar(button('主动联系', () => showTopic('initiative'), 'secondary'),
            button('记忆与遗忘', () => showTopic('memory'), 'secondary')));
    }

    const library = section('最近收录 · ' + state.knowledge.length + ' 条');
    if (state.knowledge.length) library.append(note('共享只允许其他空间在智能研读时引用当前版本。更新或撤回资料后，共享随之失效。'));
    for (const item of state.knowledge) {
        const row = el('article', undefined, 'memory-row');
        row.append(bar(el('span', item.title + ' · 第 ' + item.version + ' 版'), original(item.id),
            confirmButton('撤回', '撤回这份知识', '将移除检索结果和关联引用。保留原文件、版本号和既有备份。',
                () => update(path('knowledge/' + item.id), 'DELETE'))), sharing(item.id));
        if (item.coverage) row.append(note(item.coverage));
        library.append(row);
    }
    const shelf = section('书房与影音 · ' + state.sources.length + ' 份');
    if (canImport) {
        shelf.append(note('书籍上限 8 MiB，影音上限 128 MiB。音视频分析限 64 MiB、5 分钟以内。请先上传，再点击收录。'));
        const type = select(shelf, '存放位置', {read: '书房', music: '音乐', video: '视频'});
        const file = input(shelf, '本地文件');
        file.type = 'file';
        file.required = true;
        shelf.append(button('上传到家中', async () => {
            if (!file.reportValidity()) return false;
            const endpoint = 'shelf/' + type.value + '?filename=' + encodeURIComponent(file.files[0].name);
            await update(path(endpoint), 'POST', file.files[0]);
        }));
    }

    for (const item of state.sources) {
        const row = bar(el('span', item.title));
        if (canImport) row.append(button('收录到知识库', () => update(path('knowledge/import/' + item.id))));
        if (space === 'life' && prefs.activities.includes(item.kind) && (item.kind === 'read' || prefs.desktop_enabled)) {
            row.append(button(activities[item.kind], () => run({activity: item.kind, source: item.id}), 'secondary'));
            if (item.kind === 'read' && prefs.desktop_enabled) {
                row.append(button('用阅读器打开', () => run({activity: 'read', action: 'open', source: item.id}), 'secondary'));
            }
        }
        shelf.append(row);
    }
    await growthPanel({ui, home, space, state, bar, note, section, select, input, check, update});
    home.append(button('同步分类目录', () => update('sync'), 'secondary'));
    return home;
}
