const names = {game: '玩游戏', read: '看书', music: '听音乐', video: '看视频', douyin: '浏览抖音'};
const labels = {active: '进行中', paused: '已暂停', completed: '已达成'};
const advice = {
    revision_conflict: '目标刚有变化，已重新读取。请确认后再操作。',
    life_goal_exists: '这项活动已经有目标了。取消旧目标后可以重设。',
    life_title_invalid: '请换一个简短、不含敏感信息的名称。',
    life_day_out_of_range: '可复盘最近 30 天，请重新选择。',
    life_windows_full: '这个目标已暂停过太多次，请结束旧目标后重建。',
    home_activity_denied: '请先核对活动和桌面授权。',
    space_tool_disabled: '生活空间还未启用资料导入。'
};

export async function lifePanel({ui, state, section, bar, note, input, select}) {
    const {api, el, button, confirmButton, showToast} = ui;
    const prefs = state.preferences;
    const enabled = prefs.enabled && state.same_machine;
    const area = section('心情与生活目标');
    const body = el('div');
    area.append(body);
    const allowed = name => enabled && prefs.activities.includes(name)
        && (name !== 'read' || state.tools?.includes('import'))
        && (['read', 'game'].includes(name) || prefs.desktop_enabled);
    let sequence = 0;
    const load = async day => {
        const request = ++sequence;
        try {
            const data = await api('home/life' + (day ? '?day=' + encodeURIComponent(day) : ''));
            if (request === sequence) render(data);
        } catch {
            if (request === sequence) {
                body.replaceChildren(note('生活记录暂时不可用，请检查主人登录状态和服务版本。'),
                    bar(button('重新读取生活记录', () => load(), 'secondary')));
            }
        }
        return false;
    };
    const save = async (path, data, resource = 'goals') => {
        try {
            await api('home/life/' + resource + path, 'POST', data);
            await load();
        } catch (error) {
            const code = Object.keys(advice).find(key => String(error.message).includes(key));
            if (code === 'revision_conflict') await load();
            showToast(advice[code] || '无法确认结果，请刷新后再核对目标和活动授权。', 'error');
            return false;
        }
    };
    const goalRow = goal => {
        const row = el('div', undefined, 'record');
        row.append(el('h4', goal.title + ' · ' + labels[goal.status]),
            el('p', names[goal.activity] + ' · ' + goal.progress_days + ' / ' + goal.target_days + ' 天'));
        const meter = el('progress');
        meter.max = goal.target_days;
        meter.value = goal.progress_days;
        meter.setAttribute?.('aria-label', goal.title + '累计天数');
        row.append(meter);
        if (goal.days.length) row.append(note('计入日期 · ' + goal.days.join('、')));
        const change = op => () => save('/' + goal.id + '/' + op, {revision: goal.revision});
        const actions = [];
        if (goal.status === 'active') actions.push(button('暂停目标', change('pause'), 'secondary'));
        if (goal.status === 'paused' && allowed(goal.activity)) {
            actions.push(button('继续目标', change('resume'), 'secondary'));
        }
        const title = goal.status === 'completed' ? '结束目标' : '取消目标';
        actions.push(confirmButton(title, title + '？',
            '将清除目标名称与累计进度。已发生的活动仍保留在复盘中。', change('cancel')));
        row.append(bar(...actions));
        return row;
    };
    function render({today, mood, traits, personality, goals, review, plan, suggestion}) {
        const evidence = el('details', undefined, 'record-disclosure');
        evidence.append(el('summary', '查看心情依据'));
        for (const day of mood.evidence) {
            const marks = [];
            for (const key of day.verified) marks.push(names[key] + ' +' + day.points);
            for (const key of day.blocked) marks.push(names[key] + '受阻 −' + day.points);
            evidence.append(note(day.day + ' · ' + marks.join('、')));
        }
        if (!mood.evidence.length) evidence.append(note('这周还没有可核实的经历。'));
        const {persistence, variety} = personality;
        body.replaceChildren(el('h3', mood.label + ' · ' + mood.score),
            note('近 7 天核实活动 +' + mood.positive + '，受阻 −' + mood.setbacks +
                '。每类每天各计一次，今天各 14 分，逐日减少 2 分。心情范围 −100 到 100。'), evidence,
            el('h3', '近 28 天 · 性格成长'),
            el('p', '跨天坚持 · ' + persistence.score + ' / 100'),
            note('有 ' + persistence.days + ' 天延续了前一天的活动。'),
            el('p', '多样尝试 · ' + variety.score + ' / 100'),
            note('有 ' + variety.days + ' 天做了两类或更多活动。'),
            el('h4', '活动习惯与主人反馈'));
        const habits = Object.entries(traits).filter(([, value]) => value.days || value.feedback);
        habits.sort((a, b) => b[1].score - a[1].score);
        for (const [name, value] of habits) {
            body.append(el('p', names[name] + ' · ' + value.days + ' 天 · 习惯分 ' +
                value.score + ' / 100 · 你的反馈 ' + value.feedback));
        }
        if (!habits.length) body.append(note('还没有核实过的经历或主动反馈。'));
        body.append(note('越近的日子权重越高。成长或习惯分达到 10 会影响兴趣相近的选择。阅读不代表认可书中观点。' +
            '反馈只来自你的评价，撤回资料后重新计算。'), el('h3', '跨天目标'));
        for (const goal of goals) body.append(goalRow(goal));
        if (!goals.length) body.append(note('还没有生活目标。'));
        if (suggestion && allowed(suggestion.activity)) {
            const {activity, token, days, target_days: target} = suggestion;
            const decide = action => () => save('/' + action, {token}, 'suggestions');
            body.append(el('h4', 'Fairy 的提议 · ' + names[activity] + '累计 ' + target + ' 天'),
                note('近 7 天里有 ' + days + ' 天完成了这项活动，也收到了你的正向反馈。' +
                    '采纳后从现在开始累计，沿用原有活动权限和每日额度。'),
                bar(button('采纳建议', decide('accept')),
                    button('28 天内不再建议此项', decide('dismiss'), 'secondary')));
        }
        body.append(note('每项活动每天最多累计一天。只计目标生效时开始的完整棋局、实际阅读片段、' +
            '有进度的播放或核对过作品编号的浏览。浏览无法证明观看时长。暂停期间不计进度。'));
        const available = Object.entries(names).filter(([name]) =>
            allowed(name) && !goals.some(g => g.activity === name));
        if (available.length) {
            const activity = select(body, '目标活动', Object.fromEntries(available));
            const title = input(body, '目标名称（可选）');
            title.maxLength = 48;
            const days = input(body, '累计天数');
            Object.assign(days, {type: 'number', min: 2, max: 30, step: 1, value: '7'});
            body.append(bar(button('创建生活目标', () => {
                const count = Number(days.value);
                if (!Number.isInteger(count) || count < 2 || count > 30) {
                    showToast('累计天数请输入 2 到 30 的整数。', 'error');
                    return false;
                }
                return save('', {activity: activity.value, title: title.value.trim(), target_days: count});
            })));
        } else if (!enabled) body.append(note('启用本机居家活动后，可创建或继续生活目标。'));
        body.append(el('h3', review.day + ' · 单日复盘'));
        const date = input(body, '复盘日期');
        const first = new Date(today + 'T00:00:00Z');
        first.setUTCDate(first.getUTCDate() - 29);
        Object.assign(date, {type: 'date', value: review.day, min: first.toISOString().slice(0, 10), max: today});
        body.append(bar(button('查看复盘', () => load(date.value), 'secondary')));
        for (const item of review.items) {
            body.append(el('p', names[item.activity] + ' · 已核实 ' + item.verified + ' 次 · 受阻 ' + item.blocked + ' 次'));
        }
        if (!review.items.length) body.append(note('这天没有可核实的活动或受阻记录。'));
        body.append(note('按上海时间统计。切换日期仅更改单日复盘。'), el('h3', plan.day + ' · 明日计划'));
        for (const item of plan.items) body.append(note(item.reason));
        if (!plan.items.length) body.append(note('目前没有可推荐的活动。'));
        else body.append(note(plan.automatic ?
            '这是候选计划。明天只在空闲时，根据当时的授权、间隔和剩余次数重新选择。' :
            '自主活动已关闭。计划只供参考，需要你手动发起。'));
    }
    await load();
}
