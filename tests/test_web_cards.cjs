const {test} = require('node:test');
const assert = require('node:assert/strict');

const todo = {
    id: 'todo-1', status: 'active', revision: 4, subtype: 'todo', title: '交材料',
    remind_at: '2026-12-14T07:00:00+08:00', todo_reminder: true,
};

test('Web timers follow server schedules and reject stale or already delivered reminders', async () => {
    const {isScheduledCard} = await import('../apps/web/cards.js');
    for (const subtype of ['todo', 'reminder', 'anniversary']) {
        assert.equal(isScheduledCard({...todo, subtype}), true);
    }
    for (const changes of [
        {status: 'completed'}, {status: 'cancelled'}, {reminded_at: todo.remind_at},
        {remind_at: null}, {todo_reminder: undefined}, {subtype: 'note'}, {remind_at: 'invalid'},
    ]) assert.equal(isScheduledCard({...todo, ...changes}), false);
});

test('only active reminders and todos accept Web responses with revision checks', async () => {
    const {renderCardActions} = await import('../apps/web/cards.js');
    const calls = [], updates = [];
    const ui = {
        button: (name, click) => ({name, click}),
        el: () => ({children: [], append(...items) { this.children.push(...items); }}),
        api: async (...args) => { calls.push(args); return {...todo, revision: 5}; },
    };
    const actions = card => {
        const preview = ui.el();
        renderCardActions(ui, card, preview, updated => updates.push(updated));
        return preview.children[0]?.children ?? [];
    };
    for (const changes of [{subtype:'note'}, {subtype:'anniversary'}, {status:'completed'}, {status:'cancelled'}]) {
        assert.deepEqual(actions({...todo, ...changes}), []);
    }
    await actions({...todo, remind_at: null}).find(b => b.name.includes('10')).click();
    await actions({...todo, subtype:'reminder'}).find(b => b.name.includes('完成')).click();
    assert.deepEqual(calls, [
        ['cards/todo-1/respond', 'POST', {revision: 4, action: 'snooze', minutes: 10}],
        ['cards/todo-1/respond', 'POST', {revision: 4, action: 'complete'}],
    ]);
    assert.deepEqual(updates.map(c => c.revision), [5,5]);
});

test('a stale button refreshes only its own card and never retries the decision', async () => {
    const {renderCardActions} = await import('../apps/web/cards.js');
    const calls = [], updates = [];
    const latest = {...todo, revision: 5, status: 'completed'};
    const ui = {
        button: (name, click) => ({name, click}),
        el: () => ({children: [], append(...items) { this.children.push(...items); }}),
        api: async (path, method) => {
            calls.push(path);
            if (method === 'POST') throw Error('409 "revision_conflict"');
            return [{...latest, id: 'other'}, latest];
        },
    };
    const preview = ui.el();
    renderCardActions(ui, todo, preview, updated => updates.push(updated));
    await assert.rejects(preview.children[0].children[0].click(), /revision_conflict/);
    assert.deepEqual(updates, [latest]);
    assert.deepEqual(calls, ['cards/todo-1/respond', 'cards']);
});
