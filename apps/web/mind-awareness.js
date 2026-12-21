import {displayTime} from './display-time.js';
import {linkSection} from './workspace.js';

const ongoing = new Set(['待授权', '待补充', '待确认', '受阻', '待复核', '待核实', '已错过']);

function badge(el, state) {
    const tag = el('span', state, 'mind-state');
    if (ongoing.has(state) || ['需授权','需核实','有条件','已暂停','降低优先级'].includes(state)) tag.classList.add('attention');
    if (['受阻','暂不可用','已错过'].includes(state)) tag.classList.add('blocked');
    return tag;
}

function renderTasks(ui, root, {awareness:{tasks, overview, judgment}, seeds}, focus, previous, locate) {
    const {el, mindBrowsing:state} = ui;
    const panel = ui.panel('心光与心流', root);
    const lead = el('div', undefined, 'awareness-focus');
    lead.append(el('small', !focus && previous ? '上一轮心光' : '当前焦点'),
        el('h3', focus?.title || previous || '暂无心光记录'));
    if (focus?.reason) lead.append(el('p', focus.reason));
    if (focus && previous) lead.append(el('p', '上一轮心光 · ' + previous));
    panel.append(lead);
    if (judgment) {
        const {focus, approach, basis, uncertainty, next_step, seed_ids} = judgment;
        const review = el('section', undefined, 'mind-judgment');
        review.append(el('h3', '最近一次判断'), el('strong', focus), el('p', [approach, ...basis].filter(Boolean).join(' · ')));
        if (uncertainty) review.append(el('p', uncertainty, 'mind-state attention'));
        if (next_step) review.append(el('p', '下一步 · ' + next_step));
        for (const seed of seeds.filter(s => seed_ids.includes(s.id) && s.kind === 'tendency_seed')) {
            const link = el('button', '查看依据 · ' + seed.statement, 'flow-choice');
            link.type = 'button';
            link.onclick = () => locate(seed.id);
            review.append(link);
        }
        panel.append(review);
    }
    if (overview.length) {
        const list = el('ul', undefined, 'awareness-tasks');
        for (const {state,title,detail,next_step} of overview) {
            const row = el('li');
            const head = el('div', undefined, 'awareness-heading');
            head.append(el('strong', title), badge(el, state));
            row.append(head, el('p', detail), el('p', next_step, 'muted'));
            list.append(row);
        }
        panel.append(el('h3', '当前进展'), list);
    }
    const header = el('div', undefined, 'awareness-heading');
    header.append(el('h3', '近期任务'));
    const toggle = el('button', '只看待续', 'flow-choice');
    toggle.type = 'button';
    if (tasks.length) header.append(toggle);
    const list = el('ol', undefined, 'awareness-tasks');
    list.setAttribute('aria-live', 'polite');
    panel.append(header, list);
    const render = () => {
        toggle.setAttribute('aria-pressed', String(!!state.ongoingOnly));
        list.replaceChildren();
        for (const task of tasks) {
            if (state.ongoingOnly && !ongoing.has(task.state)) continue;
            const item = el('li');
            const head = el('div', undefined, 'awareness-heading');
            head.append(badge(el, task.state));
            const date = new Date(task.updated_at);
            if (task.updated_at && Number.isFinite(date.getTime())) {
                const stamp = el('time', displayTime(date));
                stamp.dateTime = date.toISOString();
                head.append(stamp);
            }
            item.append(head, el('strong', task.title));
            if (task.detail) item.append(el('p', task.detailLabel + ' · ' + task.detail));
            list.append(item);
        }
        if (!list.childElementCount) list.append(el('li', state.ongoingOnly ? '暂无待续任务' : '暂无近期任务', 'muted'));
    };
    toggle.onclick = () => { state.ongoingOnly = !state.ongoingOnly; render(); };
    render();
}

const management = {
    knowledge:['知识空间', 'mac',3], desktop:['桌面授权', 'mac',1], initiative:['联系设置','mac',3],
    briefings:['新闻偏好','evolution',2], learning:['成长设置','evolution',2], memory:['记忆审阅','memories',0,'memory'],
    voice_call:['语音通话','duplex',0], reminders:['查看提醒','cards',0]
};

