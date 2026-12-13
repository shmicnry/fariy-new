const maxChars = 120;

export async function comparePanel({ui, space, section, bar, note, input, state}) {
    const {el, button, api, validateFields} = ui;
    const area = section('来源交叉核对');
    const allowed = () => state.space === space && state.tools.includes('search');
    if (!allowed()) {
        area.append(note('请在当前空间设置中开启检索与研读，再核对来源。'));
        return;
    }
    const topic = input(area, '核对主题', 'input', {
        required: true, maxChars, help: '输入主语或“主语的字段”，例如“项目A”或“项目A的截止日”。只查当前空间。'
    });
    const output = el('div');
    output.setAttribute('aria-live', 'polite');
    let generation = 0;
    function clear() {
        generation++;
        output.replaceChildren();
    }
    topic.addEventListener('input', clear);
    area.addEventListener('toggle', () => { if (!area.open) clear(); });

    function card(group) {
        const item = el('article', undefined, 'memory-row');
        const status = group.status === 'conflict' ? '冲突待核对' : '来源一致';
        item.append(el('h4', group.subject + '的' + group.field + ' · ' + status));
        const columns = el('div', undefined, 'home-grid');
        for (const {value, sources} of group.values) {
            const column = el('div');
            column.append(el('strong', value + ' · ' + sources.length + ' 份来源'));
            for (const source of sources) {
                column.append(note(source.title + ' · 第 ' + source.version + ' 版 · ' + source.location),
                    el('p', source.quote));
            }
            columns.append(column);
        }
        item.append(columns);
        return item;
    }

    const run = button('核对来源', async () => {
        clear();
        if (!allowed() || !validateFields(topic)) return false;
        const query = topic.value.normalize('NFKC').trim().replace(/\s+/gu, ' ');
        if ([...query].length > maxChars || !/[a-z0-9\u3400-\u9fff]/i.test(query)
            || /[\p{C}\p{Zl}\p{Zp}]/u.test(topic.value)) {
            output.append(note('请填写 120 字以内的主题，去掉换行和不可见字符。'));
            return false;
        }
        const request = generation;
        const current = () => generation === request && area.isConnected && area.open && allowed();
        try {
            const result = await api('home/compare/' + space, 'POST', {query});
            if (!current()) return false;
            if (result.space !== space || result.query !== query) throw Error('unexpected_comparison');
            if (!result.groups.length) {
                output.append(note('没有找到两份可对照的来源。请核对主题名称，或收录更多含明确字段的资料。'));
            } else {
                const count = result.groups.filter(group => group.status === 'conflict').length;
                output.append(note('待核对 ' + count + ' 项 · 来源一致 ' + (result.groups.length - count)
                    + ' 项。同稿只计一次，请根据原文判断。'), ...result.groups.map(card));
            }
        } catch {
            if (current()) output.replaceChildren(note('核对失败，请检查空间权限并刷新后重试。'));
            return false;
        }
    }, 'secondary');
    topic.addEventListener('keydown', event => {
        if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) {
            event.preventDefault();
            run.click();
        }
    });
    area.append(bar(run), output);
}
