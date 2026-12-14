const {test} = require('node:test');
const assert = require('node:assert/strict');

const now = Date.parse('2026-12-14T06:30:00+08:00');
const due = '2026-12-14T07:00:00+08:00';
const task = {
    id:'one', revision:1, status:'active', title:'整理资料', text:'整理资料',
    created_at:'2026-12-14T06:00:00+08:00', remind_at:due,
};

class Node extends EventTarget {
    attrs = {};
    children = [];
    dataset = {};
    value = '';
    classList = {add: name => { this.className += ' ' + name; }};
    constructor(tag, text='', cls='') {
        super();
        this.tag = tag;
        this.textContent = text;
        this.className = cls;
        this.ownerDocument = doc;
    }
    get all() { return [this, ...this.children.flatMap(node => node.all)]; }
    get words() { return this.all.map(node => node.textContent).join(' '); }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; }
    setAttribute(key, value) { this.attrs[key] = String(value); }
}
const doc = {createElementNS: (_, tag) => new Node(tag)};
const ui = {
    el:(tag, text, cls) => new Node(tag, text, cls),
    button:(name, click, variant) => Object.assign(new Node('button', name, variant), {click}),
};

test('all five live graphics use local SVG paths and never put owner input into markup', async () => {
    const {cardGraphic} = await import('../apps/web/card-art.js');
    const shapes = new Set();
    for (const subtype of ['note', 'todo', 'reminder', 'anniversary', 'approval']) {
        const art = cardGraphic(doc, {...task, title:'<image href="private">', subtype}, 'scheduled', now);
        assert.equal(art.tag, 'svg');
        assert.equal(art.attrs['aria-hidden'], 'true');
        assert.ok(art.all.length >= 4);
        assert.ok(art.all.every(n => ['svg','g','path','rect','circle','text','line'].includes(n.tag)));
        const paths = art.all.map(n => n.attrs.d).filter(Boolean);
        assert.ok(paths.length);
        shapes.add(paths.join('|'));
        assert.doesNotMatch(JSON.stringify(art.all.map(n => n.attrs)) + art.words, /private|NaN|Infinity|href|整理资料/);
    }
    assert.equal(shapes.size, 5);
});

test('card art responds to content, time and the confirmed state', async () => {
    const {cardGraphic} = await import('../apps/web/card-art.js');
    const draw = (subtype, edits = {}, state = 'scheduled', time = now) =>
        cardGraphic(doc, {...task, subtype, ...edits}, state, time).all.map(node => [node.attrs, node.textContent]);
    assert.notDeepEqual(draw('note'), draw('note', {text:'另一段含有更多文字的内容'}));
    assert.notDeepEqual(draw('todo'), draw('todo', {}, 'completed'));
    assert.notDeepEqual(draw('reminder'), draw('reminder', {remind_at:'2026-12-14T07:45:00+08:00'}));
    assert.notDeepEqual(draw('reminder'), draw('reminder', {}, 'scheduled', now + 600000));
    assert.notDeepEqual(draw('anniversary'), draw('anniversary', {remind_at:'2026-12-16T07:00:00+08:00'}));
    assert.notDeepEqual(draw('approval', {}, 'pending'), draw('approval', {}, 'rejected'));
});

test('template previews render each motif and display chat text only once', async () => {
    const {renderCardPreview, cardTypes} = await import('../apps/web/cards.js');
    const surface = new Node('article');
    for (const subtype of Object.keys(cardTypes)) {
        renderCardPreview(ui, {subtype, title:'例子', field_labels:['正文','详情']}, surface, '<b>一行内容</b>');
        assert.equal(surface.all.filter(n => n.tag === 'svg').length, 1);
        assert.equal(surface.words.split('<b>一行内容</b>').length, 2);
        assert.ok(!surface.all.some(n => n.tag === 'button'));
    }
});

test('drawing and text use the card’s calendar day and wall clock across time zones', async () => {
    const {cardGraphic} = await import('../apps/web/card-art.js');
    const draw = (subtype, timezone) => cardGraphic(doc, {...task, subtype, timezone}, 'scheduled', now).all;
    assert.equal(draw('anniversary','Asia/Shanghai').find(node => node.tag === 'text').textContent, '14');
    assert.equal(draw('anniversary','UTC').find(node => node.tag === 'text').textContent, '13');
    assert.equal(draw('reminder','Asia/Shanghai').find(node => node.tag === 'line').attrs.transform, 'rotate(210 36 30)');
    assert.doesNotThrow(() => draw('anniversary','Invalid/Zone'));
});

