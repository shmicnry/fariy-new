import {evidenceDrawer, sectionNav, linkSection} from './workspace.js';
import {
    explain
} from './p1.js';

function draftQuestionEditor(ui, draft, parent) {
    const {el, controlLabel, validateFields} = ui;
    const questions = [];
    let nextQuestion = 0;
    const container = el('div', undefined, 'draft-questions');
    const addButton = (text, action) => {
        const b = el('button', text, 'button button-secondary');
        b.type = 'button';
        b.addEventListener('click', action);
        return b;
    };
    const addOne = addButton('添加草稿题目', () => addQuestion().focus());
    function renumber() {
        addOne.disabled = questions.length >= 5;
        questions.forEach((q, index) => {
            q.legend.textContent = '第 ' + (index + 1) + ' 题';
            q.remove.disabled = questions.length === 1;
            q.remove.setAttribute('aria-label', '移除草稿第 ' + (index + 1) + ' 题');
        });
    }
    function addQuestion(item = {question: '', choices: ['', ''], correct_index: 0}) {
        const group = el('fieldset');
        const legend = el('legend');
        group.append(legend);
        const stem = controlLabel('题干', el('textarea'), group, {rows: 2, maxChars: 1000, required: true});
        stem.value = item.question;
        stem.dispatchEvent(new Event('input'));
        const choices = el('div', undefined, 'draft-choices');
        group.append(choices);
        const rows = [];
        const name = 'draft-answer-' + draft.id + '-' + nextQuestion++;
        const syncChoices = () => {
            rows.forEach((row, i) => {
                row.title.textContent = '选项 ' + (i + 1);
                row.radio.setAttribute('aria-label', '将选项 ' + (i + 1) + ' 设为正确答案');
                row.remove.setAttribute('aria-label', '移除选项 ' + (i + 1));
                row.remove.disabled = rows.length <= 2;
            });
            appendChoice.disabled = rows.length >= 6;
        };
        const addChoice = (value, checked) => {
            const line = el('div', undefined, 'draft-choice');
            const label = el('label');
            const title = el('span');
            const text = el('textarea');
            text.rows = 1;
            text.value = value;
            text.required = true;
            text.addEventListener('input', () => text.setCustomValidity(''));
            label.append(title, text);
            const radio = el('input');
            radio.type = 'radio';
            radio.name = name;
            radio.checked = checked;
            const remove = addButton('移除', () => {
                const index = rows.findIndex(row => row.text === text);
                rows.splice(index, 1);
                line.remove();
                syncChoices();
                rows[Math.min(index, rows.length - 1)].text.focus();
            });
            rows.push({text, radio, title, remove});
            line.append(radio, label, remove);
            choices.append(line);
            syncChoices();
            return text;
        };
        const appendChoice = addButton('添加选项', () => addChoice('', false).focus());
        const remove = addButton('移除本题', () => {
            const index = questions.findIndex(q => q.stem === stem);
            questions.splice(index, 1);
            group.remove();
            renumber();
            questions[Math.min(index, questions.length - 1)].stem.focus();
        });
        const footer = el('div', undefined, 'action-strip');
        footer.append(appendChoice, remove);
        group.append(el('small', '单选标记为标准答案。', 'muted'), footer);
        questions.push({stem, rows, legend, remove});
        container.append(group);
        item.choices.forEach((v, i) => addChoice(v, i === item.correct_index));
        renumber();
        return stem;
    }
    draft.questions.forEach(addQuestion);
    parent.append(container, addOne);
    return () => {
        const result = [];
        for (const {stem, rows} of questions) {
            if (!validateFields(stem)) return null;
            const values = [];
            for (const {text} of rows) {
                const v = text.value.trim();
                text.setCustomValidity(!v ? '请填写选项。' : Array.from(v).length > 1000 ? '每项最多 1,000 个字符。'
                    : values.includes(v) ? '选项内容须各不相同。' : '');
                if (!text.reportValidity()) { text.focus(); return null; }
                values.push(v);
            }
            const correct = rows.findIndex(row => row.radio.checked);
            if (correct === -1) {
                rows[0].radio.focus();
                throw Error('请为每道题选择一个标准答案。');
            }
            result.push({question: stem.value.trim(), choices: values, correct_index: correct});
        }
        return result;
    };
}

