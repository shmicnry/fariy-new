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
    assert.match(surface.words, /已知晓.*下次.*12\/14/);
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

const scheduledTodo = (id, title) => ({
    ...task, id, title, subtype:'todo', due_turn_id:'group', reminded_at:due, todo_reminder:true,
});
const pair = [scheduledTodo('A','交报告'), scheduledTodo('B','取快递')];
const receipt = (cards, state = 'due') => ({
    subtype:'todo', state,
    items: cards.map(c => ({
        subtype:'todo', state, card_id:c.id, card_revision:c.revision,
        status:c.status, title:c.title, remind_at:c.remind_at,
    })),
});
const group = {id:'group', hidden_roles:['user'], reminder:receipt(pair), reply:'两件待办到了。'};

async function drawChecklist(cards, state='due', original=cards) {
    const {conversationCards, renderTaskCard} = await import('../apps/web/cards.js');
    const view = conversationCards([{...group, reminder:receipt(original, state)}], cards).get('group');
    const target = new Node('article');
    renderTaskCard({...ui,confirmButton:name=>new Node('button',name)}, view, target, () => assert.fail(), {inChat:true});
    return {target, title:target.all.find(n => n.className === 'todo-heading').words,
        rows:target.all.filter(n => n.tag === 'li')};
}

test('Fairy explains a priority without reordering or interpreting task text as commands', async () => {
    const cards = [pair[0], scheduledTodo('B','【重要】交申请'), scheduledTodo('C','讨论重要性')];
    const {title, rows, target} = await drawChecklist(cards);
    assert.match(title, /先做第 2 件吧.*这件标了「重要」/);
    assert.ok(rows[1].className.includes('todo-focus'));
    assert.match(rows[0].words,/1\. 交报告/);
    assert.match(rows[1].words,/2\. 【重要】交申请/);
    assert.equal(rows.filter(row => row.className.includes('todo-focus')).length,1);
    assert.ok(target.all.some(node => node.className === 'todo-sky'));
    const delay = rows[1].all.find(n=>n.attrs['aria-label'] === '10 分钟后提醒第 2 项 【重要】交申请');
    assert.equal(delay.textContent,'');
    assert.ok(delay.all.some(n=>n.tag === 'svg'));
    const finished = {...cards[1], status:'completed', revision:2};
    const next = await drawChecklist([cards[0], finished, cards[2]], 'due', cards);
    assert.match(next.title, /先做第 1 件吧.*同时到点，按清单顺序来/);
    assert.match(next.target.words, /已完成 1\s*\/\s*3.*其余延后 10 分钟/);
    assert.match((await drawChecklist([cards[0], finished])).title,/只剩第 1 件了/);
    assert.match((await drawChecklist([cards[0]])).title,/这件办好了吗.*做完了就勾一下吧/);
});

test('only actionable rows count for advice and completed, rescheduled or cancelled groups stay distinct', async () => {
    const finished = pair.map(c=>({...c, revision:2, status:'completed'}));
    const moved = {...pair[0], revision:2, reminded_at:null, due_turn_id:null, remind_at:'2099-01-05T06:30Z'};
    const cancelled = {...pair[1],revision:2,status:'cancelled'};
    const another = scheduledTodo('C','买菜');
    const partial = await drawChecklist([...pair,{...another,revision:2,due_turn_id:null,reminded_at:null}], 'due', [...pair,another]);
    assert.match(partial.target.words,/2 项延后 10 分钟/);
    const done = await drawChecklist(finished, 'due', pair);
    assert.match(done.title,/都完成啦.*辛苦了，歇一会儿吧/);
    const closed = await drawChecklist([moved,cancelled], 'due', pair);
    assert.match(closed.title,/这组已处理.*1 件改期，1 件已取消/);
    for (const card of [done,closed]) {
        assert.equal(card.rows.some(row=>row.className.includes('todo-focus')),false);
        assert.equal(card.target.all.some(n=>n.tag==='button'),false);
    }
});

