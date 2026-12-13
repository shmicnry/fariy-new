const {test} = require('node:test');
const assert = require('node:assert/strict');

class Element extends EventTarget {
    constructor(label = '') { super(); this.label = label; this.value = ''; this.children = []; this.open = true; }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    setAttribute() {}
    get content() { return [this.label, ...this.children.map(x => x.content)].join(' '); }
}

const sample = {category: '计划', text: '我计划研读<b>散文</b>。', title: '散文计划', turn_id: 'one',
    review: 'digest', space: 'work', created_at: '2026-12-13T01:14:00+00:00'};
async function panel({tools = ['import'], get = async () => ({items: [sample]})} = {}) {
    const {clipPanel} = await import('../apps/web/home_clips.js');
    const calls = [], controls = {}, area = new Element();
    const field = (parent, label) => {
        const input = controls[label] = new Element(label);
        parent.append(input);
        return input;
    };
    const ui = {
        el: (_, label) => new Element(label), validateFields: input => !!input.value.trim(),
        button: (label, onclick) => controls[label] = Object.assign(new Element(label), {onclick}),
        confirmButton: (label, title, text, fn) => ui.button(label, () => { controls.confirm = {title, text, fn}; }),
        api: async (path, method, data) => {
            calls.push({path, method, data});
            if (!method || method === 'GET') return get();
            return {ignored: path.endsWith('/ignore')};
        },
        refresh: async () => {},
    };
    const bar = (...items) => { const row = new Element(); row.append(...items); return row; };
    await clipPanel({ui, state: {tools}, space: 'work', section: () => area, note: v => new Element(v),
        bar, input: field, select: field});
    return {controls, area, calls};
}

test('only on-demand previews, original as plain text, explicit confirmation without reposting content', async () => {
    const {controls, area, calls} = await panel();
    assert.equal(calls.length, 0);
    await controls['查看候选'].onclick();
    assert.equal(calls[0].path, 'home/clips?space=work');
    assert.match(area.content, /我计划研读<b>散文<\/b>。/);
    assert.match(area.content, /2026/);
    assert.equal(controls['知识标题'].value, '散文计划');
    controls['知识标题'].value = '新标题';
    await controls['确认收录'].onclick();
    assert.equal(calls.length, 1);
    assert.match(controls.confirm.title + controls.confirm.text, /工作空间/);
    await controls.confirm.fn();
    assert.deepEqual(calls[1], {path: 'home/clips/one/save', method: 'POST',
        data: {review: 'digest', space: 'work', confirmed: true, title: '新标题'}});
    assert.doesNotMatch(area.content, /散文/);
});

test('ignore persists only a decision after confirmation', async () => {
    const {controls, area, calls} = await panel();
    await controls['查看候选'].onclick();
    controls['忽略'].onclick();
    assert.equal(calls.length, 1);
    await controls.confirm.fn();
    assert.deepEqual(calls[1], {path: 'home/clips/one/ignore', method: 'POST',
        data: {review: 'digest', space: 'work', confirmed: true}});
    assert.doesNotMatch(area.content, /散文/);
});

test('a closed panel discards late responses, denied import never queries chats', async () => {
    const blocked = await panel({tools: ['search']});
    assert.equal(blocked.controls['查看候选'], undefined);
    let resolve;
    const {area, controls} = await panel({get: () => new Promise(fn => { resolve = fn; })});
    const run = controls['查看候选'].onclick();
    area.open = false;
    area.dispatchEvent(new Event('toggle'));
    resolve({items: [sample]});
    await run;
    assert.doesNotMatch(area.content, /散文/);
});

test('changing the target clears the source and invalidates pending confirmation', async () => {
    const {area, controls, calls} = await panel();
    await controls['查看候选'].onclick();
    controls['确认收录'].onclick();
    controls['收录空间'].value = 'research';
    controls['收录空间'].dispatchEvent(new Event('change'));
    assert.equal(await controls.confirm.fn(), false);
    assert.equal(calls.length, 1);
    assert.doesNotMatch(area.content, /散文/);
});

test('invalid titles and stale previews never report a successful confirmation', async () => {
    const {area, controls, calls} = await panel();
    await controls['查看候选'].onclick();
    controls['知识标题'].value = '  ';
    controls['知识标题'].dispatchEvent(new Event('input'));
    assert.equal(controls['确认收录'].disabled, true);
    controls['确认收录'].onclick();
    assert.equal(await controls.confirm.fn(), false);
    assert.equal(calls.length, 1);
    controls['清空预览'].onclick();
    assert.doesNotMatch(area.content, /散文/);
});