export function showQuizReview(ui, attemptId) {
    return evidenceDrawer(ui, '错题复盘', async () => {
        const [runs, quizzes] = await Promise.all([ui.api('learning/assessment-runs'), ui.api('learning/quizzes')]);
        const run = runs.find(item => item.id === attemptId);
        return {run, quiz: quizzes.find(item => item.id === run?.quiz_id)};
    }, ({run, quiz}) => {
        const body = ui.el('section');
        if (!quiz?.source_eligible || !run?.source_eligible || run.status !== 'completed') {
            body.append(ui.el('p', '测验、作答或引用材料已不可用。', 'muted'));
            return body;
        }
        body.append(ui.el('h3', quiz.title), ui.el('p', (run.mode === 'open_book' ? '开卷' : '闭卷') +
            ' · 答对 ' + run.correct_count + ' / ' + run.total, 'muted'));
        const failed = (run.outcomes || []).filter(item => item.correct === false);
        if (!failed.length) body.append(ui.el('p', '没有可核对的错题明细。', 'muted'));
        for (const item of failed) {
            const q = quiz.questions.find(question => question.question_id === item.question_id);
            if (!q) continue;
            const row = ui.el('article', undefined, 'memory-row');
            row.append(ui.el('h4', q.question), ui.el('p', '本次选择 · ' + (q.choices[item.selected_index] ?? '未记录')),
                ui.el('p', '标准答案 · ' + q.choices[q.correct_index]));
            body.append(row);
        }
        if (quiz.evidence) body.append(ui.el('h4', '出题原文依据'), ui.el('blockquote', quiz.evidence));
        return body;
    });
}

