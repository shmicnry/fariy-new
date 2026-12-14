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

test('Web completion and snooze responses use the current revision, never retired cards', async () => {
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
    for (const changes of [{subtype:'approval'}, {subtype:'anniversary'}, {status:'completed'}, {status:'cancelled'}]) {
        assert.deepEqual(actions({...todo, ...changes}), []);
    }
    await actions({...todo, remind_at: null}).find(b => b.name.includes('10')).click();
    await actions({...todo, subtype:'reminder', reminded_at: todo.remind_at}).find(b => b.name.includes('完成')).click();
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
    renderCardActions(ui, {...todo, reminded_at:todo.remind_at}, preview, updated => updates.push(updated));
    await assert.rejects(preview.children[0].children[0].click(), /revision_conflict/);
    assert.deepEqual(updates, [latest]);
    assert.deepEqual(calls, ['cards/todo-1/respond', 'cards']);
});

function cardUI() {
    const el = (tag, text, cls) => ({
        tag, text, cls, children: [], append(...items) { this.children.push(...items); },
        replaceChildren(...items) { this.children = items; }, setAttribute() {},
    });
    return {
        el, button: (name, click, variant) => Object.assign(el('button'),{name, click, variant}),
        confirmButton: (name, title, description, click, variant) => ({name, click, variant, confirm: true}),
    };
}

test('a scheduled alarm has only management until its deadline, then two focused actions', async () => {
    const {renderCardActions} = await import('../apps/web/cards.js');
    const ui = cardUI(), wake = {...todo, subtype: 'reminder', wake_up:true};
    const now = Date.parse(wake.remind_at);
    const actions = (card, time) => {
        const preview = ui.el('article');
        renderCardActions(ui, card, preview, () => {}, time);
        return preview.children[0]?.children ?? [];
    };
    for (const card of [wake, todo]) {
        const early = actions(card, now - 1);
        assert.ok(early.length && early.every(b => b.confirm && b.name.startsWith('取消')));
        assert.deepEqual(actions(card, now).map(b => [b.name, b.variant]),
            [[card.wake_up ? '我起了' : '完成', 'primary'], ['10 分钟后', 'secondary']]);
        assert.equal(actions({...card, reminded_at: card.remind_at}, now - 1)[0].variant, 'primary');
        assert.deepEqual(actions({...card, status:'completed'}, now), []);
    }
    assert.equal(actions({...wake, remind_at:null}, now).some(b => b.name === '我起了'), false);
});

test('snooze and cancellation replace the card in place without issuing another notification', async () => {
    const {renderTaskCard} = await import('../apps/web/cards.js');
    const ui = cardUI(), calls = [], target = ui.el('article');
    const due = {...todo, text:todo.title, reminded_at:todo.remind_at};
    const later = {...todo, revision:5, chat_revision:4, remind_at:'2099-12-14T07:10:00+08:00'};
    ui.api = async (path, method, body) => {
        calls.push(body);
        return body.action === 'snooze' ? later : {...later, status:'cancelled', revision:6, remind_at:null};
    };
    ui.showToast = () => assert.fail('the action result belongs in the card');
    const draw = card => renderTaskCard(ui, card, target, draw);
    draw(due);
    assert.equal(target.children.filter(node => node.text === todo.title).length, 1);
    const snooze = target.children.at(-1).children[1];
    await Promise.all([snooze.click(), snooze.click()]);
    assert.equal(calls.length, 1);
    assert.ok(target.children.some(node => node.text?.includes('改至')));
    const cancel = target.children.at(-1).children[0];
    assert.ok(cancel.confirm);
    await cancel.click();
    assert.ok(target.children.some(node => node.text?.includes('已取消')));
    assert.deepEqual(calls, [{revision:4, action:'snooze', minutes:10}, {revision:5, action:'cancel'}]);
});