test('only the nearest pending approval sets a timeout, with no polling after expiration', async t => {
    const {scheduleApprovalExpiry} = await import('../apps/web/cards.js');
    const delays = [];
    t.mock.method(Date, 'now', () => now);
    t.mock.method(globalThis, 'setTimeout', (_, delay) => delays.push(delay));
    const proposal = {...task, subtype:'approval', expires_at:due};
    const old = [{...proposal, decision:'reject'}, {...proposal, expires_at:task.created_at}];
    scheduleApprovalExpiry([...old, proposal, {...proposal, expires_at:new Date(now + 20_000).toISOString()}], () => {});
    scheduleApprovalExpiry(old, () => {});
    assert.deepEqual(delays,[20_000]);
});

test('a spoken response refreshes the source without duplicating it on the reply', async () => {
    const {readChatCards, conversationCards} = await import('../apps/web/cards.js');
    const card = {...task, subtype:'todo', revision:4, chat_revision:1, snoozed_turn_id:'alarm', todo_reminder:true};
    const response = {id:'answer', card_response:{card_id:card.id, card_revision:card.revision, subtype:'todo',
        due_turn_id:'alarm', action:'snooze', execution:'todo_rescheduled'}};
    const fetched = await readChatCards({api:async path => path === 'cards' ? [card] : []}, [response]);
    assert.deepEqual(fetched, [card]);
    const source = {id:'alarm', reminder:{state:'due', card_id:card.id, card_revision:1}};
    const original = {id:'created', reminder:{state:'created', card_id:card.id, card_revision:1, subtype:'todo'}};
    const stale = {id:'previous', reminder:{...source.reminder, card_revision:3}};
    assert.deepEqual([...conversationCards([original, source, stale, response], fetched).keys()], ['alarm']);
    assert.equal(conversationCards([original, stale, response], fetched).size, 0);
    assert.equal(conversationCards([response], fetched).size, 0);
});

test('approval cards open the exact request in the correct tab without deciding anything', async () => {
    const {renderTaskCard} = await import('../apps/web/cards.js');
    const {takeMindDestination} = await import('../apps/web/workspace.js');
    for (const [decision, expiry, label, section] of [
        [null, '2099-01-01T00:00:00Z', '待确认', 0], [null, '2020-01-01T00:00:00Z', '已过期', 1],
        ['allow_once', due, '已批准', 1], ['reject', due, '已拒绝', 1],
    ]) {
        const surface = new Node('article');
        renderTaskCard(ui, {...task, subtype:'approval', expires_at:expiry, decision}, surface, () => assert.fail());
        assert.ok(surface.words.includes(label));
        assert.ok(!surface.all.some(n => n.tag === 'button'));
        const link = surface.all.find(n => n.tag === 'a');
        assert.equal(link.href, '#approvals');
        link.dispatchEvent(new Event('click'));
        assert.equal(takeMindDestination('approvals'), task.id);
        assert.equal(link.textContent, section === 0 ? '查看请求' : '查看记录');
    }
});

test('notes archive and due anniversaries acknowledge, never complete or snooze', async () => {
    const {renderCardActions, renderTaskCard} = await import('../apps/web/cards.js');
    const calls = [];
    const client = {...ui, api: async (path, method, body) => {
        calls.push({path, method, body});
        return {...task, status:'completed', revision:2};
    }};
    for (const [subtype, action, receipt] of [['note', '归档', '已归档'], ['anniversary', '知道了', '已知晓']]) {
        const target = new Node('section');
        const card = {...task, subtype, reminded_at:subtype === 'note' ? null : due};
        renderCardActions(client, card, target, () => {}, now);
        const buttons = target.all.filter(node => node.tag === 'button');
        assert.deepEqual(buttons.map(button => button.textContent), [action]);
        await buttons[0].click();
        renderTaskCard(ui, {...card, status:'completed', remind_at:null}, target, () => {});
        assert.ok(target.words.includes(receipt));
        assert.ok(!target.all.some(node => node.tag === 'button'));
    }
    assert.deepEqual(calls, Array(2).fill({path:'cards/one/respond', method:'POST', body:{revision:1, action:'acknowledge'}}));
});

