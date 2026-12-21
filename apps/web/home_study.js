import {displayTime} from './display-time.js';
const outcomes = {
    running: '正在提取资料',
    studied: '从已有资料中准备了回忆题', collected: '从书房收录资料并准备了回忆题',
    indexed: '资料已收录，未找到合适的填空句', duplicate: '跳过重复或曾撤回的资料',
    resource_low: '本机资源不足，请稍后再试', book_extract_failed: '无法提取正文，请检查文件',
    home_stopped: '研读已停止'
};

const date = value => displayTime(new Date(value));

export async function studyPanel({ui, state, space, section, bar, note, input, select, update}) {
    const {api, button, confirmButton, el, validateFields} = ui;
    const area = section('自动研读与回忆练习');
    const path = 'study/' + space;
    let data;
    try {
        data = await api('home/' + path);
    } catch {
        area.append(note('暂时读不到研读方向，请刷新家中状态。'));
        return;
    }
    const {plan, progress, question, reviewed} = data;
    const controls = bar();
    if (plan) {
        area.append(el('h4', plan.topic + (plan.enabled ? ' · 已启用' : ' · 已暂停')));
        if (plan.enabled) controls.append(button('暂停研读',
            () => update(path + '/pause', 'POST', {revision: plan.revision}), 'secondary'));
        controls.append(confirmButton('撤销研读方向', '撤销当前研读方向',
            '停止定向研读并清除这一方向的练习。已收录的资料需在知识库中另行撤回。' +
            (space === 'life' ? '生活空间会恢复原有自主搜集设置。' : ''),
            () => update(path + '?revision=' + plan.revision, 'DELETE')));
        area.append(controls);
    }
    if (!state.tools.includes('search') || !state.tools.includes('learn')) {
        area.append(note('请先在空间设置中允许检索和学习。'));
        return;
    }
    area.append(note('每个空间可启用一个方向。只在当前空间匹配关键词，不会访问共享资料或联网。' +
        '每次最多研读一份，最多保留 24 道题，与自主活动共用每日次数和间隔。'));
    const topic = input(area, '研读方向', 'input', {required: true, maxChars: 120});
    topic.value = plan?.topic || '';
    topic.dispatchEvent(new Event('input'));
    const modes = {existing: '只用已收录的资料'};
    if (state.tools.includes('import')) modes.shelf = '也收录本空间书房中标题包含全部关键词的文档';
    const mode = select(area, '资料范围', modes);
    mode.value = plan?.collect && modes.shelf ? 'shelf' : 'existing';
    // Scoped to this render. A suggestion can fill only a pristine form, never save it.
    if (!plan && state.studyDraft) state.studyDraft.fill = value => {
        if (!area.isConnected || state.space !== space || topic.value || mode.value !== 'existing') return false;
        topic.value = value;
        topic.dispatchEvent(new Event('input'));
        area.open = true;
        topic.focus();
        return true;
    };
    if (!modes.shelf) area.append(note('自动收录还需在此空间允许导入。'));
    const save = async () => {
        if (!validateFields(topic)) return false;
        await update(path, 'PUT', {
            revision: plan?.revision || 0, topic: topic.value.trim(), collect: mode.value === 'shelf'
        });
    };
    area.append(plan ? confirmButton(plan.enabled ? '更新研读方向' : '恢复研读', '确认启用这个方向',
        '更换方向会清除之前的练习记录。只调整资料范围会保留练习。', save, 'primary') : button('启用自动研读', save));
    if (!data.ready) area.append(note('自动研读需要开启自主活动、自动学习、看书和有效的每日次数，' +
        '并允许所选范围的工具。Fairy 会按「求助与安静时段」里的设置安排研读。'));
    if (!plan) return;
    if (plan.last_at) area.append(note('上次处理 ' + date(plan.last_at) + ' · ' +
        (outcomes[plan.last_result] || '请核对当前空间的文件和权限')));
    if (!progress.total) {
        area.append(note('暂无练习。请提供与方向相关的资料，或等到下一个可研读时段。'));
        return;
    }
    area.append(el('h4', '主动回忆'), note('共 ' + progress.total + ' 题 · 到期 ' + progress.due +
        ' 题 · 答对 ' + progress.correct + ' / ' + progress.attempts + ' 次'));
    if (progress.total >= 24) area.append(note('已达到练习上限，可先复习或更换方向。'));
    if (!plan.enabled) return;
    const output = el('div');
    output.setAttribute('aria-live', 'polite');
    const render = result => {
        output.replaceChildren();
        if ('correct' in result) {
            output.append(el('h4', result.correct ? '答对了' : '对照原文再试一次'),
                note('下次复习 ' + date(result.next_due)));
        }
        output.append(el('p', '原文答案 · ' + result.expected), note(result.relation));
        for (const item of result.evidence) {
            output.append(el('h4', item.title + ' · 第 ' + item.version + ' 版'),
                note(item.location), el('p', item.quote));
        }
    };
    const expired = () => output.replaceChildren(note('题目或资料已变更。请刷新家中状态再试。'));
    if (question) {
        const exercise = el('article', undefined, 'memory-row');
        if (question.source) exercise.append(note(question.source));
        exercise.append(note('凭记忆补全原句，按原文核对。答错后 10 分钟重试，连续答对后间隔 1、3、7、14、30 天。'),
            el('p', question.prompt));
        const answer = input(exercise, '回忆答案', 'input', {required: true, maxChars: 120});
        let pending = false;
        const check = async skip => {
            if (pending || (!skip && !validateFields(answer))) return false;
            pending = true;
            output.replaceChildren();
            try {
                const result = await api('home/' + path + '/answer', 'POST', {
                    id: question.id, revision: question.revision, answer: skip ? '' : answer.value.trim()
                });
                render(result);
            } catch {
                expired();
            } finally {
                answer.value = '';
                exercise.replaceChildren(button('刷新练习', () => ui.refresh(), 'secondary'));
            }
        };
        exercise.append(bar(button('核对答案', () => check(false)),
            button('想不起来，查看答案', () => check(true), 'secondary')));
        area.append(exercise);
    } else if (progress.next_due) {
        area.append(note('下一次复习 ' + date(progress.next_due)));
    }
    area.append(output);
    for (const item of reviewed) {
        area.append(bar(button('回看原文', async () => {
            output.replaceChildren();
            try {
                render(await api('home/' + path + '/evidence', 'POST', {id: item.id}));
            } catch {
                expired();
            }
        }, 'secondary'), note('连续答对 ' + item.streak + ' 次 · 下次 ' + date(item.due))));
    }
}
