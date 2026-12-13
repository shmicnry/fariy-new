const {test} = require('node:test');
const assert = require('node:assert/strict');

async function render(data, tools = ['learn', 'search']) {
    const {gapPanel} = await import('../apps/web/home_gaps.js');
    const calls = [], controls = {}, labels = [];
    const element = (tag, text) => ({append() {}, tag, text});
    const ui = {
        api: async path => {
            assert.equal(path, 'home/gaps/work');
            return data;
        },
        el: (...args) => { labels.push(args[1]); return element(...args); },
        button: (label, click) => { controls[label] = click; return element(); },
        confirmButton: (label, title, message, click) => ui.button(label, click)
    };
    await gapPanel({
        ui, space: 'work', state: {tools}, section: element, bar: element,
        note: text => ui.el('p', text), update: (...args) => calls.push(args)
    });
    assert.deepEqual(calls, []);
    return {calls, labels: labels.join(' '), controls};
}

test('enabling automatic study is explicit and scoped to the selected space', async () => {
    const {controls, calls} = await render({enabled: false, revision: 0, items: []});
    await controls['开启缺口研读']();
    assert.deepEqual(calls, [['gaps/work', 'PUT', {enabled: true, revision: 0}]]);
});

test('the existing plan can pause and an ignored direction uses only its reference', async () => {
    const item = {id: 'a', revision: 2, topic: '<b>方向</b>', status: 'studying', cause: 'second',
        plan_revision: 4, review: '答错后 10 分钟重试'};
    const {controls, calls, labels} = await render({enabled: true, revision: 1, items: [item]});
    assert.match(labels, /<b>方向<\/b>/);
    assert.match(labels, /10 分钟/);
    assert.match(labels, /独立/);
    await controls['暂停研读']();
    await controls['忽略此方向']();
    assert.deepEqual(calls, [['study/work/pause', 'POST', {revision: 4}],
        ['gaps/work/a/ignore', 'POST', {revision: 2}]]);
});

test('tool withdrawal keeps the off switch and suppresses previous details', async () => {
    const {controls, calls, labels} = await render({enabled: true, revision: 4, items: [{topic: '旧方向'}]}, []);
    assert.doesNotMatch(labels, /旧方向/);
    await controls['关闭缺口研读']();
    assert.deepEqual(calls, [['gaps/work', 'PUT', {enabled: false, revision: 4}]]);
});
