const spaces = {life: '生活空间', work: '工作空间', research: '研究空间'};
const tools = {import: '收录资料', search: '检索与研读', learn: '学习资料', skills: '使用技能'};
const modes = {auto: '自动选择', rag: '原文检索 · RAG', wiki: '动态专题 · Wiki', sag2: '多轮核对 · SAG2'};
const storageKey = 'fairy.home.space';
let currentSpace = 'life';

// The server counts Unicode code points before trimming each passage. Never
// search for the first matching text elsewhere in a book with repeated quotes.
function citationStart(text, {location, quote}) {
    const position = / · 字符 ([1-9][0-9]*)$/u.exec(location);
    if (!position || typeof quote !== 'string' || !quote) return -1;
    const target = Number(position[1]) - 1;
    if (!Number.isSafeInteger(target) || target >= text.length) return -1;
    let index = 0, offset = 0;
    for (const char of text) {
        if (index >= target && !/[\p{White_Space}\u001C-\u001F]/u.test(char)) break;
        index++;
        offset += char.length;
    }
    return index >= target && text.startsWith(quote, offset) ? offset : -1;
}

function direction(query) {
    const name = query.normalize('NFKC').trim()
        .replace(/^(?:(?:请|帮我|查一下|交叉验证|交叉核对|多轮检索|多轮核对|查询|检索|核对|比较|对比|查证|整理|关于|sag2\b|rag\b|wiki\b)[: ]*)+/iu, '')
        .replace(/[?。! ]+$/u, '')
        .replace(/(?:是多少|有多少|为多少|是谁|是什么|是哪个|在哪里|在哪儿)$/u, '').trim();
    if ([...name].length > 120 || !/[a-z0-9\u3400-\u9fff]/iu.test(name)
        || /[\p{C}\p{Zl}\p{Zp}<>]|:\/\/|www\./iu.test(name)) return '';
    return name;
}

function suggestEvidence({ui, results, note, state, query, result, current}) {
    if (result.ambiguous || (result.hits.length && !result.gaps.length)) return;
    const {el, api, button} = ui;
    const advice = el('article', undefined, 'memory-row');
    advice.append(el('h4', '怎样补充证据'));
    if (!result.hits.length) {
        advice.append(note('先用项目全称或别名检索，再加上要核对的字段。也可以把多个问题拆开查。'));
    } else if (result.gaps.some(gap => gap.includes('缺少第二份'))) {
        advice.append(note('请找另一份独立记录，核对同一对象、字段和时间范围。同稿转载或排版副本不能作为第二份来源。'));
    } else {
        advice.append(note('请单独检索上面缺少证据的部分，核对名称、版本和适用范围。'));
    }
    advice.append(note(state.tools.includes('import')
        ? '有权使用的原始通知或纪要，可先收录到当前空间后再查。'
        : '当前空间未开启收录，请先在已有资料中换关键词检索。'));
    results.append(advice);
    const topic = direction(query);
    if (!state.tools.includes('learn')) {
        advice.append(note('当前空间未开启学习，无法预填研读方向。'));
    } else if (!state.studyDraft.fill) {
        advice.append(note('已有或暂停的研读方向不会被替换。请在自动研读面板查看当前设置。'));
    } else if (topic) {
        const space = state.space;
        advice.append(note('建议方向「' + topic + '」。只预填本地已收录资料的研读表单，需另行确认启用。'),
            button('预填研读方向', async () => {
                if (!current()) return false;
                try {
                    const [study, policy] = await Promise.all([
                        api('home/study/' + space), api('home/spaces/' + space)
                    ]);
                    if (!current()) return false;
                    if (policy.space !== space || policy.revision !== state.revision ||
                        !policy.tools.includes('search') || !policy.tools.includes('learn') || study.plan !== null) {
                        ui.showToast('空间权限或研读方向已变化，请刷新后核对。', 'error');
                        return false;
                    }
                    if (!state.studyDraft.fill(topic)) {
                        ui.showToast('保留了现有研读草稿和资料范围，请手动核对。', 'error');
                        return false;
                    }
                } catch {
                    if (current()) ui.showToast('无法核对研读方向，请刷新后重试。', 'error');
                    return false;
                }
            }, 'secondary'));
    }
}

