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
    area.append(note('在「任务与续办」中选择一份资料。Fairy 会先摘录原句，再用其他样例检验方法。只有生活空间参与自主复习。'));
    if (!data.lessons.length) area.append(note('还没有完成的研读。'));
    for (const lesson of data.lessons) {
        const row = el('article', undefined, 'memory-row');
        row.append(el('h4', lesson.title + ' · 第 ' + lesson.version + ' 版'),
            note(lesson.location + (lesson.partial ? ' · 仅读取前 32,000 字' : '')),
            el('p', lesson.summary), note((lesson.verified ? '方法通过样例验证' : '只保留原文摘录') +
                ' · 检查 ' + lesson.checks + ' 次 · 复习 ' + lesson.reviews + ' 次'));
        area.append(row);
    }
    if (!data.skills.length) return;
    area.append(el('h4', '可复用的方法'), note('方法来自你的示例。换算只验证正整数间的固定比例，请先核对适用条件。'));
    for (const skill of data.skills) {
        const row = el('article', undefined, 'memory-row');
        const endpoint = path + '/skills/' + skill.id;
        row.append(el('h4', skill.title + ' · ' + skill.method),
            note(skill.example + ' · 检验 ' + skill.checks + ' 次 · 使用 ' + skill.uses + ' 次'));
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
