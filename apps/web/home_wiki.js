import {displayTime} from './display-time.js';
export async function wikiPanel(context) {
    const {ui, space, state, section, input, note, bar, update} = context;
    const {button, confirmButton, api, el, validateFields} = ui;
    const area = section('关注的专题 Wiki');
    if (!state.tools.includes('search')) {
        area.append(note('请先允许当前空间检索资料，再关注或阅读专题。'));
        return;
    }
    const path = 'wiki/' + space;
    let topics;
    try {
        ({topics} = await api('home/' + path));
    } catch {
        area.append(note('暂时读不到专题，请刷新家中状态。'));
        return;
    }
    area.append(note('每个空间最多关注 50 个专题。资料变化后，Fairy 会逐个核对。打开专题时只摘录当前空间有效的原文。'));
    const name = input(area, '专题名称', 'input', {required: true, maxChars: 120});
    area.append(button('关注专题', async () => {
        if (!validateFields(name)) return false;
        await update(path, 'POST', {topic: name.value.trim()});
    }));
    if (!topics.length) area.append(note('还没有关注的专题，可以先填一个人名、项目或感兴趣的问题。'));
    for (const item of topics) {
        const row = el('article', undefined, 'memory-row');
        const endpoint = path + '/' + item.id;
        const output = el('div');
        output.setAttribute('aria-live', 'polite');
        const read = button('阅读专题', async () => {
            output.replaceChildren();
            try {
                const page = await api('home/' + endpoint);
                if (page.previous_revision !== page.current_revision) {
                    output.append(note('上次核对版本 ' + page.previous_revision + ' · 当前版本 ' + page.current_revision));
                } else {
                    output.append(note('当前版本 ' + page.current_revision));
                }
                if (!page.sections.length) output.append(note('目前没有找到可核实的原文。'));
                for (const part of page.sections) {
                    output.append(el('h4', '[' + part.citation + '] ' + part.title + ' · 第 ' + part.version + ' 版'),
                        note(part.location), el('p', part.digest));
                }
            } catch {
                output.append(note('专题暂时不可用，请核对空间权限和关注状态。'));
            }
        }, 'secondary');
        const remove = confirmButton('取消关注', '取消关注这个专题', '停止核对这个专题，保留所有原始资料。',
            () => update(endpoint, 'DELETE'));
        row.append(el('h4', item.topic + ' · 第 ' + item.revision + ' 版'),
            note('上次核对 ' + displayTime(new Date(item.checked_at)) + (item.dirty ? ' · 资料有变化，待复核' : '')),
            bar(read, remove), output);
        area.append(row);
    }
}
