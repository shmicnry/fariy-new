const states = {
    waiting: '等待可核实的本地原文和空闲时段',
    occupied: '已有研读方向，暂不安排',
    studying: '已安排到回忆练习',
    paused: '研读已暂停'
};

export async function gapPanel({ui, state, space, section, bar, note, update}) {
    const {api, el, button, confirmButton} = ui;
    const area = section('知识缺口与研读计划');
    const path = 'gaps/' + space;
    let data;
    try {
        data = await api('home/' + path);
        if (!Array.isArray(data?.items)) throw new Error('invalid_gap_state');
    } catch {
        area.append(note('暂时无法读取知识缺口，请刷新家中状态。'));
        return;
    }
    const allowed = state.tools.includes('learn') && state.tools.includes('search');
    const configure = () => update(path, 'PUT', {enabled: !data.enabled, revision: data.revision});
    area.append(note('仅在本空间发现证据不足的查询。只记下简短方向，跳过共享查询。' +
        '找到可核实的已收录原文后，按自主活动的时段和次数生成回忆题，不联网或另行收录文件。'));
    if (data.enabled) {
        area.append(confirmButton('关闭缺口研读', '关闭本空间的缺口研读',
            '清除待处理方向及其自动生成的练习。保留手动研读方向和原始资料。', configure));
    }
    if (!allowed) {
        area.append(note('请先允许本空间检索和学习。'));
        return;
    }
    if (!data.enabled) {
        area.append(confirmButton('开启缺口研读', '开启本空间的缺口研读',
            '仅处理开启后的智能研读和已授权的聊天查库。不会替换已有或暂停的研读方向。', configure));
        return;
    }
    area.append(note('需要开启自主活动、自动学习和阅读。最多保留 12 个方向，已有研读方向优先。'));
    if (!data.items.length) area.append(note('还没有待补充的方向。'));
    for (const item of data.items) {
        const row = el('article', undefined, 'memory-row');
        const cause = item.cause === 'second' ? '需要独立出处交叉核对' : '原查询缺少证据';
        row.append(el('h4', item.topic), note(cause + ' · ' + states[item.status]));
        if (item.review) row.append(note(item.review));
        const controls = bar();
        if (item.status === 'studying') {
            controls.append(button('暂停研读',
                () => update('study/' + space + '/pause', 'POST', {revision: item.plan_revision}), 'secondary'));
        }
        controls.append(confirmButton('忽略此方向', '忽略这一方向',
            '停止自动研读并清除此方向的练习。只保留去重指纹，以后不会自动重新安排。',
            () => update(path + '/' + item.id + '/ignore', 'POST', {revision: item.revision})));
        row.append(controls);
        area.append(row);
    }
}