test('only the latest assistant delivery owns the live chat card after a move or snooze', async () => {
    const {conversationCards} = await import('../apps/web/cards.js');
    const original = {id:'first', reminder:{card_id:todo.id, card_revision:3, state:'created'}};
    const moved = {id:'moved', reminder:{card_id:todo.id, card_revision:4, state:'rescheduled'}};
    const due = {id:'due', text:'', model_route:{provider:'reminder_due'},
        reminder:{card_id:todo.id, card_revision:4, state:'due'}};
    const turns = [original, moved, due];
    const card = {...todo, due_turn_id:'due', reminded_at:todo.remind_at};
    const keys = (rows, current) => [...conversationCards(rows, [current]).keys()];
    assert.deepEqual(keys([original, moved], todo), []);
    assert.deepEqual(keys(turns, card), ['due']);
    assert.deepEqual(keys(turns, {...card, status:'completed', revision:5}), ['due']);
    const later = {...todo, chat_revision:4, revision:5, remind_at:'2099-12-14T07:10:00+08:00'};
    assert.deepEqual(keys(turns, later), ['due']);
    assert.deepEqual(keys(turns, {...later, due_turn_id:'next'}), []);
    const next = {id:'next', reminder_state:'due', card_reminder:{card_id:todo.id, card_revision:5}};
    assert.deepEqual(keys([...turns, next], {...later, due_turn_id:'next'}), ['next']);
    assert.deepEqual(keys(turns, {...card, id:'other'}), []);
});

function conversationMock(t) {
    for (const [key, value] of Object.entries({location:{protocol:'file:'}, document:{body:{}}, requestAnimationFrame: fn => fn()})) {
        const original = globalThis[key];
        globalThis[key] = value;
        t.after(() => { if (original === undefined) delete globalThis[key]; else globalThis[key] = original; });
    }
    const ui = cardUI(), make = ui.el;
    let scroll;
    ui.el = (tag, text, cls) => {
        const node = Object.assign(make(tag, text, cls), {
            isConnected:true, classList:{add() {}}, dataset:{}, addEventListener() {},
            before() {}, prepend() {}, querySelector() { return this; }, contains() { return false; },
        });
        if (cls === 'conversation-scroll') scroll = node;
        return node;
    };
    ui.panel = title => ui.el('section', title);
    ui.controlLabel = (_, field) => field;
    return {ui, timeline:() => scroll};
}

test('chat shows a single assistant-only alarm and completes it without replacing the timeline', async t => {
    const {renderConversation} = await import('../apps/web/p1.js');
    const {ui, timeline} = conversationMock(t);
    const alarm = {...todo, title:'起床', subtype:'reminder', wake_up:true, reminded_at:todo.remind_at, due_turn_id:'arrival'};
    const origin = {id:'original', text:'明早七点叫我起床', reply:'好，已设好。', reminder:{card_id:todo.id, card_revision:4, state:'created'}};
    const arrival = {id:'arrival', text:'', reply:'到点啦，该起床了。', hidden_roles:['user'],
        model_route:{provider:'reminder_due'}, reminder:{state:'due', card_id:todo.id, card_revision:4}};
    const turns = [origin, {...arrival, id:'hidden', reminder:null, reply:null, hidden_roles:['user','assistant']}];
    ui.api = async path => {
        if (path === 'turns') return turns;
        if (path === 'cards') return [alarm];
        if (path === 'cards/todo-1/respond') return {...alarm, status:'completed', revision:5};
        return [];
    };
    const chat = await renderConversation(ui);
    t.after(chat.dispose);
    const scroll = timeline();
    assert.equal(scroll.children.length, 1);
    assert.deepEqual(scroll.children[0].children.map(child => child.text), [origin.text, origin.reply]);
    turns.push(arrival);
    assert.equal(chat.onEvent({type:'card.reminder_due'}), true);
    await chat.refresh();
    assert.equal(scroll.children.length, 2);
    assert.equal(scroll.children[1].children.length, 1);
    const task = scroll.children[1].children[0];
    const primary = task.children.at(-1).children[0];
    assert.equal(primary.name, '我起了');
    await primary.click();
    assert.equal(scroll.children[1].children[0], task);
    assert.ok(task.children[0].text.includes('已完成'));
    // A slower turns refresh can still return the pre-action card.
    await chat.refresh();
    assert.ok(scroll.children[1].children[0].children[0].text.includes('已完成'));

    // Text responses own an audit receipt only. The live card stays with the original delivery.
    const feedback = {id:'feedback', text:'我起床了', reply:'好，记下了。', model_route:{provider:'card_response'},
        card_response:{card_id:alarm.id, due_turn_id:arrival.id, action:'complete', execution:'reminder_completed'}};
    turns.push(feedback);
    await chat.refresh();
    const reply = scroll.children[2];
    assert.deepEqual(reply.children.map(child => child.text || child.name), [feedback.text, feedback.reply, '查看本轮回执']);
    let drawer;
    ui.openDialog = (_, body) => { drawer = body; body.closest = () => ({open:true}); };
    for (const [status, label] of Object.entries({
        todo_completed:'待办已完成', todo_updated:'待办已更新', reminder_completed:'提醒已完成', anniversary_acknowledged:'纪念日已知晓',
        todo_rescheduled:'待办时间已修改', reminder_rescheduled:'提醒时间已修改',
    })) {
        ui.api = async path => {
            assert.equal(path, 'turns/feedback/receipt');
            return {input:{}, processing:{}, memory:{counts:{}}, execution:{status}};
        };
        await reply.children.at(-1).click();
        assert.equal(drawer.children[0].children.at(-1).text, label);
    }
});