test('a yearly anniversary keeps its next timer while unconfirmed and after acknowledgment', async () => {
    const {scheduledAt, conversationCards, renderTaskCard} = await import('../apps/web/cards.js');
    const next = '2099-12-14T07:00:00+08:00';
    const ann = {...task, subtype:'anniversary', repeat_yearly:true, timezone:'Asia/Shanghai',
        reminded_at:due, next_remind_at:next, due_turn_id:'delivery'};
    const delivered = {id:'delivery', reminder:{state:'due', card_id:task.id, card_revision:1}};
    const done = {...ann, revision:2, due_turn_id:null, acknowledged_turn_id:'delivery', acknowledged_at:due,
        remind_at:next, reminded_at:null, next_remind_at:null};
    assert.equal(scheduledAt(ann), next);
    assert.equal(scheduledAt(done), next);
    assert.equal(scheduledAt({...ann, status:'cancelled'}), null);
    assert.equal(scheduledAt({...ann, repeat_yearly:false}), null);
    assert.equal(scheduledAt({...ann, next_remind_at:due}), null);
    assert.equal(conversationCards([delivered], [ann]).get(delivered.id), ann);
    assert.equal(conversationCards([delivered], [done]).get(delivered.id), done);
    assert.equal(conversationCards([delivered], [{...done, acknowledged_turn_id:'another'}]).size, 0);
    const surface = new Node('article');
    renderTaskCard(ui, done, surface, () => {}, {inChat:true});
    assert.match(surface.words, /已知晓.*下次.*12月14日/);
    assert.ok(!surface.all.some(node => node.tag === 'button'));
});

test('chat links an immediate note, undated task or approval only to its own live source', async () => {
    const {conversationCards, readChatCards} = await import('../apps/web/cards.js');
    const turns = [
        {id:'note', reminder:{state:'created', subtype:'note', card_id:'n', card_revision:1}},
        {id:'todo', reminder:{state:'created', subtype:'todo', card_id:'t', card_revision:1, remind_at:null}},
        {id:'approval', reminder:{state:'proposed', subtype:'approval', approval_id:'p'}},
        {id:'timed', reminder:{state:'created', subtype:'reminder', card_id:'r', remind_at:due}},
    ];
    const cards = [
        {...task, id:'n', subtype:'note', remind_at:null}, {...task, id:'t', subtype:'todo', remind_at:null},
        {...task, id:'r', subtype:'reminder'},
    ];
    const approval = {...task, id:'p', action:'save_note', expires_at:due, digest:'only-for-review'};
    const reads = [];
    const data = await readChatCards({api: async path => {
        reads.push(path);
        return path === 'approvals' ? [approval] : cards;
    }}, turns);
    const current = conversationCards(turns, data);
    assert.deepEqual(reads.sort(), ['approvals','cards']);
    assert.deepEqual([...current.keys()], ['note','todo','approval']);
    assert.equal(current.get('approval').subtype, 'approval');
    assert.equal(current.get('approval').digest, undefined);
    assert.equal(conversationCards(turns, [{...cards[1], revision:2, remind_at:due}]).size, 0);
    assert.equal(conversationCards(turns, [{...cards[1], due_turn_id:'other'}]).size, 0);
    assert.equal(conversationCards(turns, [{...approval, subtype:'approval', id:'other'}]).size, 0);
    const hidden = turns.map(turn => ({...turn, hidden_roles:['assistant']}));
    assert.equal(conversationCards(hidden, data).size, 0);
});

test('manual and template creation use the appropriate endpoint and isolate stale scheduling controls', async () => {
    const {createCard} = await import('../apps/web/cards.js');
    const writes = [];
    const client = {api:async (path, method, body) => { writes.push({path, method, body}); return task; }};
    const content = {title:'资料', text:'整理资料'};
    const schedule = {remind_at:'2099-03-01T07:00:00.000Z', repeat_yearly:true, timezone:'Asia/Shanghai'};
    const template = {id:'approval-card', revision:3};
    await createCard(client, {...content, subtype:'note', ...schedule});
    await createCard(client, {...content, subtype:'approval', ...schedule}, template);
    await createCard(client, {...content, subtype:'anniversary', ...schedule});
    await createCard(client, {...content, subtype:'todo', ...schedule});
    await createCard(client, {...content, subtype:'reminder', ...schedule});
    assert.deepEqual(writes[0].body, {...content, subtype:'note'});
    assert.deepEqual(writes[1], {path:'approvals', method:'POST', body:{...content,template_id:template.id,template_revision:3}});
    assert.deepEqual(writes[2].body, {...content, subtype:'anniversary', ...schedule});
    assert.ok(writes.slice(2).every(w => w.path === 'cards' && w.method === 'POST' && w.body.remind_at === schedule.remind_at));
    assert.ok(writes.slice(3).every(w => !w.body.repeat_yearly));
    for (const subtype of ['reminder','anniversary']) {
        await assert.rejects(createCard(client, {...content, subtype}), /时间/);
        await assert.rejects(createCard(client, {...content, subtype, remind_at:'2020-01-01T00:00Z'}), /时间/);
    }
    assert.equal(writes.length, 5);
});
