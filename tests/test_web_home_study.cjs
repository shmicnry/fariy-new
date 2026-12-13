const {test} = require('node:test');
const assert = require('node:assert/strict');

class Element extends EventTarget {
    constructor(value) { super(); this.label = value; this.value = ''; this.children = []; }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    setAttribute() {}
    get content() { return [this.label, ...this.children.map(x => x.content)].join(' '); }
}

async function panel(tools = ['learn', 'search', 'import']) {
    const {studyPanel} = await import('../apps/web/home_study.js');
    const controls = {}, calls = [], area = new Element();
    const input = (parent, label) => {
        const box = controls[label] = new Element(label);
        parent.append(box);
        return box;
    };
    const bar = (...items) => { const row = new Element(); row.append(...items); return row; };
    const ui = {
        el: (_, value) => new Element(value), validateFields: value => !!value.value.trim(),
        button: (label, onclick) => controls[label] = Object.assign(new Element(label), {onclick}),
        confirmButton: (label, title, message, callback) => ui.button(label, callback),
        api: async (path, method, data) => {
            calls.push({path, method, data});
            if (!method || method === 'GET') return {
                plan: {topic: '候鸟', revision: 3, enabled: true, collect: false}, ready: true,
                progress: {total: 2, due: 1, attempts: 1, correct: 0}, reviewed: [],
                question: {id: 'one', revision: 4, prompt: '迁徙时间是____。'},
            };
            return {correct: false, expected: '秋季', relation: '条件不同', next_due: new Date().toISOString(),
                evidence: [{title: '年鉴', version: 3, quote: '<b>秋季</b>', location: '第 2 页'}]};
        },
    };
    await studyPanel({ui, state: {tools}, space: 'research', section: () => area, bar, note: v => new Element(v),
        input, select: input, update: (...args) => ui.api(...args)});
    return {area, controls, calls};
}

test('recall uses scoped versioned requests, live citations and plain text', async () => {
    const {area, controls, calls} = await panel();
    assert.match(area.content, /迁徙时间/);
    assert.doesNotMatch(area.content, /秋季/);
    controls['回忆答案'].value = '春季';
    await controls['核对答案'].onclick();
    assert.deepEqual(calls.at(-1), {path: 'home/study/research/answer', method: 'POST',
        data: {id: 'one', revision: 4, answer: '春季'}});
    assert.match(area.content, /<b>秋季<\/b>/);
    assert.match(area.content, /第 2 页/);
    assert.equal(controls['回忆答案'].value, '');
    await controls['暂停研读'].onclick();
    assert.equal(calls.at(-1).path, 'study/research/pause');
});

test('tool revocation keeps stop available and suppresses questions', async () => {
    const {controls, area} = await panel(['learn']);
    assert.ok(controls['暂停研读']);
    assert.equal(controls['核对答案'], undefined);
    assert.doesNotMatch(area.content, /迁徙时间/);
});
