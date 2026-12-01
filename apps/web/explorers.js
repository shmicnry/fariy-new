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
        ctx.strokeStyle = focused ? '#9ce4c9' : '#63897c';
        ctx.lineWidth = focused ? 2.5 : 1;
        ctx.beginPath();
        ctx.moveTo(ax, ay);
        ctx.bezierCurveTo(ax, mid, bx, mid, bx, by);
        ctx.stroke();
    }
}

export async function renderCognitionGraph(ui) {
    const p = ui.panel('四层认知图谱');
    const [snapshot, goals, sources] = await Promise.all([
        ui.api('cognition/snapshot'),
        ui.api('autonomy/goals').catch(() => []),
        ui.api('learning/sources').catch(() => []),
    ]);
    const {search, toolbar, main, inspector} = explorer(ui, p, '搜索识海', '节点名称、记忆正文或来源 ID');
    const goToMemory = ui.el('a', '记忆审阅');
    goToMemory.href = '#memories';
    toolbar.append(goToMemory);

    const memories = snapshot.memories || [];
    const courses = snapshot.courses || [];
    const turns = snapshot.pending_turns || [];
    const sourceRecords = new Map(sources.map(source => [source.id, source]));
    const knownIds = new Set([...memories, ...courses, ...turns, ...goals].map(item => item.id));
    const sourceIds = [...new Set([...memories, ...courses, ...goals].flatMap(item => item.source_ids || []))].filter(id => !knownIds.has(id));
    const groups = [
        ['感知接入层', '来源与当前输入', [...turns, ...sourceIds.map(id => ({id, title: sourceRecords.get(id)?.title || '对话或材料来源'}))]],
        ['记忆证据层', '可召回的长期记忆', memories],
        ['认知合成层', '阅读、练习与验证', courses],
        ['意识协调层', '自主目标与执行状态', goals],
    ];
    const all = new Map(groups.flatMap(([name,, entries]) => entries.map(record => [record.id, {record, name}])));
    const edges = [...all.values()].flatMap(({record}) => (record.source_ids || [])
        .filter(id => all.has(id) && id !== record.id).map(id => [id, record.id]));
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
    let selected = memories.at(-1)?.id || courses.at(-1)?.id || all.keys().next().value;
    const buttons = new Map();
    const updateLines = () => drawEdges(graph, wires, edges, buttons, selected);
    let zoom = 1;
    const zoomCaption = ui.el('span', '100%', 'muted');
    const scale = delta => {
        zoom = delta === 0 ? 1 : Math.max(1, Math.min(1.6, zoom + delta));
        graph.style.setProperty('--graph-zoom', zoom);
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
        primary.append(ui.el('small', name, 'muted'), ui.el('strong', record.title || record.text || record.id));
        inspector.append(primary);
        const state = record.stage || record.status;
        info(ui, inspector, '状态', goals.includes(record) && state === 'active' ? '执行中' : state ? ui.statusName(state) : null);
        info(ui, inspector, '修订号', record.revision);
        const neighbors = edges.filter(([a,b]) => a === selected || b === selected);
        if (neighbors.length) {
            inspector.append(ui.el('h4', '关联节点'));
            for (const [a,b] of neighbors) {
                const id = a === selected ? b : a;
                const related = all.get(id).record;
                inspector.append(action(ui, (a === selected ? '被引用 · ' : '来源 · ') + short(related.title || related.text || related.id, 25), () => choose(id), 'graph-neighbor'));
            }
        }
        const quoteIds = sourceIds.includes(selected) ? [selected] : (record.source_ids || []).filter(id => sourceIds.includes(id));
        for (const id of [...new Set(quoteIds)]) sourceButton(ui, inspector, id, '查看原文 · ' + short(sourceRecords.get(id)?.title || id, 18));
    };
    const choose = id => {
        selected = id;
        for (const [key,node] of buttons) node.setAttribute('aria-pressed', String(key === selected));
        for (const node of directory.querySelectorAll('[data-node-id]')) node.setAttribute('aria-pressed', String(node.dataset.nodeId === selected));
        inspect();
        updateLines();
    };
    const build = () => {
        const term = search.value.trim().toLocaleLowerCase();
        const matched = new Set([...all].filter(([id,{record,name}]) =>
            [id, name, record.title, record.text, ...(record.source_ids || [])].some(value => String(value ?? '').toLocaleLowerCase().includes(term))
        ).map(([id]) => id));
        const related = new Set(edges.filter(([a,b]) => matched.has(a) || matched.has(b)).flat());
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
                    const label = record.title || record.text || record.id;
                    const button = action(ui, short(label, 90), () => choose(record.id), 'flow-choice');
                    button.title = label;
                    button.dataset.nodeId = record.id;
                    group.append(button);
                }
                directory.append(group);
            }
            const row = ui.el('section', undefined, 'cognition-layer');
            const head = ui.el('div', undefined, 'cognition-layer-name');
            head.append(ui.el('h3', title), ui.el('span', caption + ' · ' + pieces.length));
            const line = ui.el('div', undefined, 'cognition-nodes');
            const visible = pieces.slice(-12);
            if (selected && !visible.some(item => item.id === selected)) {
                const selectedRecord = pieces.find(item => item.id === selected);
                if (selectedRecord) visible[0] = selectedRecord;
            }
            for (const record of visible) {
                const label = record.title || record.text || record.id;
                const node = action(ui, short(label), () => choose(record.id), 'cognition-node');
                node.title = label;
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
    search.addEventListener('input', build);
    setListMode(false);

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
            const view = action(ui, (record.subject === name ? '→ ' : '← ') + record.predicate, () => openRecord(record), 'world-predicate');
            view.dataset.claimId = record.id;
            view.setAttribute('aria-label', record.subject + ' · ' + record.predicate + ' · ' + record.value);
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
            || claims.some(record => record.subject === entity && (record.predicate + ' ' + record.value).toLocaleLowerCase().includes(term)));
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