function validReport(report) {
    const text = s => typeof s === 'string' && !!s.trim();
    const strings = arr => Array.isArray(arr) && arr.every(text);
    return text(report?.checked_at) && Number.isFinite(Date.parse(report.checked_at)) &&
        Array.isArray(report.items) && report.items.length &&
        new Set(report.items.map(item => item?.key)).size === report.items.length &&
        report.items.every(item => text(item?.key) && /^[a-z][a-z0-9_]{0,63}$/.test(item.key)
            && text(item.label) && text(item.state) && typeof item.detail === 'string' && text(item.next_step)
            && strings(item.related) && strings(item.evidence));
}

function renderCapabilities(ui, root, capabilities, locate) {
    const {el, mindBrowsing:state, viewSignal} = ui;
    const panel = ui.panel('能力与权限', root);
    panel.classList.add('awareness-capabilities');
    const heading = el('div', undefined, 'awareness-heading');
    panel.prepend(heading);
    heading.append(panel.querySelector('h2'));
    if (!capabilities.length) {
        panel.append(el('p', '暂无已登记的能力', 'muted'));
        return;
    }
    const filter = el('select'), notice = el('p', '', 'muted'), list = el('ul', undefined, 'awareness-abilities');
    filter.setAttribute('aria-label', '按能力状态筛选');
    notice.setAttribute('role', 'status');
    const controls = el('div', undefined, 'button-row');
    const refresh = ui.button('重新核实', () => check(), 'secondary');
    controls.append(filter, refresh);
    heading.append(controls);
    panel.append(notice, list);
    let busy = false, epoch = 0;
    const active = () => !viewSignal.aborted && root.isConnected;
    const endpoint = 'cognition/capabilities';
    const existing = new Map(capabilities.map(item => [item.id,item]));
    function display(rows, message) {
        const revision = ++epoch;
        notice.textContent = message;
        const counts = new Map();
        for (const item of rows) counts.set(item.state, (counts.get(item.state) || 0) + 1);
        filter.replaceChildren();
        const option = (title,value) => filter.append(Object.assign(el('option',title),{value}));
        option('全部状态 · ' + rows.length,'');
        const managed = rows.filter(item => item.control).length;
        if (managed) option('可直接管理 · ' + managed, '@managed');
        for (const [label, count] of counts) option(label + ' · ' + count,label);
        const keep = counts.has(state.capabilityFilter) || (managed && state.capabilityFilter === '@managed');
        filter.value = keep ? state.capabilityFilter : '';
        filter.onchange = () => {
            state.capabilityFilter = filter.value;
            display(rows,message);
        };
        list.replaceChildren();
        for (const item of rows) {
            if (filter.value === '@managed' ? !item.control : filter.value && filter.value !== item.state) continue;
            const row = el('li');
            const entry = existing.get('awareness:capability:' + item.key);
            const title = el(entry ? 'button' : 'strong', item.label, 'ability-name');
            if (entry) {
                title.type = 'button';
                title.setAttribute('aria-label', '在星图中查看' + item.label);
                title.title = '在星图中查看';
                title.append(ui.icon('mind'));
                title.onclick = () => locate(entry.id);
                Object.assign(entry,{state:item.state,detail:item.detail});
            }
            const description = el('div',undefined,'ability-description');
            description.append(el('p',item.detail));
            const actions = el('div',undefined,'ability-actions');
            const c = item.control;
            if (typeof c?.enabled === 'boolean' && Number.isSafeInteger(c.revision) && c.revision >= 0
                && [c.enable_label,c.disable_label,c.notice].every(s => typeof s === 'string' && s.trim())) {
                const label = c.enabled ? c.disable_label : c.enable_label;
                actions.append(ui.confirmButton(label, label + '？', c.notice, async () => {
                    if (!active() || root.hidden || busy) return false;
                    if (revision !== epoch) {
                        ui.closeDialog();
                        ui.showToast('状态已更新，请重新核对。');
                        return false;
                    }
                    ui.closeDialog();
                    return check({key:item.key, enabled:!c.enabled, revision:c.revision});
                }, c.enabled ? 'danger' : 'secondary'));
            }
            if (Object.hasOwn(management,item.key)) {
                const [label, route, section, key] = management[item.key];
                const link = el('a',label);
                linkSection(link, route, section, key);
                actions.append(link);
            }
            if (item.next_step) description.append(el('p','下一步 · ' + item.next_step,'ability-next'));
            if (item.evidence?.length || item.related?.length) {
                const proof = el('details');
                proof.append(el('summary','核实依据与关联'));
                for (const line of item.evidence || []) proof.append(el('p',line));
                if (item.related.length) proof.append(el('p','可组合 · ' + item.related.join('、')));
                description.append(proof);
            }
            row.append(title, badge(el,item.state), description, actions);
            list.append(row);
        }
    }
    async function check(change) {
        if (busy || !active() || root.hidden) return false;
        busy = true;
        ++epoch;
        filter.disabled = true;
        notice.textContent = change ? '正在提交并核实…' : '正在核实授权和运行条件…';
        list.replaceChildren();
        const read = () => ui.api(endpoint,'GET',undefined,viewSignal);
        let data, result = '';
        try {
            if (change) {
                try {
                    data = await ui.api(endpoint,'POST',change,viewSignal);
                    if (!validReport(data)) throw Error();
                    const current = data.items.find(item=>item.key===change.key)?.control;
                    result = current?.enabled === change.enabled ? '已核实变更。' : '当前设置已有变化。';
                } catch (error) {
                    if (!active()) return false;
                    result = /^409\b/.test(error?.message) ? '设置已变化，请核对后再决定。' : '未确认变更，请核对当前设置。';
                    data = await read();
                }
                if (state.capabilityFilter !== '@managed') state.capabilityFilter = '';
            } else data = await read();
            if (!active()) return false;
            if (!validReport(data)) throw Error();
            const checked = displayTime(new Date(data.checked_at),{seconds:true});
            const ordered = data.items.slice().sort((a,b) => Number(!!b.control) - Number(!!a.control));
            display(ordered, result + '最近核实 · ' + checked + '。手机系统授权请在 iPhone 上核对。');
        } catch (error) {
            if (!active()) return false;
            const legacy = /^404\b/.test(error?.message);
            const rows = legacy ? capabilities.map(({id,title,state,detail,related})=>({
                key:id.slice('awareness:capability:'.length), label:title,state,detail,related
            })) : [];
            display(rows, legacy ? '当前服务仅提供只读快照。' : '暂时无法确认权限，请检查连接和主人授权后重新核实。');
        } finally {
            busy = filter.disabled = false;
        }
        return false;
    }
    const doc = root.ownerDocument;
    if (doc) {
        const observer = new doc.defaultView.MutationObserver(() => { if (!root.hidden) void check(); });
        observer.observe(root,{attributes:true, attributeFilter:['hidden']});
        viewSignal.addEventListener('abort',()=>observer.disconnect(),{once:true});
        doc.addEventListener('visibilitychange',()=>{ if (!doc.hidden) void check(); },{signal:viewSignal});
    }
    // sectionNav sets the initial hidden state at the end of this render.
    queueMicrotask(() => check());
}