test('due beats future, future beats unscheduled and cross-day hints include the date', async t => {
    t.mock.method(Date, 'now', () => now);
    const open = pair.map(c=>({...c, timezone:'Asia/Shanghai', due_turn_id:null, reminded_at:null, remind_at:null}));
    assert.match((await drawChecklist(open,'created')).title, /想先做哪件？.*还有 2 件没定时间/);
    const future = {...open[1], title:'紧急：提交', remind_at:due};
    const tomorrow = {...open[0], remind_at:'2026-12-15T08:00:00+08:00'};
    assert.match((await drawChecklist([open[0],future],'list')).title,/下一件在 07:00.*第 2 件 · 紧急：提交/);
    assert.match((await drawChecklist([tomorrow,future],'list')).title,/下一件在 07:00/);
    assert.match((await drawChecklist([tomorrow,open[1]],'list')).title,/(明天|12\/15).*08:00/);
    const overdue = {...open[0], remind_at:new Date(now).toISOString()};
    assert.match((await drawChecklist([overdue,future],'list')).title,/先做第 1 件吧.*这件已经到点了/);
    const earlier = {...open[1], remind_at:new Date(now-60000).toISOString()};
    assert.match((await drawChecklist([overdue,earlier],'list')).title,/先做第 2 件吧.*最早到点/);
    const sameMinute = {...earlier, id:'C', remind_at:new Date(now-12000).toISOString()};
    assert.match((await drawChecklist([overdue,sameMinute,earlier],'list')).title,/先做第 2 件吧.*同时到点/);
    const deadline = {...overdue, title:'投标截止'};
    assert.match((await drawChecklist([deadline,earlier],'list')).title,/先做第 1 件吧.*截止/);
});

test('a recommendation below the fold keeps its original position and is easy to reveal', async () => {
    const cards = ['收邮件','买菜','看书','洗衣','重要：带资料','理发'].map((title,i) => scheduledTodo(String(i),title));
    const {target, rows} = await drawChecklist(cards);
    const fold = target.all.find(n => n.className === 'todo-fold');
    assert.equal(fold.textContent,'展开查看第 5 件');
    assert.match(fold.attrs['aria-label'],/剩余 2 项/);
    assert.equal(rows[4].hidden,true);
    await fold.click();
    assert.equal(fold.attrs['aria-label'],'收起');
    assert.equal(rows[4].hidden,false);
    assert.ok(rows[4].className.includes('todo-focus'));
});

test('one checklist per chat delivery, in receipt order, with current completion and no early reminder', async () => {
    const {conversationCards, readChatCards, renderTaskCard} = await import('../apps/web/cards.js');
    const created = {id:'created', reminder:receipt(pair,'created')};
    const done = {...pair[0], revision:2, status:'completed', remind_at:null};
    const current = [pair[1], done];
    const reads = [];
    const api = async path => { reads.push(path); return [...current, scheduledTodo('C','无关')]; };
    assert.deepEqual(await readChatCards({api}, [created]), []);
    assert.deepEqual(reads, []);
    const cards = await readChatCards({api}, [created, group]);
    assert.deepEqual(cards, current);
    assert.deepEqual(reads, ['cards']);
    const timeline = conversationCards([created, group], cards);
    assert.deepEqual([...timeline.keys()], ['group']);
    const target = new Node('article');
    renderTaskCard(ui, timeline.get('group'), target, () => assert.fail(), {inChat:true});
    assert.match(target.words, /1\s*\/\s*2/);
    assert.match(target.words, /交报告.*取快递/);
    assert.equal(target.all.filter(n => n.tag === 'ol').length, 1);
    assert.equal(target.all.filter(n => n.tag === 'li').length, 2);
    assert.equal(target.all.filter(n => n.tag === 'button').length, 2);
    assert.equal(target.all.find(n => n.tag === 'progress').value, 1);
    assert.deepEqual(await readChatCards({api}, [{id:'feedback', reminder:receipt(pair,'updated')}]), current);
    assert.equal(conversationCards([{id:'feedback', reminder:receipt(pair,'updated')}], current).size, 0);
});