export async function renderAssessments(ui) {
    const {
        el,
        api,
        panel,
        button,
        controlLabel,
        validateFields,
        confirmButton
    } = ui;
    const make = (parent, title, type, options) => controlLabel(title, el(type), parent, options);
    const form = panel('固定题目测验');
    form.append(el('p', '由你预先确定答案，本地模型作答、程序评分。开卷使用你选择的原文依据；闭卷不提供材料。分数不代表模型参数已学习或具备通用迁移能力。', 'muted'));
    const editor = el('div', undefined, 'exam-editor');
    const group = (label, parent) => {
        const fields = el('fieldset');
        fields.append(el('legend', label));
        parent.append(fields);
        return fields;
    };
    form.append(editor);
    const materialFields = group('材料与依据', editor);
    const questionFields = group('题目与答案', editor);
    const title = make(materialFields, '测验名称', 'input', {maxChars: 160, required: true});
    const source = el('select');
    source.classList.add('source-select');
    const sourceMaterials = await api('learning/sources');
    if (!sourceMaterials.length) {
        const empty = el('option', '请先在「学习中心」添加材料');
        empty.value = '';
        empty.disabled = true;
        empty.selected = true;
        source.append(empty);
    }
    for (const material of sourceMaterials) {
        const option = el(
            'option',
            material.title
        );
        option.value = material.id;
        option.disabled = !material.source_eligible;
        if (!material.source_eligible) option.textContent += '（当前不可用）';
        source.append(option);
    }
    const firstEligible = [...source.options].find(option => !option.disabled);
    const sourceAction = () => {
        const link = el('a', sourceMaterials.length ? '复核材料来源' : '添加学习材料', 'button button-secondary');
        if (sourceMaterials.length) linkSection(link, 'world', 2);
        else linkSection(link, 'learning', 1);
        return link;
    };
    if (firstEligible) source.value = firstEligible.value;
    else materialFields.append(sourceAction());
    controlLabel('引用材料', source, materialFields, {required: true});
    const evidence = make(materialFields, '原文依据', 'textarea', {rows: 6, maxChars: 4000, required: true});
    const question = make(questionFields, '题干', 'textarea', {rows: 2, maxChars: 1000, required: true}),
        options = make(questionFields, '备选答案', 'textarea', {rows: 3, required: true, help: '每行填一个答案，共 2–6 个，每个最多 1,000 个字符。'}),
        correct = make(questionFields, '正确选项序号', 'input', {required: true, help: '从 1 开始。'});
    correct.type = 'number';
    correct.min = 1;
    correct.max = 6;
    correct.value = 1;
    const items = [];
    const preview = el('section', undefined, 'exam-sequence');
    preview.setAttribute('aria-label', '已加入的题目');
    const drawPreview = () => {
        preview.replaceChildren();
        if (!items.length) return;
        preview.append(el('h3', '已加入 ' + items.length + ' / 10 题'));
        items.forEach((item, index) => {
            const entry = el('div', undefined, 'exam-sequence-item');
            const copy = el('div');
            copy.append(el('strong', '第' + (index + 1) + '题：' + item.question),
                el('small', '正确答案 · ' + item.choices[item.correct_index], 'muted'));
            const remove = el('button', '移除', 'button button-secondary');
            remove.type = 'button';
            remove.setAttribute('aria-label', '移除第' + (index + 1) + '题');
            remove.onclick = () => {
                items.splice(index, 1);
                drawPreview();
                (preview.querySelector('button') || question).focus();
            };
            entry.append(copy, remove);
            preview.append(entry);
        });
    };
    const add = () => {
        if (!validateFields(question, options, correct)) return false;
        const choices = options.value.split('\n').map(x => x.trim()).filter(Boolean),
            index = Number(correct.value) - 1;
        if (!question.value.trim() || choices.length < 2 || choices.length > 6 || !Number.isInteger(index) || index < 0 || index >= choices.length) throw Error('请填写题目、2–6个选项，并选择正确答案序号');
        if (choices.some(choice => Array.from(choice).length > 1000)) throw Error('每个备选答案最多 1,000 个字符。');
        if (items.length >= 10) throw Error('每份测验最多10题');
        items.push({
            question: question.value.trim(),
            choices,
            correct_index: index
        });
        drawPreview();
        question.value = '';
        question.dispatchEvent(new Event('input'));
        options.value = '';
        correct.value = 1
    };
    questionFields.append(button('加入题目', add));
    form.append(preview);
    form.append(el('p', '每份1–10题。标准答案只用于程序评分，不会发送给模型。', 'muted'), button('保存固定题目', async () => {
        if (!validateFields(title, source, evidence)) return false;
        if ((question.value.trim() || options.value.trim()) && add() === false) return false;
        if (!items.length) {
            question.focus();
            throw Error('请先填写并加入一道题目。');
        }
        await api('learning/quizzes', 'POST', {
            title: title.value,
            source_id: source.value,
            evidence: evidence.value,
            questions: items
        });
        selectAssessment(0);
        await ui.refresh()
    }));

    const drafts = panel('模型测题草稿');
    const pending = (await api('learning/quizzes/drafts')).filter(draft => draft.status === 'pending_review');
    const generator = el('details', undefined, 'exam-generator');
    generator.open = pending.length === 0;
    generator.append(el('summary', '新建模型测题草稿'));
    drafts.append(generator);
    generator.append(el(
        'p',
        '本地模型只生成候选题。你必须核对原文、修改答案并确认后，草稿才会变成可执行测验。',
        'muted'
    ));
    const draftFields = el('div', undefined, 'paired-fields');
    const draftContent = el('div');
    const draftSettings = el('div');
    draftFields.append(draftContent, draftSettings);
    generator.append(draftFields);
    const draftTitle = make(draftContent, '草稿名称', 'input', {maxChars: 160, required: true});
    const draftSource = el('select');
    draftSource.classList.add('source-select');
    controlLabel('引用材料', draftSource, draftContent, {required: true});
    const draftEvidence = make(draftSettings, '原文依据', 'textarea', {rows: 3, maxChars: 4000, required: true});
    const draftCount = make(draftSettings, '生成题数', 'input', {required: true});
    draftCount.type = 'number';
    draftCount.min = 1;
    draftCount.max = 5;
    draftCount.value = 3;
    for (const material of sourceMaterials) {
        const option = el('option', material.title);
        option.value = material.id;
        option.disabled = !material.source_eligible;
        draftSource.append(option);
    }
    if (firstEligible) draftSource.value = source.value;
    else draftContent.append(sourceAction());
    generator.append(
        button('生成待审阅草稿', async () => {
            if (!validateFields(draftTitle, draftSource, draftEvidence, draftCount)) return false;
            const result = await api('learning/quizzes/drafts', 'POST', {
                source_id: draftSource.value,
                title: draftTitle.value,
                evidence: draftEvidence.value,
                question_count: Number(draftCount.value),
            });
            if (result.status === 'failed') {
                throw Error('草稿生成失败：' + explain(result.error));
            }
            await ui.refresh();
        })
    );
    if (pending.length) drafts.append(el('h3', '待审阅 · ' + pending.length));
    for (const draft of pending) {
        const row = el('article', undefined, 'memory-row');
        const reviewTitle = el('input');
        reviewTitle.value = draft.title;
        row.append(
            el('h3', draft.title),
            el('p', '模型 ' + draft.model + ' · 待人工审阅 · 尚不可执行', 'route-note'),
            el('blockquote', draft.evidence)
        );
        controlLabel('测验名称', reviewTitle, row, {maxChars: 160, required: true});
        const readQuestions = draftQuestionEditor(ui, draft, row);
        row.append(
            button('确认并创建测验', async () => {
                if (!validateFields(reviewTitle)) return false;
                const questions = readQuestions();
                if (!questions) return false;
                await api(
                    'learning/quizzes/drafts/' + draft.id + '/approve',
                    'POST',
                    {
                        revision: draft.revision,
                        title: reviewTitle.value,
                        questions,
                    }
                );
                selectAssessment(0);
                await ui.refresh();
            }),
            confirmButton(
                '拒绝这份草稿',
                '拒绝模型草稿',
                '拒绝后不能执行，也不会创建测验。',
                async () => {
                    await api(
                        'learning/quizzes/drafts/' + draft.id + '/reject',
                        'POST',
                        {
                            revision: draft.revision,
                            reason: 'owner_rejected_model_draft',
                        }
                    );
                    await ui.refresh();
                },
                'secondary'
            )
        );
        row.classList.add('exam-draft-review');
        drafts.append(row);
    }
    const quizzes = panel('本机作答');
    const [bank, attempts] = await Promise.all([api('learning/quizzes'), api('learning/assessment-runs')]);
    const runs = [...attempts].reverse();
    const quizTitles = new Map(bank.map(quiz => [quiz.id, quiz.title]));
    const bankContent = el('div', undefined, 'exam-bank-content');
    quizzes.append(bankContent);
    if (!bank.length) bankContent.append(el('p', '题库为空。保存固定题目或确认模型草稿后，即可开始作答。', 'workspace-empty'));
    for (const q of bank) {
        const row = el('article', undefined, 'memory-row exam-bank-row');
        const titleBlock = el('div');
        const actions = el('div', undefined, 'action-strip');
        row.append(titleBlock, actions);
        titleBlock.append(el('h3', q.title), el('p', '题目 ' + q.questions.length + ' 道' + (q.source_eligible ? '' : '；来源已失效')));
        for (const [mode, label] of [['open_book', '开卷作答'], ['closed_book', '闭卷作答']]) {
            const start = button(label, async () => {
                const r = await api('learning/quizzes/' + q.id + '/runs', 'POST', {mode});
                if (r.status === 'failed') throw Error('作答失败：' + explain(r.error));
                selectAssessment(3);
                await ui.refresh();
            });
            start.disabled = q.source_eligible === false;
            actions.append(start);
        }
        if (q.source_eligible === false) {
            const review = el('a', '复核来源', 'button button-secondary');
            linkSection(review, 'world', 2);
            actions.append(review);
        }
        actions.append(confirmButton(
            '撤回这份测验',
            '撤回固定测验',
            '撤回后不能再发起新的作答，已有关联记录会被标记失效。',
            async () => {
                await api('records/' + q.id + '?revision=' + q.revision, 'DELETE');
                await ui.refresh()
            }
        ));
        bankContent.append(row)
    }
    if (runs.length || pending.length) {
        const desk = el('div', undefined, 'exam-bank-desk');
        const activity = el('aside', undefined, 'exam-activity');
        desk.append(bankContent, activity);
        quizzes.append(desk);
        if (pending.length) {
            const waiting = el('section');
            waiting.append(el('h3', '待审阅草稿'), el('p', pending[0].title),
                button('处理草稿 · ' + pending.length, () => { selectAssessment(2); return false; }, 'secondary'));
            activity.append(waiting);
        }
        if (runs.length) {
            const recent = el('section');
            recent.append(el('h3', '最近作答'));
            for (const run of runs.slice(0, 3)) {
                const brief = el('div', undefined, 'exam-brief');
                const mode = run.mode === 'open_book' ? '开卷' : '闭卷';
                brief.append(el('strong', quizTitles.get(run.quiz_id) || mode + '作答'),
                    el('small', mode + ' · ' + (run.status === 'completed' ? '答对 ' + run.correct_count + ' / ' + run.total : ui.statusName(run.status)), 'muted'));
                recent.append(brief);
            }
            recent.append(button('查看作答记录', () => { selectAssessment(3); return false; }, 'secondary'));
            activity.append(recent);
        }
    }
    const results = panel('测验结果');
    if (!runs.length) results.append(el('p', '暂无作答记录。可以从题库选择开卷或闭卷作答。', 'workspace-empty'));
    for (const r of runs) {
        const row = el('article', undefined, 'memory-row exam-result');
        const meta = el('div');
        const mode = r.mode === 'open_book' ? '开卷' : '闭卷';
        meta.append(el('h3', quizTitles.get(r.quiz_id) || (mode + '作答')), el('small', mode + ' · ' + r.model, 'muted'));
        row.append(meta, el('strong', r.status === 'completed' ? '答对 ' + r.correct_count + ' / ' + r.total : r.error || ui.statusName(r.status)));

        if (r.status === 'completed' && r.total > 0 && Number.isFinite(r.correct_count)) {
            const progress = el('progress', undefined, 'exam-score');
            progress.max = r.total;
            progress.value = r.correct_count;
            progress.setAttribute('aria-label', '本次测验答对题数');
            progress.setAttribute('aria-valuetext', r.correct_count + ' / ' + r.total);
            row.append(progress);
        }
        if (r.status === 'completed' && r.source_eligible && r.correct_count < r.total) {
            const actions = el('div', undefined, 'action-strip exam-followup');
            const queue = el('a', '查看自主复习候选', 'button button-secondary');
            linkSection(queue, 'evolution', 1);
            actions.append(button('复盘错题', () => showQuizReview(ui, r.id), 'secondary'), queue);
            row.append(actions);
        }
        if (r.status === 'completed' && !r.source_eligible) {
            row.append(el('p', '来源已失效，这次得分不再计入当前学习效果。', 'route-note'));
        }
        if (r.status === 'pending') row.append(button('停止本次作答', async () => {
            await api('learning/assessment-runs/' + r.id + '/cancel', 'POST', {});
            await ui.refresh()
        }));
        results.append(row)
    }
    form.before(quizzes);
    const selectAssessment = sectionNav(ui, 'assessment', [
        ['题库', quizzes, bank.length], ['手工出题', form], ['模型草稿', drafts, pending.length], ['作答记录', results, runs.length]
    ], bank.length ? 0 : pending.length ? 2 : 1);
}