function methodRow(ui, {id, revision, goal, method, successes, failures, state, detail, trials, matches}) {
    const {el, viewSignal} = ui;
    const row = el('li', undefined, 'mind-body-row');
    const title = goal + ' · ' + method;
    row.append(el('strong', title), badge(el, state));
    if (detail) row.append(el('p', detail));
    if (trials) row.append(el('p', '工具可用性预判符合 ' + matches + ' / ' + trials + ' 次'));
    const forget = ui.confirmButton('忘记', '忘记这条方法经验？', title, async () => {
        if (forget.disabled || viewSignal.aborted) return false;
        forget.disabled = true;
        let ok = false;
        try {
            const receipt = await ui.api('cognition/methods/' + id, 'POST', {action:'forget', revision}, viewSignal);
            ok = receipt?.ok === true;
        } catch { /* A failed response can still follow a committed write. */ }
        if (viewSignal.aborted) return false;
        ui.closeDialog();
        if (!ok) ui.showToast('操作结果尚未确认，请核对最新记录。', 'error');
        await ui.refresh();
        return ok;
    });
    forget.setAttribute('aria-label', '忘记' + title + '的经验');
    row.append(el('small', '成功 ' + successes + ' 次 · 失败 ' + failures + ' 次'), forget);
    return row;
}