test('missing, hidden, mismatched or malformed checklist receipts fall back to text', async () => {
    const {conversationCards, readChatCards} = await import('../apps/web/cards.js');
    for (const [turn, cards] of [
        [{...group, hidden_roles:['assistant']}, pair],
        [{...group, role:'user'}, pair],
        [{...group, reminder:receipt([pair[0],pair[0]])}, pair],
        [{...group, reminder:{...receipt(pair),items:[null]}}, pair],
        [{...group, reminder:receipt([{...pair[0],title:null}])}, [{...pair[0],title:null}]],
        [group, [pair[0]]],
        [group, [{...pair[0],subtype:'note'},pair[1]]],
        [group, [{...pair[0],revision:0},pair[1]]],
    ]) assert.equal(conversationCards([turn], cards).size, 0);
    const api = async () => { throw Error('unavailable'); };
    assert.deepEqual(await readChatCards({api}, [group]), []);
});

test('an owner list or untimed creation can be completed without snoozing future appointments early', async () => {
    const {conversationCards, renderTaskCard} = await import('../apps/web/cards.js');
    for (const state of ['created','list']) {
        const cards = pair.map(item => ({...item, remind_at:null, due_turn_id:null, reminded_at:null}));
        if (state === 'list') cards[1].remind_at = '2099-12-15T07:00:00+08:00';
        const turn = {role:'assistant', turn_id:'result', id:'msg', card_reminder:receipt(cards,state)};
        const preview = new Node('article'), calls = [], updates = [];
        const api = async (...args) => {
            calls.push(args);
            return {...cards[0],revision:2,status:'completed'};
        };
        const view = conversationCards([turn], cards).get('msg');
        assert.ok(view);
        renderTaskCard({...ui, api}, view, preview, row => updates.push(row), {inChat:true});
        const rows = preview.all.filter(n => n.tag === 'li');
        assert.equal(rows[1].all.filter(n => n.tag === 'button').length, state === 'list' ? 1 : 2);
        const complete = rows[0].all.find(n => n.tag === 'button' && n.attrs['aria-label']?.includes('完成'));
        await Promise.all([complete.click(), complete.click()]);
        assert.deepEqual(calls, [['cards/A/respond','POST',{revision:1,action:'complete'}]]);
        assert.equal(updates.length, 1);
    }
});

test('a moved row stays in place but cannot be edited again from a stale group', async () => {
    const {conversationCards, renderTaskCard} = await import('../apps/web/cards.js');
    const postponed = {...pair[1], revision:2, reminded_at:null, due_turn_id:null,
        snoozed_turn_id:'group', remind_at:'2099-12-14T07:10:00+08:00'};
    for (const item of [postponed, {...postponed,due_turn_id:'new',reminded_at:postponed.remind_at}]) {
        const cards = [pair[0], item];
        const view = conversationCards([group], cards).get('group');
        assert.ok(view);
        const target = new Node('article'), requests = [];
        const api = async (...args) => {
            requests.push(args);
            return {...postponed,id:'A'};
        };
        renderTaskCard({...ui, api}, view, target, () => {}, {inChat:true});
        const rows = target.all.filter(n => n.tag === 'li');
        assert.ok(!rows[1].all.some(n => n.tag === 'button'));
        assert.ok(!target.all.some(n => n.className === 'todo-bulk'));
        await rows[0].all.find(n => n.tag === 'button' && n.attrs['aria-label']?.startsWith('10 分钟后提醒')).click();
        assert.deepEqual(requests, [['cards/A/respond','POST',{revision:1,action:'snooze',minutes:10}]]);
    }
});

test('all eligible tasks snooze together after confirmation with one revision-checked request', async () => {
    const {conversationCards, renderTaskCard} = await import('../apps/web/cards.js');
    for (const conflict of [true,false]) {
        const requests = [], updates = [];
        const cards = [...pair, {...scheduledTodo('C','已取消'),status:'cancelled',revision:2}];
        const latest = pair.map(item => ({...item, revision:2, due_turn_id:null}));
        const api = async (...args) => {
            requests.push(args);
            if (conflict && args[1] === 'POST') throw Error('409 "revision_conflict"');
            return args[1] === 'POST' ? latest : [...latest, scheduledTodo('D','无关待办')];
        };
        const confirmButton = (label,title,message,click) => Object.assign(
            new Node('button',label), {message,click,confirmed:true});
        const target = new Node('article');
        const view = conversationCards([{...group,reminder:receipt(cards)}], cards).get('group');
        assert.ok(view);
        renderTaskCard({...ui,api,confirmButton}, view, target, data => updates.push(...[data].flat()), {inChat:true});
        const confirm = target.all.find(n => n.confirmed);
        assert.equal(confirm.textContent,'2 项延后 10 分钟');
        assert.match(confirm.message,/2 项/);
        if (conflict) await assert.rejects(confirm.click(),/revision_conflict/);
        else await Promise.all([confirm.click(),confirm.click()]);
        assert.deepEqual(requests[0], ['cards/todos/snooze','POST',{
            items:[{id:'A',revision:1},{id:'B',revision:1}],minutes:10,
        }]);
        assert.deepEqual(requests.slice(1),conflict ? [['cards']] : []);
        assert.deepEqual(updates, latest);
    }
});

