import {displayTime} from './display-time.js';
const spaces = {life: '生活空间', work: '工作空间', research: '研究空间'};

// Reading chats is a separate owner action, never a side effect of refreshing Home.
export function clipPanel({ui, state, space, section, bar, note, input, select}) {
    if (!state.tools.includes('import')) return;
    const {api, el, button, confirmButton, validateFields} = ui;
    const area = section('从聊天收录知识');
    area.append(note('点「查看候选」后，本机才会从近 30 天你发的文字里筛选计划、偏好和事实。仅收录你逐条确认的原话，删除原话或话题会同步撤回。'));
    const target = select(area, '收录空间', spaces);
    target.value = space;
    const results = el('div');
    results.setAttribute('aria-live', 'polite');
    let generation = 0;
    function clear() {
        generation++;
        results.replaceChildren();
    }
    target.addEventListener('change', clear);
    area.addEventListener('toggle', () => { if (!area.open) clear(); });

    function card(item, current) {
        const row = el('article', undefined, 'memory-row');
        const when = displayTime(new Date(item.created_at),{zone:'Asia/Shanghai'});
        row.append(el('h4', item.category + ' · ' + spaces[item.space]),
            note('聊天原话 · ' + when + ' 北京时间'), el('p', item.text));
        const title = input(row, '知识标题', 'input', {required: true, maxChars: 160});
        title.value = item.title;
        title.dispatchEvent(new Event('input'));

        let pending = false;
        async function decide(save) {
            if (!current() || pending) return false;
            if (save && !validateFields(title)) return false;
            pending = true;
            const data = {review: item.review, space: item.space, confirmed: true};
            if (save) data.title = title.value.trim();
            try {
                await api('home/clips/' + encodeURIComponent(item.turn_id) + (save ? '/save' : '/ignore'), 'POST', data);
            } catch (error) {
                if (current()) {
                    clear();
                    results.append(note('未能核实处理结果，请重新查看候选。'));
                }
                throw error;
            }
            if (!current()) return;
            row.replaceChildren(note(save ? '已收录到' + spaces[item.space] + '。' : '已忽略，不会再次推荐这条消息。'));
            if (save) row.append(button('刷新知识库', ui.refresh, 'secondary'));
        }

        const save = confirmButton('确认收录', '收录到' + spaces[item.space],
            '将这条原话完整保存到所选空间，供 Fairy 检索和研读。请先核对内容和标题。', () => decide(true), 'primary');
        title.addEventListener('input', () => {
            save.disabled = !title.value.trim() || Array.from(title.value).length > 160;
        });
        const ignore = confirmButton('忽略', '忽略这条候选',
            '只保留忽略标记，所有空间都不再推荐这条消息。原聊天不会删除。', () => decide(false), 'secondary');
        row.append(bar(save, ignore));
        return row;
    }

    const show = button('查看候选', async () => {
        clear();
        const id = generation, selected = target.value;
        const current = () => generation === id && area.isConnected !== false && area.open && selected === target.value;
        const {items} = await api('home/clips?space=' + encodeURIComponent(selected));
        if (!current()) return false;
        for (const item of items) {
            if (item.space === selected) results.append(card(item, current));
        }
        if (!results.children.length) results.append(note('近 30 天暂时没有合适的候选。'));
        return false;
    });
    area.append(bar(show, button('清空预览', clear, 'secondary')), results);
}
