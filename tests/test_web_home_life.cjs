const {test} = require('node:test');
const assert = require('node:assert/strict');

class Element {
    constructor(text) { this.text = text; this.children = []; }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    content() { return [this.text, ...this.children.map(c => c.content())].join(' '); }
}

async function render(enabled = true) {
    const {lifePanel} = await import('../apps/web/home_life.js');
    const root = new Element(), fields = {}, posts = [], controls = {}, alerts = [];
    const goals = [];
    const input = (group, label) => {
        const field = fields[label] = new Element(label);
        group.append(field);
        return field;
    };
    const button = (label, fn) => {
        controls[label] = fn;
        return new Element(label);
    };
    const ui = {
        el: (_, text) => new Element(text), button,
        confirmButton: (label, title, note, fn) => button(label, fn),
        showToast: text => alerts.push(text),
        async api(path, method = 'GET', data) {
            if (method === 'POST') {
                posts.push({path, data});
                if (path === 'home/life/goals') {
                    goals.push({...data, id: 'id', revision: 1, status: 'active', progress_days: 0, days: []});
                } else if (path.endsWith('/cancel')) goals.pop();
                else {
                    goals[0].status = path.endsWith('/pause') ? 'paused' : 'active';
                    goals[0].revision++;
                }
                return goals[0];
            }
            const day = path.split('day=')[1] || '2026-12-13';
            return {
                today: '2026-12-13', goals, review: {day, items: [{activity: 'game', verified: 1, blocked: 0}]},
                mood: {label: '平和', score: 6, positive: 6, setbacks: 0, evidence: []},
                personality: {persistence: {days: 2, score: 13}, variety: {days: 0, score: 0}},
                traits: {game: {days: 1, score: 2, feedback: 0}},
                plan: {items: [{activity: 'game', reason: '生活目标 +2'}], day: '2026-12-14', automatic: false}
            };
        }
    };
    await lifePanel({
        ui, state: {same_machine: true, preferences: {enabled, activities: ['game']}},
        section: label => { root.append(new Element(label)); return root; },
        note: text => new Element(text), bar: (...items) => {
            const row = new Element();
            row.append(...items);
            return row;
        }, input, select: (group, label, choices) =>
            Object.assign(input(group, label), {value: Object.keys(choices)[0]})
    });
    return {root, controls, fields, posts, alerts};
}

test('life projection, local review date, revision-checked goal transitions', async () => {
    const {root, controls, fields, posts, alerts} = await render();
    assert.match(root.content(), /心情与生活目标.*平和.*生活目标 \+2/);
    assert.match(root.content(), /不代表认可/);
    assert.match(root.content(), /跨天坚持.*13/);
    fields['复盘日期'].value = '2026-12-12';
    await controls['查看复盘']();
    assert.match(root.content(), /2026-12-12/);
    fields['目标名称（可选）'].value = '<b>自拟目标</b>';
    fields['累计天数'].value = '1';
    await controls['创建生活目标']();
    assert.equal(posts.length, 0);
    assert.ok(alerts.length);
    fields['累计天数'].value = '5';
    await controls['创建生活目标']();
    assert.match(root.content(), /<b>自拟目标<\/b>/);
    await controls['暂停目标']();
    await controls['继续目标']();
    await controls['取消目标']();
    assert.doesNotMatch(root.content(), /自拟目标/);
    assert.deepEqual(posts, [
        {path: 'home/life/goals', data: {activity: 'game', title: '<b>自拟目标</b>', target_days: 5}},
        ...['pause', 'resume', 'cancel'].map((op, i) => ({
            path: 'home/life/goals/id/' + op, data: {revision: i + 1}
        }))
    ]);
});

test('a disabled host cannot start a new goal', async () => {
    const {root, controls, posts} = await render(false);
    assert.match(root.content(), /心情与生活目标/);
    assert.equal(controls['创建生活目标'], undefined);
    assert.deepEqual(posts, []);
});