function renderDecisions(el, records) {
    const kinds = {read:'本机读取',compare:'数据对比',search:'公开搜索',format:'整理卡片',review:'重新核实'};
    const states = {verified:'已完成',partial:'部分完成',blocked:'条件不足',disputed:'来源不一致'};
    const stages = {context:'确认上下文',check:'检查条件',read:'读取',verify:'核对来源',
                    desktop:'打开 Mac 浏览器',observe:'观察动态页面',correct:'尝试校正日期',restricted:'遇到访问限制',
                    compute:'计算',search:'搜索',format:'整理'};
    const panel = el('section', undefined, 'panel awareness-decisions');
    panel.append(el('h2', '最近核实过程'));
    for (const item of records) {
        const row = el('details');
        row.append(el('summary', kinds[item.kind] + ' · ' + states[item.state]),
            el('p', item.steps.map(step => stages[step]).join(' → ')));
        const notes = [item.continued && '沿用本话题的目标', item.learned && '根据近期经验调整顺序',
            item.fallback && '尝试了备用方法'].filter(Boolean);
        if (notes.length) row.append(el('small', notes.join('，')));
        const hint = item.state === 'partial' && item.steps.includes('restricted')
            ? '部分页面限制访问，未将受限内容作为依据。'
            : {partial:'请查看原回复中尚未完成的部分。', blocked:'请先核对当前条件和授权。',
            disputed:'来源一致前暂不采用结论，可稍后重新核实。'}[item.state];
        if (hint) row.append(el('p', hint));
        panel.append(row);
    }
    return panel;
}

export function renderAwareness(ui, topology, focus, previous, locate) {
    const {el} = ui;
    const {all, awareness, goals, nodeTitle} = topology;
    const current = focus && {title:nodeTitle(all.get(focus.node_id).record), reason:focus.reason};
    const root = el('div', undefined, 'mind-awareness');
    renderTasks(ui, root, topology, current, previous, locate);
    if (awareness.decisions?.length) root.append(renderDecisions(el, awareness.decisions));
    const facts = el('section', undefined, 'panel awareness-facts');
    const active = goals.filter(g => g.status === 'active' && g.id !== focus?.node_id)
        .map(goal => ({title:'进行中 · ' + nodeTitle(goal)}));
    for (const [label, records, icon] of [
        ['主人的目标与偏好', [...active, ...awareness.owner], 'memories'],
        ['环境与执行回执', awareness.environment, 'world'],
        ['经验与改进', awareness.experiences, 'evolution']
    ]) {
        const heading = el('h2', label);
        heading.prepend(ui.icon(icon));
        if (icon === 'memories') {
            const link = el('a', '记忆审阅');
            link.href = '#memories';
            heading.append(link);
        }
        const list = el('ul');
        for (const record of records) list.append(el('li', record.title));
        if (icon === 'evolution') {
            for (const method of awareness.methods.filter(m => m.goal !== '网页技能')) list.append(methodRow(ui, method));
            const skills = awareness.methods.filter(m => m.goal === '网页技能');
            if (skills.length) {
                list.append(el('li','网页技能 · 每次使用都会重新核对结果','muted'));
                for (const skill of skills) list.append(methodRow(ui, skill));
            }
        }
        if (!list.children.length) list.append(el('li', '暂无记录', 'muted'));
        facts.append(heading, list);
    }
    root.append(facts);
    renderCapabilities(ui, root, awareness.capabilities, locate);
    ui.view.append(root);
    return root;
}

