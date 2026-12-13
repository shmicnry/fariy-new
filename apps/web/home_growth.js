import {wikiPanel} from './home_wiki.js';
import {taskPanel} from './home_task_ui.js';

export async function growthPanel(context) {
    const {ui, space, state, section, input, note, bar, update} = context;
    const {button, confirmButton, api, el, validateFields} = ui;
    await wikiPanel(context);
    await taskPanel(context);
    const path = 'growth/' + space;
    const area = section('学习成果与技能');
    let data;
    try {
        data = await api('home/' + path);
    } catch {
        area.append(note('暂时读不到学习成果，请刷新家中状态。'));
        return;
    }
    area.append(note('在「任务与续办」中选择一份资料。Fairy 会先摘录原句，再用其他样例检验方法。技能自动复习限生活空间，各空间可单独设置定向研读。'));
    if (!data.lessons.length) area.append(note('还没有完成的研读。'));
    for (const lesson of data.lessons) {
        const row = el('article', undefined, 'memory-row');
        row.append(el('h4', lesson.title + ' · 第 ' + lesson.version + ' 版'),
            note(lesson.location + ((lesson.sample_truncated ?? lesson.partial) ? ' · 仅读取前 32,000 字' : '')),
            el('p', lesson.summary), note((lesson.verified ? '方法通过样例验证' : '只保留原文摘录') +
                ' · 检查 ' + lesson.checks + ' 次 · 复习 ' + lesson.reviews + ' 次'));
        if (space === 'life' && lesson.self_question && !lesson.partial) {
            row.append(el('strong', '我想再弄清楚'), el('p', lesson.self_question),
                note(lesson.question_reviews ? '已对照原文复核 ' + lesson.question_reviews + ' 次' : '下次复习时对照原文核对'));
        }
        area.append(row);
    }
    area.append(note('可学习固定比例换算、字段提取和相关原句筛选。带偏移的温标换算和文本模板各需单独一份资料，每行一例，前两例用于归纳，另需至少两例检验，输入不能重复。'),
        note('温标换算可写「0 C => 32 F」，试用时输入「1 C」。仅支持摄氏、华氏和开尔文，数值用最多 9 位的整数。请核对样例推导出的公式。'),
        note('文本模板每行都要标记，如「文本示例：A12 => 单号【A12】」。试用时输入「E90」。输入限 1 至 32 位英文字母和数字，每一位的大小写或数字类型须与样例一致，固定前后缀各不超过 16 字。'));
    if (!data.skills.length) return;
    area.append(el('h4', '可复用的方法'));
    for (const skill of data.skills) {
        const row = el('article', undefined, 'memory-row');
        const endpoint = path + '/skills/' + skill.id;
        row.append(el('h4', skill.title + ' · ' + skill.method),
            note(skill.example + ' · 检验 ' + skill.checks + ' 次 · 使用 ' + skill.uses + ' 次'));
        if (skill.coverage) row.append(note('依据 · ' + skill.coverage));
        const actions = bar();
        const output = el('div');
        output.setAttribute('aria-live', 'polite');
        if (state.tools.includes('skills')) {
            const sample = input(row, '试用输入', 'textarea', {required: true, maxChars: 8000, rows: 2});
            actions.append(button('试用技能', async () => {
                if (!validateFields(sample)) return false;
                output.replaceChildren();
                try {
                    const result = await api('home/' + endpoint + '/run', 'POST', {text: sample.value});
                    for (const line of result.output.split('\n')) output.append(el('p', line));
                } catch {
                    output.append(note('没有得到结果。请核对样例格式、空间权限和来源是否仍然有效。'));
                }
            }));
        }
        actions.append(confirmButton('停用方法', '停用这个方法', '保留学习记录，当前版本不会再次启用该方法。',
            () => update(endpoint + '/reject')));
        row.append(actions, output);
        area.append(row);
    }
}
