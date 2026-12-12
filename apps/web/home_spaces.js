const spaces = {life: '生活空间', work: '工作空间', research: '研究空间'};
const tools = {import: '收录资料', search: '检索与研读', learn: '学习资料', skills: '使用技能'};
const modes = {auto: '自动选择', rag: '原文检索 · RAG', wiki: '动态专题 · Wiki', sag2: '多轮核对 · SAG2'};
const storageKey = 'fairy.home.space';
let currentSpace = 'life';

export async function spacePanel({ui, home, bar, note, section, select, input, check, update}) {
    const {el, api, button, validateFields} = ui;
    home.append(el('h3', '个人知识库'));
    const picker = select(home, '知识空间', spaces);
    try {
        const saved = sessionStorage.getItem(storageKey);
        if (Object.hasOwn(spaces, saved)) currentSpace = saved;
    } catch { /* Private browsing can disable storage. Keep the selection in this page. */ }
    const space = currentSpace;
    picker.value = space;
    picker.addEventListener('change', async () => {
        currentSpace = picker.value;
        try { sessionStorage.setItem(storageKey, currentSpace); } catch { /* In-memory only. */ }
        await ui.refresh();
    });
    let state;
    try {
        state = await api('home/spaces/' + space);
        if (state.space !== space) throw Error('wrong_space');
    } catch {
        home.append(note('暂时读不到' + spaces[space] + '。请刷新家中状态后重试。'));
        return null;
    }
    const canSearch = state.tools.includes('search');
    const canImport = state.tools.includes('import');
    const payload = data => space === 'life' ? data : {...data, space};
    const path = endpoint => space === 'life' ? endpoint : endpoint + (endpoint.includes('?') ? '&' : '?') + 'space=' + space;
    home.append(note(state.goal));
    const settings = section('空间设置');
    const goal = input(settings, '空间目标', 'input', {required: true, maxChars: 240});
    goal.value = state.goal;
    goal.dispatchEvent(new Event('input'));
    const options = el('div', undefined, 'home-grid');
    const controls = Object.entries(tools).map(([key, label]) => [key, check(options, label, state.tools.includes(key))]);
    settings.append(options, button('保存空间设置', async () => {
        if (!validateFields(goal)) return false;
        await update('spaces/' + space, 'PUT', {
            revision: state.revision, goal: goal.value.trim(),
            tools: controls.filter(([, box]) => box.checked).map(([key]) => key)
        });
    }));

    const original = id => button('查看原文', async () => {
        const source = await api(path('home/knowledge/' + id));
        if (!home.isConnected) return;
        const body = el('div', undefined, 'home-original');
        if (source.url) body.append(note(source.url));
        body.append(el('p', source.text));
        ui.openDialog(source.title + ' · 第 ' + source.version + ' 版', body, {variant: 'drawer'});
    }, 'secondary');

    const sharing = id => {
        const row = bar();
        for (const [target, label] of Object.entries(spaces)) {
            if (space === target) continue;
            const granted = state.grants.some(grant => grant.id === id && grant.target === target);
            row.append(button((granted ? '取消共享给' : '共享给') + label,
                () => update('spaces/' + space + '/grants/' + id, 'PUT', {target, allow: !granted}),
                'secondary'));
        }
        return row;
    };
    // Older grants can outlive the recent-items shelf. Keep their revoke
    // controls available even if the associated document has scrolled off it.
    const older = state.grants.filter(grant => !state.knowledge.some(item => item.id === grant.id));
    if (older.length) {
        const area = section('较早共享的资料');
        for (const {id, title, target} of older) {
            area.append(bar(el('span', title), button('取消共享给' + spaces[target],
                () => update('spaces/' + space + '/grants/' + id, 'PUT', {target, allow: false}),
                'secondary')));
        }
    }
    if (canSearch) {
        researchPanel({ui, home, state, payload, original, bar, note, section, select, input, check});
    } else {
        home.append(note('当前空间已关闭检索与研读，可在空间设置中开启。'));
    }
    if (!canImport) home.append(note('当前空间已关闭收录。已有资料仍可查看和撤回。'));
    return {space, state, path, payload, original, sharing, canSearch, canImport};
}

function researchPanel({ui, home, state, payload, original, bar, note, section, select, input, check}) {
    const {el, api, button, validateFields} = ui;
    const query = input(home, '检索词', 'input', {required: true, maxChars: 500});
    const mode = select(home, '研读方式', modes);
    const shares = [];
    if (state.shared.length) {
        const shared = section('其他空间共享的资料 · ' + state.shared.length + ' 条');
        shared.append(note('最多选 8 份，仅供本次智能研读引用。普通检索只查当前空间。'));
        for (const item of state.shared) {
            const box = check(shared, '本次研读使用 · ' + item.title, false);
            shared.append(note('来自' + spaces[item.origin]));
            shares.push({item, box});
        }
    }
    const results = el('div');
    results.setAttribute('aria-live', 'polite');
    let generation = 0;
    const clear = () => {
        generation++;
        results.replaceChildren();
    };
    query.addEventListener('input', clear);
    mode.addEventListener('change', clear);
    const lookup = async research => {
        if (!validateFields(query)) return false;
        const chosen = research ? shares.filter(({box}) => box.checked) : [];
        if (chosen.length > 8) {
            ui.showToast('每次研读最多选择 8 份共享资料。', 'error');
            return false;
        }
        const data = payload({query: query.value.trim()});
        if (research) {
            data.mode = mode.value;
            data.shared = chosen.map(({item}) => item.id);
            for (const {box} of chosen) box.checked = false;
        }
        clear();
        const request = generation;
        const result = await api(research ? 'home/research' : 'home/search', 'POST', data);
        if (!home.isConnected || request !== generation) return false;
        if (research) {
            results.append(el('h4', modes[result.mode] + ' · ' + result.rounds + ' 轮'));
            if (result.wiki) results.append(note(result.wiki.topic + ' · 当前修订 ' + result.wiki.revision));
            for (const line of result.answer.split('\n')) results.append(el('p', line));
            for (const gap of result.gaps) results.append(note('证据不足 · ' + gap));
            const steps = el('details', undefined, 'record-disclosure');
            steps.append(el('summary', '查看检索过程'));
            result.steps.forEach((step, i) => steps.append(note('第 ' + (i + 1) + ' 轮 · ' + step.query + ' · 候选 ' + step.count + ' 条')));
            results.append(steps);
        } else if (result.results.length) {
            results.append(note(result.mode === 'local_rerank' ? '本机语义重排 · 仅列原文' : '本地关键词检索 · 仅列原文'));
        } else {
            results.append(note('没有找到可引用的原文。'));
        }
        const hits = research ? result.hits : result.results;
        hits.forEach((hit, index) => {
            const source = chosen.find(({item}) => item.id === hit.id)?.item;
            const title = (research ? '[' + (index + 1) + '] ' : '') + hit.title + ' · 第 ' + hit.version + ' 版';
            const item = el('article', undefined, 'memory-row');
            item.append(el('h4', title), note(hit.location), el('p', hit.quote));
            if (source) item.append(note('来自' + spaces[source.origin] + ' · 仅限引用'));
            else item.append(original(hit.id));
            results.append(item);
        });
    };
    home.append(bar(button('查知识库', () => lookup(false), 'secondary'),
        button('智能研读', () => lookup(true))), results);
}