export function renderBody(ui, panel, body) {
    const {el,button,confirmButton} = ui;
    const section = el('section', undefined, 'panel mind-body');
    const header = el('div',undefined,'mind-body-head');
    header.append(el('h2','当前身体与共同经历'),badge(el,body.state));
    section.append(header,el('strong',body.identity+' · '+body.host),el('p',body.health,'muted'));
    const active = body.state === '运行中';
    for (const title of body.senses) section.append(el('p',title));
    if (body.tools.length) section.append(el('p',body.tools.join('。'),'muted'));
    if (active) {
        const camera = el('div',undefined,'mind-camera');
        const clear = () => camera.replaceChildren(button('检查 Mac 外接镜头', async () => { await inspect(); return false; }, 'secondary'));
        async function inspect() {
            camera.replaceChildren(el('p','正在核对设备和系统权限…'));
            try {
                const status = await ui.api('cognition/cameras');
                if (!status.supported || status.permission !== 'granted' || !status.cameras.length) {
                    clear();
                    camera.append(el('p',!status.supported ? '桥接暂不可用。' : status.permission !== 'granted' ?
                        '请在 Mac 系统设置中允许 Fairy 使用摄像头。' : '没有发现外接摄像头。'));
                    return;
                }
                const question = el('input');
                question.type = 'text';
                question.maxLength = 500;
                question.value = '请描述当前镜头中的内容';
                question.setAttribute('aria-label','本次观察的问题');
                camera.replaceChildren(el('p','只在 Mac 确认后取一帧，使用本地模型分析。'), question);
                for (const entry of status.cameras) {
                    camera.append(button(entry.label+' · 看一次', async () => {
                        const text = question.value.trim();
                        if (!text) { question.focus(); return false; }
                        camera.replaceChildren(el('p','等待 Mac 确认本次观察…'));
                        try {
                            const result = await ui.api('cognition/cameras/once','POST',
                                {camera_id:entry.id, revision:status.revision, text});
                            camera.replaceChildren(el('strong',result.source), el('p',result.reply),
                                button('清除此结果',clear,'secondary'));
                        } catch {
                            clear();
                            camera.append(el('p','这次观察未完成，请重新核对设备和许可。'));
                        }
                        return false;
                    },'secondary'));
                }
                camera.append(button('收起', clear, 'secondary'));
            } catch {
                clear();
                camera.append(el('p','镜头状态暂不可用，请核对接管状态和桥接。'));
            }
        }
        clear();
        section.append(camera);
    }
    for (const [name,items] of [['待续目标',body.goals],['共同经历',body.experiences]]) {
        const box = el('div',undefined,'mind-body-list');
        box.append(el('h3',name+' · '+items.length));
        if (!items.length) box.append(el('p',name==='共同经历'?'通话中说「记住这次」，可在这里审阅摘要。':'当前没有待续目标。','muted'));
        for (const item of items) {
            const row = el('div',undefined,'mind-body-row');
            row.append(el('strong',item.title),badge(el,item.state),el('p',item.detail));
            box.append(row);
            if (!active) continue;
            const act = async (action,title) => {
                await ui.api('cognition/continuity/'+encodeURIComponent(item.id),'POST',
                    {action, title, revision:item.revision});
                await ui.refresh();
            };
            if (name==='待续目标') {
                row.append(confirmButton('取消草稿','取消这份待续草稿？','已有的正式订阅保持不变。',()=>act('cancel')));
            } else {
                const edit = el('textarea');
                edit.value = item.title;
                edit.maxLength = 300;
                edit.setAttribute('aria-label','共同经历摘要');
                row.append(edit,button(item.state==='待确认'?'确认记住':'保存修正',()=>{
                    if (edit.value.trim()) return act('confirm',edit.value.trim());
                    edit.focus();
                    return false;
                },'secondary'), confirmButton(item.state==='待确认'?'放弃':'忘记','删除这条经历？','相关的识海引用将一并失效。',()=>act('forget')));
            }
        }
        section.append(box);
    }
    panel.prepend(section);
}