export async function spacePanel({ui, home, bar, note, section, select, input, check, update}) {
    const {el, api, button, validateFields} = ui;
    home.append(el('h3', '个人知识库'));
    const picker = select(home, '知识空间', spaces);
    try {
        const saved = sessionStorage.getItem(storageKey);
        if (Object.hasOwn(spaces, saved)) currentSpace = saved;
    } catch { /* Private browsing can disable storage. Keep the selection in this page. */ }
    const space = currentSpace;
    let changed = false;
    picker.value = space;
    picker.addEventListener('change', async () => {
        changed = true;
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
    if (!state.knowledge.length) {
        home.append(note('当前空间尚未收录资料。' + (canImport
            ? '可以在下方「收录笔记」，或在「书房与影音」上传文件后点「收录到知识库」。课程材料请到「世界模型 → 来源管理 → 来源复核」选择空间收录。'
            : '请先在「空间设置」中允许收录资料。')));
    }
    const chatAllowed = canSearch && (state.chat_search ?? space === 'life');
    const phrase = space === 'life' ? '查我的知识库' : '查' + spaces[space].slice(0, -2) + '知识库';
    home.append(note(chatAllowed
        ? '聊天时说“' + phrase + ' 关键词”即可查这个空间。每次只查一个空间。'
        : '本空间的聊天查询已关闭，可在「空间设置」中开启。未指定空间时只查生活空间。'));
    const inSpace = () => home.isConnected && !changed && currentSpace === space && state.space === space;
    const settings = section('空间设置');
    const goal = input(settings, '空间目标', 'input', {required: true, maxChars: 240});
    goal.value = state.goal;
    goal.dispatchEvent(new Event('input'));
    const options = el('div', undefined, 'home-grid');
    const controls = Object.entries(tools).map(([key, label]) => [key, check(options, label, state.tools.includes(key))]);
    const search = controls.find(([key]) => key === 'search')[1];
    const chat = check(options, '允许聊天查询本空间', chatAllowed);
    chat.disabled = !canSearch;
    search.addEventListener('change', () => {
        chat.disabled = !search.checked;
        if (chat.disabled) chat.checked = false;
    });
    settings.append(options, note('仅在你明确要求查库时使用。引用会出现在聊天记录中。关闭后停止新查询，已有消息仍保留。'),
        button('保存空间设置', async () => {
            if (!inSpace() || !validateFields(goal)) return false;
            await update('spaces/' + space, 'PUT', {
                revision: state.revision, goal: goal.value.trim(),
                tools: controls.filter(([, box]) => box.checked).map(([key]) => key),
                chat_search: search.checked && chat.checked
            });
        }));

    let opening = 0;
    const original = (id, hit, active = inSpace) => button('查看原文', async () => {
        if (!active() || state.shared.some(item => item.id === id)) return false;
        const request = ++opening;
        const current = () => opening === request && active();
        let source;
        try {
            source = await api(path('home/knowledge/' + encodeURIComponent(id)));
        } catch {
            if (current()) ui.showToast('原文暂不可用，请检查来源是否已撤回。', 'error');
            return false;
        }
        if (!current()) return false;
        if (source?.id !== id || source.space !== space || source.status !== 'active' ||
            typeof source.text !== 'string' || (hit && (hit.version !== source.version ||
                (source.revision !== undefined && hit.revision !== source.revision)))) {
            ui.showToast('原文版本或空间已变化，请重新检索。', 'error');
            return false;
        }
        const body = el('div', undefined, 'home-original');
        if (source.coverage) body.append(note(source.coverage));
        if (source.url) body.append(note(source.url));
        let mark;
        if (hit) {
            const start = citationStart(source.text, hit);
            if (start < 0) {
                ui.showToast('无法核实引用位置，请重新检索。', 'error');
                return false;
            }
            const paragraph = el('p');
            mark = el('mark', hit.quote);
            paragraph.append(el('span', source.text.slice(0, start)), mark,
                el('span', source.text.slice(start + hit.quote.length)));
            body.append(note(hit.location), paragraph);
        } else {
            body.append(el('p', source.text));
        }
        ui.openDialog(source.title + ' · 第 ' + source.version + ' 版', body, {variant: 'drawer'});
        mark?.scrollIntoView({block: 'center'});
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
        state.studyDraft = {};
        researchPanel({ui, home, state, payload, original, bar, note, section, select, input, check, inSpace});
    } else {
        home.append(note('当前空间已关闭检索与研读，可在空间设置中开启。'));
    }
    if (!canImport) home.append(note('当前空间已关闭收录。已有资料仍可查看和撤回。'));
    return {space, state, path, payload, original, sharing, canSearch, canImport};
}

function researchPanel({ui, home, state, payload, original, bar, note, section, select, input, check, inSpace}) {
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
    for (const {box} of shares) box.addEventListener('change', clear);
    const lookup = async research => {
        if (!inSpace() || !state.tools.includes('search') || !validateFields(query)) return false;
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
        const current = () => inSpace() && request === generation && state.tools.includes('search');
        const result = await api(research ? 'home/research' : 'home/search', 'POST', data);
        if (!current() || (research && result.space !== state.space)) return false;
        if (research) {
            results.append(el('h4', modes[result.mode] + ' · ' + result.rounds + ' 轮'));
            if (result.wiki) results.append(note(result.wiki.topic + ' · 当前修订 ' + result.wiki.revision));
            for (const line of result.answer.split('\n')) results.append(el('p', line));
            for (const gap of result.gaps) results.append(note('证据不足 · ' + gap));
            suggestEvidence({ui, results, note, state, query: data.query, result, current});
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
            else item.append(original(hit.id, hit, current));
            results.append(item);
        });
    };
    home.append(bar(button('查知识库', () => lookup(false), 'secondary'),
        button('智能研读', () => lookup(true))), results);
}
