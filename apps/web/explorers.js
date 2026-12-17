import {capabilityNote, mountMindAtlas, mindTopology} from './mind-atlas.js';
import {renderAwareness, renderBody} from './mind-awareness.js';
import {renderFileOrganization, renderResources} from './mind-resources.js';
import {languageSection} from './mind-language.js';
import {sectionNav, linkMindRecord} from './workspace.js';

const short = (value, length = 52) => {
    const chars = Array.from(String(value ?? ''));
    return chars.length > length ? chars.slice(0, length).join('') + '…' : chars.join('');
};

function action(ui, text, handler, className) {
    const button = ui.el('button', text, className);
    button.type = 'button';
    button.addEventListener('click', handler);
    return button;
}

function explorer(ui, parent, searchName, placeholder) {
    parent.classList.add('explorer-panel');
    const search = ui.el('input');
    search.type = 'search';
    search.placeholder = placeholder;
    search.setAttribute('aria-label', searchName);
    const toolbar = ui.el('div', undefined, 'explorer-toolbar');
    toolbar.append(search);
    const layout = ui.el('div', undefined, 'explorer-layout');
    const main = ui.el('div', undefined, 'explorer-main');
    const inspector = ui.el('aside', undefined, 'explorer-inspector');
    inspector.setAttribute('aria-label', '选中记录的详情');
    inspector.setAttribute('aria-live', 'polite');
    layout.append(main, inspector);
    parent.append(toolbar, layout);
    return {search, toolbar, main, inspector};
}

function info(ui, target, label, value) {
    if (value === null || value === undefined || value === '') return;
    const entry = ui.el('div', undefined, 'inspection-entry');
    entry.append(ui.el('span', label), ui.el('p', String(value)));
    target.append(entry);
}

function sourceButton(ui, target, id, title = '读取原文') {
    const text = ui.el('blockquote', undefined, 'source-excerpt');
    text.hidden = true;
    let loaded = false;
    const open = ui.button(title, async () => {
        if (loaded && !text.hidden) {
            text.hidden = true;
            open.textContent = title;
        } else {
            text.hidden = false;
            if (!loaded) {
                text.textContent = '正在读取来源…';
                try {
                    const record = await ui.api('sources/' + encodeURIComponent(id));
                    text.textContent = record.text || record.title || '来源没有可显示的正文。';
                    loaded = true;
                } catch {
                    text.textContent = '该来源已失效或当前不可查看。';
                }
            }
            open.textContent = loaded ? '收起原文' : '重试 · ' + title;
        }
        open.setAttribute('aria-expanded', String(!text.hidden));
        return false;
    }, 'secondary');
    open.setAttribute('aria-expanded', 'false');
    target.append(open, text);
}

function drawEdges(stage, canvas, edges, nodes, selected) {
    const bounds = stage.getBoundingClientRect();
    if (!bounds.width || !bounds.height) return;
    const scale = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.ceil(bounds.width * scale);
    canvas.height = Math.ceil(bounds.height * scale);
    const ctx = canvas.getContext('2d');
    ctx.scale(scale, scale);
    for (const [from, to] of edges) {
        const start = nodes.get(from)?.getBoundingClientRect();
        const end = nodes.get(to)?.getBoundingClientRect();
        if (!start || !end) continue;
        const ax = start.x + start.width / 2 - bounds.x;
        const ay = start.bottom - bounds.y;
        const bx = end.x + end.width / 2 - bounds.x;
        const by = end.top - bounds.y;
        const mid = (ay + by) / 2;
        const focused = from === selected || to === selected;
        ctx.strokeStyle = focused ? '#c6b8ff' : '#788ec2';
        ctx.lineWidth = focused ? 2.5 : 1;
        ctx.beginPath();
        ctx.moveTo(ax, ay);
        ctx.bezierCurveTo(ax, mid, bx, mid, bx, by);
        ctx.stroke();
    }
}

