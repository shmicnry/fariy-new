import {capabilityNote} from './mind-atlas.js';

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
                const stamp = el('time', date.toLocaleString('zh-CN', {dateStyle:'medium', timeStyle:'short'}));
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

function renderCapabilities(ui, root, capabilities, locate) {
    const {el, mindBrowsing:state} = ui;
    const panel = ui.panel('Fairy 的能力与限制', root);
    panel.classList.add('awareness-capabilities');
    const heading = el('div', undefined, 'awareness-heading');
    panel.prepend(heading);
    heading.append(panel.querySelector('h2'));
    panel.append(el('p', capabilityNote, 'muted'));
    if (!capabilities.length) {
        panel.append(el('p', '暂无已登记的能力', 'muted'));
        return;
    }
    const filter = el('select');
    filter.setAttribute('aria-label', '按能力状态筛选');
    filter.add(new Option('全部状态 · ' + capabilities.length, ''));
    const counts = new Map();
    for (const item of capabilities) counts.set(item.state, (counts.get(item.state) || 0) + 1);
    for (const [label, count] of counts) filter.add(new Option(label + ' · ' + count, label));
    filter.value = counts.has(state.capabilityFilter) ? state.capabilityFilter : '';
    heading.append(filter);
    const list = el('ul', undefined, 'awareness-abilities');
    list.setAttribute('aria-live', 'polite');
    panel.append(list);
    const render = () => {
        state.capabilityFilter = filter.value;
        list.replaceChildren();
        for (const item of capabilities) {
            if (filter.value && filter.value !== item.state) continue;
            const row = el('li');
            const button = el('button', item.title);
            button.type = 'button';
            button.setAttribute('aria-label', '在星图中查看' + item.title);
            button.title = '在星图中查看';
            button.append(ui.icon('mind'));
            button.onclick = () => locate(item.id);
            row.append(button, badge(el, item.state), el('p', item.detail));
            if (item.related.length) row.append(el('small', '可组合 · ' + item.related.join('、')));
            list.append(row);
        }
    };
    filter.onchange = render;
    render();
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

export function renderAwareness(ui, topology, focus, previous, locate) {
    const {el} = ui;
    const {all, awareness, goals, nodeTitle} = topology;
    const current = focus && {title:nodeTitle(all.get(focus.node_id).record), reason:focus.reason};
    const root = el('div', undefined, 'mind-awareness');
    renderTasks(ui, root, topology, current, previous, locate);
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
            for (const method of awareness.methods) list.append(methodRow(ui, method));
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