test('checklist refreshes all visible instances in place on cross-device and grouped updates', async t => {
    const {renderConversation} = await import('../apps/web/p1.js');
    const {ui, timeline} = conversationMock(t);
    const cards = ['取快递','交报告','开会'].map((title, i) =>
        ({...todo,id:'item'+i,title,reminded_at:todo.remind_at,due_turn_id:'due'}));
    const reminder = state => ({state,subtype:'todo', items:cards.map(c => ({
        card_id:c.id,card_revision:c.revision,subtype:'todo',state,title:c.title,remind_at:c.remind_at,
    }))});
    const turns = [
        {id:'created',reply:'三件已记好。',reminder:reminder('created'),model_route:{provider:'reminders'}},
        {id:'due',reply:'三件待办到了。',reminder:reminder('due'),hidden_roles:['user']},
        {id:'summary',hidden_roles:['user'],reply:'要一起看看余下的安排吗？',reminder:{...reminder('list'),text:'要一起看看余下的安排吗？'},model_route:{provider:'initiative'}},
        {id:'feedback',text:'做完了',reply:'请点卡片。',reminder:reminder('updated'),model_route:{provider:'reminders'}},
    ];
    ui.api = async path => path === 'turns' ? turns : path === 'cards' ? cards : [];
    const chat = await renderConversation(ui);
    t.after(chat.dispose);
    const scroll = timeline(), articles = scroll.children;
    assert.deepEqual(articles[0].children.map(n => n.text), [turns[0].reply]);
    assert.equal(articles[2].children[0].text,turns[2].reply);
    const mentions = node => Number(node.text === turns[2].reply) + (node.children ?? []).reduce((n,c) => n + mentions(c),0);
    assert.equal(mentions(articles[2]), 1);
    assert.deepEqual(articles[3].children.map(n => n.text), [turns[3].text,turns[3].reply]);
    const progress = node => node.tag === 'progress' ? node.value : node.children?.map(progress).find(v => v != null);
    const counters = () => articles.slice(1,3).map(progress);
    assert.deepEqual(counters(), [0,0]);
    chat.updateCard({...cards[1],status:'completed',revision:5});
    assert.equal(scroll.children, articles);
    assert.deepEqual(counters(), [1,1]);
    chat.updateCard(cards[1]);
    assert.deepEqual(counters(), [1,1]);
    await chat.refresh();
    assert.deepEqual(scroll.children.slice(1,3).map(progress), [1,1]);
});