export async function renderCognitionGraph(ui) {
    const snapshot = await ui.api('cognition/snapshot');
    const workbench = ui.panel('心光与心流');
    if (!snapshot.attention || !Array.isArray(snapshot.sources) || !Array.isArray(snapshot.seeds)) {
        workbench.append(ui.el('p', '当前服务版本尚未提供四层识海快照，请更新 Fairy 服务后重新打开。', 'route-note'));
        return;
    }
    if (Array.isArray(snapshot.practice_observations)) {
        const last = snapshot.last_decision;
        if (last) info(ui, workbench, '最近完成回合的心光', last.focus);
        if (last?.cognition) {
            const {perception, workspace, self, consolidated} = last.cognition;
            const decision = ui.el('details', undefined, 'record-disclosure');
            decision.append(ui.el('summary', '查看这一轮经过的四层识海'));
            info(ui, decision, '前五识 · 输入', perception.channel);
            info(ui, decision, '意识 · 当前关注', workspace.focus);
            info(ui, decision, '末那识 · 回应方式', self.stance);
            info(ui, decision, '阿赖耶识 · 记忆依据', consolidated.mode);
            workbench.append(decision);
        }
        const practice = ui.el('details', undefined, 'record-disclosure');
        practice.append(ui.el('summary', '羽毛球陪练与反馈'));
        practice.open = Boolean(snapshot.last_practice);
        const perform = async (path, method, body) => {
            await ui.api(path, method, body);
            await ui.refresh();
        };
        practice.append(ui.el('p', '球正飞向右侧，对手说「别急，下一球」。回放只查看选择，陪练可以登记对手后来的反馈。'));
        practice.append(ui.button('开始陪练', () => perform('turns','POST',{text:'羽毛球陪练'})),
            ui.button('只读回放', () => perform('turns','POST',{text:'羽毛球回放'}), 'secondary'));
        const lastPractice = snapshot.last_practice;
        if (lastPractice) {
            const d = lastPractice.practice;
            info(ui, practice, '上轮选择', d.focus + ' → ' + d.choice);
            info(ui, practice, '行动前的估计', '话语带有嘲弄的估计为 ' + Math.round(d.risk*100) +
                '%，依据 ' + d.examples + ' 次反馈（最多取最近 32 次）。初始估计为 50%。');
            if (lastPractice.feedback_status === 'deleted') info(ui, practice, '本轮反馈', '已撤回');
            if (d.mode === 'learn' && !lastPractice.feedback_status) {
                for (const [label,outcome] of [['确认是鼓励','encouraging'],['确认是嘲弄','mocking']]) {
                    practice.append(ui.button(label, () => perform('turns/'+lastPractice.turn_id+'/practice-feedback','POST',{outcome}), 'secondary'));
                }
            }
        }
        for (const observation of snapshot.practice_observations) {
            const row = ui.el('div', undefined, 'inspection-entry');
            row.append(ui.el('span', new Date(observation.created_at).toLocaleString() + ' · ' +
                (observation.outcome === 'encouraging' ? '鼓励' : '嘲弄')),
                ui.confirmButton('撤回反馈', '撤回这次训练反馈？', '这条模拟经历将从记忆和后续训练估计中移除。', () => perform('records/'+encodeURIComponent(observation.id)+'?revision='+observation.revision,'DELETE')));
            practice.append(row);
        }
        workbench.append(practice);
    }
    const p = ui.panel('四层识海');
    const {search, toolbar, main, inspector} = explorer(ui, p, '搜索识海', '节点名称、来源或记忆');
    const goToMemory = ui.el('a', '记忆审阅');
    goToMemory.href = '#memories';
    toolbar.append(goToMemory);

    const topology = mindTopology(snapshot);
    const {memories, turns, goals, seeds, groups, all, sourceRecords, nodeTitle, edges, awareness} = topology;
    const browsing = ui.mindBrowsing || {};
    search.value = browsing.query || '';
    const attention = snapshot.attention || {};
    const focus = all.has(attention.focus?.node_id) ? attention.focus : null;
    const alternatives = (attention.alternatives || []).filter(item => all.has(item.node_id));
    const graph = ui.el('div', undefined, 'cognition-graph');
    const wires = ui.el('canvas', undefined, 'cognition-wires');
    wires.setAttribute('aria-hidden', 'true');
    graph.append(wires);
    const viewport = ui.el('div', undefined, 'cognition-scroll');
    viewport.append(graph);
    const directory = ui.el('div', undefined, 'node-directory');
    directory.setAttribute('aria-label', '按层浏览所有节点');
    directory.hidden = true;
    main.append(viewport, directory);
    let selected = (all.has(browsing.selected) && browsing.selected) || focus?.node_id || seeds[0]?.id || memories.at(-1)?.id || all.keys().next().value;
    const buttons = new Map();
    const updateLines = () => drawEdges(graph, wires, edges, buttons, selected);
    let zoom = browsing.zoom || 1;
    graph.style.setProperty('--graph-zoom', zoom);
    const zoomCaption = ui.el('span', Math.round(zoom * 100) + '%', 'muted');
    const scale = delta => {
        zoom = delta === 0 ? 1 : Math.max(1, Math.min(1.6, zoom + delta));
        graph.style.setProperty('--graph-zoom', zoom);
        browsing.zoom = zoom;
        zoomCaption.textContent = Math.round(zoom * 100) + '%';
    };
    const zoomTools = ui.el('div', undefined, 'graph-zoom');
    zoomTools.append(
        action(ui, '缩小图谱', () => scale(-.2), 'flow-choice'),
        zoomCaption,
        action(ui, '放大图谱', () => scale(.2), 'flow-choice'),
        action(ui, '复位', () => scale(0), 'flow-choice')
    );
    const modes = ui.el('div', undefined, 'button-row graph-modes');
    const setListMode = enabled => {
        browsing.listMode = enabled;
        viewport.hidden = enabled;
        directory.hidden = !enabled;
        zoomTools.hidden = enabled;
        mapMode.setAttribute('aria-pressed', String(!enabled));
        listMode.setAttribute('aria-pressed', String(enabled));
        build();
        if (!enabled) requestAnimationFrame(updateLines);
    };
    const mapMode = action(ui, '关联图', () => setListMode(false), 'flow-choice');
    const listMode = action(ui, '节点目录', () => setListMode(true), 'flow-choice');
    modes.append(mapMode, listMode);
    toolbar.prepend(modes);
    toolbar.append(zoomTools);
    const observer = new ResizeObserver(() => {
        if (graph.isConnected) updateLines();
        else observer.disconnect();
    });
    observer.observe(graph);

    const inspect = () => {
        inspector.replaceChildren(ui.el('h3', '节点详情'));
        const node = all.get(selected);
        if (!node) {
            inspector.append(ui.el('p', '选择一个节点查看记录与来源。', 'muted'));
            return;
        }
        const {record, name} = node;
        const primary = ui.el('div', undefined, 'inspection-primary');
        primary.append(ui.el('small', record.category || name, 'muted'), ui.el('strong', nodeTitle(record)));
        inspector.append(primary);
        if (record.category) {
            info(ui, inspector, '状态', record.state);
            info(ui, inspector, record.detailLabel || '说明', record.detail);
            if (record.kind === 'capability') inspector.append(ui.el('p', capabilityNote, 'muted'));
        }
        const state = record.stage || record.status;
        info(ui, inspector, '状态', goals.includes(record) && state === 'active' ? '执行中' : state ? ui.statusName(state) : null);
        info(ui, inspector, '修订号', record.revision);
        if (record.kind === 'tendency_seed') {
            info(ui, inspector, '形成依据', record.memory_count + ' 条已确认记忆 · ' + record.source_count + ' 个来源簇');
            info(ui, inspector, '线索性质', '相同主体的重复陈述');
        }
        if (record.kind === 'subject_summary') info(ui, inspector, '已确认记录', record.memory_ids.length);
        const neighbors = edges.filter(([a,b]) => a === selected || b === selected);
        if (neighbors.length) {
            const combination = record.kind === 'capability';
            inspector.append(ui.el('h4', combination ? '可组合的能力' : '关联节点'));
            for (const [a,b] of neighbors) {
                const id = a === selected ? b : a;
                const related = all.get(id).record;
                const prefix = combination ? '' : a === selected ? '被引用 · ' : '依据 · ';
                inspector.append(action(ui, prefix + short(nodeTitle(related), 25),
                    () => locate(id), 'graph-neighbor'));
            }
        }
        const refs = sourceRecords.has(selected) ? [selected] : (record.evidence_ids || record.source_ids || []);
        const quotes = [...new Set(refs.filter(id => sourceRecords.has(id)))];
        for (const [index, id] of quotes.entries()) {
            const prefix = quotes.length === 1 ? '查看原文' : '查看原文 ' + (index + 1);
            sourceButton(ui, inspector, id, prefix + ' · ' + short(nodeTitle(sourceRecords.get(id)), 18));
        }
        if (record.kind === 'tendency_seed' && record.memory_count > record.memory_ids.length) {
            inspector.append(ui.el('small', '列出其中 ' + record.memory_ids.length + ' 条记忆供核对。', 'muted'));
        }
    };
    const choose = id => {
        selected = id;
        for (const [key,node] of buttons) node.setAttribute('aria-pressed', String(key === selected));
        for (const node of directory.querySelectorAll('[data-node-id]')) node.setAttribute('aria-pressed', String(node.dataset.nodeId === selected));
        inspect();
        updateLines();
    };
    let filteredNodes = new Set();
    const locate = id => {
        if (!all.has(id)) return;
        selected = id;
        browsing.selected = id;
        if (!filteredNodes.has(id)) search.value = browsing.query = '';
        build();
        const control = directory.hidden ? buttons.get(id) : [...directory.querySelectorAll('[data-node-id]')].find(node => node.dataset.nodeId === id);
        control?.focus({preventScroll: true});
        control?.scrollIntoView({block: 'nearest'});
    };
    const build = () => {
        const term = search.value.trim().toLocaleLowerCase();
        const matched = new Set([...all].filter(([id,{record,name}]) =>
            [id, name, nodeTitle(record), record.kind === 'tendency_seed' ? '种子线索' : '', ...(record.source_ids || [])].some(value => String(value ?? '').toLocaleLowerCase().includes(term))
        ).map(([id]) => id));
        const related = new Set(edges.filter(([a,b]) => matched.has(a) || matched.has(b)).flat());
        filteredNodes = new Set([...matched, ...related]);
        if (!matched.has(selected) && !related.has(selected)) selected = matched.values().next().value;
        directory.replaceChildren();
        graph.replaceChildren(wires);
        buttons.clear();
        for (const [title, caption, records] of groups) {
            const pieces = records.filter(record => matched.has(record.id) || related.has(record.id));
            if (!directory.hidden && pieces.length) {
                const group = ui.el('section');
                group.append(ui.el('h3', title + ' · ' + pieces.length));
                for (const record of pieces) {
                    const label = nodeTitle(record);
                    const button = action(ui, short(label, 90), () => { browsing.selected = record.id; choose(record.id); }, 'flow-choice');
                    button.title = label;
                    button.dataset.nodeId = record.id;
                    group.append(button);
                }
                directory.append(group);
            }
            const row = ui.el('section', undefined, 'cognition-layer');
            const head = ui.el('div', undefined, 'cognition-layer-name');
            head.append(ui.el('h3', title), ui.el('span', caption + ' · ' + pieces.length));
            if (title.startsWith('阿赖耶识')) {
                head.append(ui.el('small', '种子线索 ' + seeds.length + ' 条', 'mind-seed-count'));
            }
            const line = ui.el('div', undefined, 'cognition-nodes');
            const visible = pieces.filter(record => !record.category).slice(-12);
            visible.push(...pieces.filter(record => record.category).slice(0, 12 - visible.length));
            if (selected && !visible.some(item => item.id === selected)) {
                const selectedRecord = pieces.find(item => item.id === selected);
                if (selectedRecord) visible[0] = selectedRecord;
            }
            for (const record of visible) {
                const label = nodeTitle(record);
                const node = action(ui, short(label), () => { browsing.selected = record.id; choose(record.id); }, 'cognition-node');
                node.title = label;
                if (record.kind === 'tendency_seed') {
                    node.prepend(ui.el('span', '种子', 'mind-seed-mark'));
                    node.dataset.kind = 'seed';
                }
                buttons.set(record.id, node);
                line.append(node);
            }
            if (!pieces.length) line.append(ui.el('span', term ? '无匹配节点' : '暂无节点', 'cognition-empty'));
            if (pieces.length > visible.length) line.append(ui.el('span', '另有 ' + (pieces.length - visible.length) + ' 个，可按关键字定位', 'cognition-empty'));
            row.append(head, line);
            graph.append(row);
        }
        if (!directory.hidden && !directory.childElementCount) directory.append(ui.el('p', term ? '没有匹配的节点。' : '尚无认知节点。', 'workspace-empty'));
        choose(selected);
    };
    search.addEventListener('input', () => { browsing.query = search.value; build(); });
    setListMode(Boolean(browsing.listMode));

    const candidates = [focus, ...alternatives].filter(Boolean);
    if (!focus) {
        workbench.append(ui.el('p', awareness.tasks.length ? '暂无待办焦点。近期任务可在「认知与经验」中查看。' :
            '当前没有具备有效依据的待推进事项。', 'workspace-empty'));
    } else {
        const choices = ui.el('div', undefined, 'mind-focus-choices');
        choices.setAttribute('role', 'group');
        choices.setAttribute('aria-label', '查看当前焦点及备选');
        const path = ui.el('section', undefined, 'mind-flow');
        path.setAttribute('aria-live', 'polite');
        workbench.append(choices, path);
        const renderPath = item => {
            browsing.preview = item === focus ? null : item.node_id;
            const record = all.get(item.node_id).record;
            const refs = item.flow.source_ids.filter(id => sourceRecords.has(id));
            const recalled = item.flow.related_memory_ids.filter(id => all.has(id));
            const supportingSeeds = item.flow.seed_ids.filter(id => all.has(id));
            const evidence = ui.el('div', undefined, 'mind-flow-evidence');
            evidence.append(ui.el('h3', '可用依据'));
            for (const id of [...refs, ...recalled, ...supportingSeeds]) {
                const related = all.get(id).record;
                const kind = sourceRecords.has(id) ? '原文' : related.kind === 'tendency_seed' ? '种子' : '记忆';
                evidence.append(action(ui, kind + ' · ' + short(nodeTitle(related), 28), () => locate(id), 'graph-neighbor'));
            }
            if (!evidence.querySelector('button')) evidence.append(ui.el('p', '尚无可追溯的关联材料。', 'muted'));
            const lead = ui.el('div', undefined, 'mind-flow-lead');
            lead.append(ui.el('small', item === focus ? '待办 · 当前焦点' : '备选事项', 'muted'),
                ui.el('h3', nodeTitle(record)), ui.el('p', item.reason));
            const step = ui.el('div', undefined, 'mind-flow-step');
            step.append(ui.el('h3', '心流 · 下一步'));
            const destination = {
                inspect_turn:['查看当前回合', 'chat', 0], inspect_goal:['继续查看目标', 'evolution', 1],
                practice:['打开课程练习', 'learning', 0], review:['核对课程原文', 'learning', 0]
            }[item.flow.next_step];
            if (destination) {
                const [label, route, section] = destination;
                const resume = ui.el('a', label, 'button button-primary');
                linkMindRecord(resume, route, section, record.id);
                step.append(resume);
            }
            step.append(action(ui, '在图中定位', () => locate(item.node_id), 'flow-choice'));
            path.replaceChildren(lead, evidence, step);
            [...choices.children].forEach((control, index) => control.setAttribute('aria-pressed', String(candidates[index] === item)));
        };
        candidates.forEach((item, index) => choices.append(action(ui,
            index === 0 ? '当前焦点' : '备选 · ' + short(nodeTitle(all.get(item.node_id).record), 20),
            () => renderPath(item), 'flow-choice')));
        if (candidates.length === 1) choices.hidden = true;
        renderPath(alternatives.find(item => item.node_id === browsing.preview) || focus);
    }


    const policy = ui.el('details', undefined, 'record-disclosure mind-policy');
    policy.append(ui.el('summary', '待办焦点如何排序'), ui.el('p',
        '依次考虑待处理的输入、执行中的目标、待练习和待评阅的课程。同类优先较新记录，最多展示一个焦点和三个备选。'));
    workbench.append(policy);
    const threshold = ui.el('details', undefined, 'record-disclosure seed-threshold');
    threshold.append(ui.el('summary', '种子线索的形成条件'), ui.el('p',
        '同一主体的同一陈述至少有两条来源不同的已确认记忆，且原文仍然有效。同文转载或同址材料归入一个来源簇；纠正、遗忘或来源失效后重新计算。'));
    p.append(threshold);

    if (turns.length) {
        const pending = ui.panel('会话控制');
        for (const turn of turns) {
            const row = ui.el('div', undefined, 'workspace-record');
            row.append(ui.el('strong', turn.text), ui.button('中断当前回合', async () => {
                await ui.api('turns/' + encodeURIComponent(turn.id) + '/cancel', 'POST', {});
                await ui.refresh();
            }, 'secondary'));
            pending.append(row);
        }
    }
    const atlasPanel = ui.panel('识海星图');
    const atlasRoot = ui.el('div');
    atlasPanel.append(atlasRoot);
    const layers = ui.el('div', undefined, 'mind-layer-workspace');
    layers.append(...[...ui.view.children].filter(child => child !== atlasPanel));
    ui.view.append(layers);
    const sections = [['星图', atlasPanel], ['四层与心流', layers]];
    if (snapshot.awareness) {
        const showNode = id => {
            showMindView(0);
            atlas.locate(id);
            atlasRoot.scrollIntoView({block:'nearest'});
        };
        const panel = renderAwareness(ui, topology, focus, snapshot.last_decision?.focus, showNode);
        if (snapshot.embodiment) {
            renderBody(ui, panel, snapshot.embodiment);
            if (snapshot.embodiment.state === '运行中') renderResources(ui, panel);
        }
        renderFileOrganization(ui, panel, {has:id => all.has(id), show:showNode});
        sections.push(['认知与经验', panel]);
        const language = languageSection(ui, snapshot);
        if (language) sections.push(language);
    }
    const showMindView = sectionNav(ui, 'mind', sections);
    const atlas = mountMindAtlas(atlasRoot, snapshot, {
        topology, state:(browsing.atlas ||= {}), showLayers:false, onLocate:id => { showMindView(1); locate(id); },
        readSource:async id => (await ui.api('sources/' + encodeURIComponent(id))).text
    });
    atlasRoot.dataset.atlas = 'true';
    atlasRoot.dispose = atlas.dispose;

}