test('long checklists disclose four items first, keep ordinals, and require expanding before bulk changes', async () => {
    const {conversationCards, renderTaskCard} = await import('../apps/web/cards.js');
    const cards = ['一','二','三','四','五','六'].map(id => scheduledTodo(id, '事项'+id));
    const make = changes => conversationCards([{...group, reminder:{...receipt(cards),...changes}}],cards).get('group');
    const target = new Node('article'), expandedGroups = new Set();
    const confirmButton = name => new Node('button',name);
    const draw = (data, node) => renderTaskCard({...ui,confirmButton}, data, node, () => {}, {inChat:true, expandedGroups});
    draw(make(), target);
    const visible = node => node.all.filter(n => n.tag === 'li' && !n.hidden);
    assert.equal(visible(target).length, 4);
    const all = target.all.find(n => n.textContent.includes('全部延后'));
    const fold = target.all.find(n => n.textContent.includes('展开剩余 2 项'));
    assert.equal(fold.attrs['aria-expanded'],'false');
    assert.equal(all.hidden,true);
    await fold.click();
    assert.equal(visible(target).length, 6);
    assert.equal(all.hidden,false);
    assert.equal(fold.attrs['aria-expanded'],'true');
    const newer = new Node('article');
    draw(make(), newer);
    assert.equal(visible(newer).length, 6);
    assert.match(visible(newer).at(-1).words, /6\. 事项六/);
    const note = '只显示前 10 项，可在卡片收件箱查看全部。';
    draw(make({state:'list',truncated:true,text:note}),newer);
    assert.ok(newer.words.includes(note));
});

test('a card title that no longer matches a numbered item retires the whole group', async () => {
    const {conversationCards} = await import('../apps/web/cards.js');
    assert.equal(conversationCards([group], [{...pair[0],title:'其他事项'},pair[1]]).size,0);
});

test('the message projection cannot re-enable a moved list item or turn an old timer into an untimed creation', async () => {
    const {conversationCards, renderTaskCard} = await import('../apps/web/cards.js');
    const card = {...pair[0], revision:2, reminded_at:null, due_turn_id:null, remind_at:'2099-12-14T09:30:00Z'};
    const message = (state, row) => {
        const reminder = receipt([row],state);
        Object.assign(reminder.items[0], {original_revision:1, original_remind_at:due});
        return {role:'assistant',turn_id:'turn',id:'msg',card_reminder:reminder};
    };
    const target = new Node('article');
    const view = conversationCards([message('list',card)], [card]).get('msg');
    renderTaskCard(ui, view, target, () => assert.fail(), {inChat:true});
    assert.equal(target.all.filter(n => n.tag === 'button').length,0);
    const done = {...card,status:'completed',remind_at:null};
    assert.equal(conversationCards([message('created',done)],[done]).size,0);
});

test('numeric dates use the requested zone and leave action data untouched', async () => {
    const {displayTime,displayDates} = await import('../apps/web/display-time.js');
    assert.equal(displayTime('2026-12-31T16:05:06Z',{zone:'Asia/Shanghai'}),'2027/01/01 00:05');
    assert.equal(displayTime('2026-12-31T16:05:06Z',{zone:'UTC',seconds:true}),'2026/12/31 16:05:06');
    assert.equal(displayDates('1月3日，2027年1月4日，2027-01-05'),'01/03，2027/01/04，2027/01/05');
    const raw = 'https://example.org/x/2026-12-21 2026-12-21T01:30:00Z `2026-12-21`';
    assert.equal(displayDates(raw),raw);
});