export const worldBasis = {statement:'原文陈述', observation:'直接观察', inference:'推测', prediction:'预测'};
const assessments = {unavailable:'来源不可用', past:'已过期', future:'未生效', disputed:'有分歧',
    reported:'单一来源', corroborated:'多方一致', hypothesis:'待实证', prediction:'待验证'};
const outcomes = {pending:'等待独立观察', supported:'后续观察支持', refuted:'后续观察不支持', contested:'后续观察有分歧'};

export function claimContext(c) {
    const stamp = date => new Date(date).toLocaleString('zh-CN', {dateStyle:'medium', timeStyle:'short'});
    const result = outcomes[c.prediction_result];
    return [worldBasis[c.basis], c.assessment === 'prediction' && result ? '' : assessments[c.assessment],
        c.independent_sources > 1 && c.independent_sources + ' 组同值来源', result,
        c.valid_from && '自 ' + stamp(c.valid_from), c.valid_to && '至 ' + stamp(c.valid_to)]
        .filter(Boolean).join(' · ');
}

export function renderWorldExplorer(ui, p, claims) {
    const {search, main, inspector} = explorer(ui, p, '搜索世界模型', '搜索实体，例如「树」或「九章算术」');
    const choices = ui.el('div', undefined, 'world-entities');
    choices.setAttribute('aria-label', '匹配的实体');
    const relations = ui.el('div', undefined, 'world-relations');
    main.append(choices, relations);
    const entities = [...new Set(claims.map(item => item.subject))];
    const eligible = claims.filter(item => item.source_eligible);
    let current;
    let selectedRecord;

    const openRecord = (record) => {
        selectedRecord = record;
        for (const row of relations.querySelectorAll('[data-claim-id]')) row.setAttribute('aria-pressed', String(row.dataset.claimId === record.id));
        inspector.replaceChildren(ui.el('h3', '主张与证据'));
        const statement = ui.el('div', undefined, 'claim-statement');
        statement.append(ui.el('strong', record.subject), ui.el('span', record.predicate), ui.el('strong', record.value));
        inspector.append(statement);
        info(ui, inspector, '对象标记', record.instance);
        info(ui, inspector, '判断依据', claimContext(record));
        if (record.quote) inspector.append(ui.el('blockquote', record.quote, 'source-excerpt'));
        info(ui, inspector, '来源状态', record.source_eligible ? '有效' : '不可用于检索');
        info(ui, inspector, '修订号', record.revision);
        for (const id of record.source_ids || []) sourceButton(ui, inspector, id, '打开来源全文');
    };

    const openEntity = (name) => {
        current = name;
        const around = eligible.filter(record => record.subject === name || record.value === name);
        relations.replaceChildren(ui.el('h3', name || '没有匹配的实体'));
        inspector.replaceChildren(ui.el('h3', '主张与证据'));
        if (!around.length) {
            relations.append(ui.el('p', name ? '暂无有效主张，可在「知识主张」查看登记记录。' : '搜索词可以来自名称、关系或主张内容。', 'muted'));
            return;
        }
        const anchor = ui.el('div', undefined, 'world-anchor');
        anchor.append(ui.el('span', '当前实体'), ui.el('strong', name));
        const branches = ui.el('div', undefined, 'world-branches');
        const map = ui.el('div', undefined, 'world-graph');
        map.append(anchor, branches);
        relations.append(map);
        for (const record of around) {
            const row = ui.el('div', undefined, 'world-relation');
            const other = record.subject === name ? record.value : record.subject;
            const status = record.prediction_result ? '预测' : assessments[record.assessment];
            const title = [record.instance, record.predicate, status].filter(Boolean).join(' · ');
            const view = action(ui, (record.subject === name ? '→ ' : '← ') + title, () => openRecord(record), 'world-predicate');
            view.dataset.claimId = record.id;
            view.setAttribute('aria-label', record.subject + ' · ' + title + ' · ' + record.value);
            row.append(view);
            if (entities.includes(other) && other !== name) {
                const neighbor = action(ui, other, () => {
                    search.value = '';
                    current = other;
                    build();
                }, 'graph-neighbor');
                neighbor.setAttribute('aria-label', '探索实体 ' + other);
                row.append(neighbor);
            } else row.append(ui.el('span', short(other, 92)));
            branches.append(row);
        }
        openRecord(around.find(record => record === selectedRecord) || around[0]);
    };

    const build = () => {
        const term = search.value.trim().toLocaleLowerCase();
        const candidates = entities.filter(entity => entity.toLocaleLowerCase().includes(term)
            || claims.some(record => record.subject === entity && [record.instance, record.predicate, record.value].join(' ').toLocaleLowerCase().includes(term)));
        candidates.sort((a,b) => Number(b.toLocaleLowerCase() === term) - Number(a.toLocaleLowerCase() === term));
        current = candidates.includes(current) && (!term || current.toLocaleLowerCase() === term) ? current : candidates[0];
        choices.replaceChildren();
        for (const name of candidates.slice(0,18)) {
            const chip = action(ui, name, () => {
                openEntity(name);
                for (const item of choices.children) item.setAttribute('aria-pressed', String(item.textContent === name));
            }, 'world-entity');
            chip.setAttribute('aria-pressed', String(name === current));
            choices.append(chip);
        }
        if (candidates.length > 18) choices.append(ui.el('span', '显示 18 / ' + candidates.length + ' 项', 'muted'));
        openEntity(current);
    };
    search.addEventListener('input', build);
    build();
}
