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

const briefing = {
    version:1, family:'briefing', revision:3, title:'今日简报', style:'standard',
    blocks:[{kind:'text',text:'今天有两件事。'}, {kind:'details',title:'附注',text:'来源见原文。'}],
    actions:['copy','speak','share','favorite','feedback'],
};
const articleURL = 'https://www.chinanews.com.cn/gn/2026/12-15/12345678.shtml';
const nodes = node => [node,...(node.children || []).flatMap(nodes)];

test('dynamic cards validate every block and only allow canonical official article links', async () => {
    const {validDynamicCard} = await import('../apps/web/dynamic-card.js');
    const article = {kind:'article',title:'标题',text:'来源 · 12月15日',url:articleURL};
    const blocks = [
        ...briefing.blocks, article,
        {...article,url:'https://news.cctv.com/2026/12/15/ARTI12345678901234567890261215.shtml'},
        {kind:'heading',text:'今日要点'}, {kind:'quote',text:'引文'},
        {kind:'list',items:['一','二']}, {kind:'timeline',items:['09:00 准备']},
        {kind:'metrics',rows:[['项目','2 个']]}, {kind:'table',rows:[['事项','状态'],['作业','开始']]},
        {kind:'progress',values:[0]}, {kind:'trend',values:[-1,2,2],text:'净变化'},
    ];
    for (const style of ['standard','compact','expanded']) {
        assert.equal(validDynamicCard({...briefing,blocks,style,family:'new_topic'}), true);
    }
    for (const invalid of [
        null, {}, {version:2}, {revision:-1}, {revision:0.5}, {title:' '}, {family:''}, {style:'x'},
        {actions:['eval']}, {actions:['speak','speak']}, {blocks:[]}, {blocks:Array(17).fill(blocks[0])},
        ...[null, {kind:'script'}, {kind:'list',items:[]}, {kind:'text',text:9},
            {kind:'text',text:'x',url:articleURL}, {kind:'metrics',rows:[['only']]},
            {kind:'table',rows:[['a','b'],['1']]}, {kind:'progress',values:[101]},
            {kind:'trend',values:[NaN,3]}, {kind:'trend',values:Array(61).fill(2)},
            ...[articleURL+'?x',articleURL+'#x',articleURL.replace('https','http'),
                articleURL.replace('www.','bad@www.'),articleURL.replace('.cn/','.cn:443/'),
                articleURL.replace('.cn/','.cn.example.org/'),articleURL.replace('12-15','02-30'),
                'https://news.cctv.com/2026/12/15/ARTI12345678901234567890261214.shtml',
                'javascript:alert(1)'].map(url => ({...article,url})),
        ].map(block => ({blocks:[...briefing.blocks,block]})),
    ]) assert.equal(validDynamicCard(invalid && Object.keys(invalid).length ? {...briefing,...invalid} : invalid), false, JSON.stringify(invalid));
});

test('dynamic chat cards survive refresh, keep raw text and receipts, and fall back for unsupported payloads', async t => {
    const {renderConversation} = await import('../apps/web/p1.js');
    const {ui,timeline} = conversationMock(t);
    const first = {id:'one',text:'请简报',reply:'原文一',dynamic_card:briefing};
    const turns = [first,{id:'two',reply:'原文二',dynamic_card:{...briefing,version:99}}];
    ui.api = async path => path === 'turns' ? turns : [];
    const chat = await renderConversation(ui);
    t.after(chat.dispose);
    const scroll = timeline();
    const [user,card,receipt] = scroll.children[0].children;
    assert.equal(user.text,'请简报');
    assert.ok(nodes(card).some(node => node.text === briefing.title));
    assert.equal(receipt.name,'查看本轮回执');
    assert.equal(scroll.children[1].children[0].text,'原文二');
    const original = nodes(card).find(n => n.text === '原文一');
    assert.equal(original.hidden,true);
    await nodes(card).find(n => n.name === '查看原文').click();
    assert.equal(original.hidden,false);
    turns.push({id:'three',reply:'主动发送',hidden_roles:['user'],model_route:{provider:'initiative',trigger:'news_brief'},dynamic_card:briefing});
    assert.equal(chat.onEvent({type:'turn.completed'}),true);
    await chat.refresh();
    assert.equal(scroll.children[0].children[1],card);
    assert.equal(original.hidden,false);
    assert.equal(nodes(scroll.children[2]).filter(node => node.text === briefing.title).length,1);
    assert.ok(!nodes(scroll.children[2]).some(node => node.text?.includes('undefined')));
    turns[0] = {...first,text:'',hidden_roles:['user']};
    await chat.refresh();
    assert.ok(!nodes(scroll.children[0]).some(node => node.text === briefing.title));
    turns[0] = {...first,reply:null,hidden_roles:['assistant']};
    await chat.refresh();
    assert.ok(!nodes(scroll.children[0]).some(node => node.text === briefing.title));
});

test('card actions target the assistant message and submit revisioned feedback once per decision', async t => {
    const {renderConversation} = await import('../apps/web/p1.js');
    const {ui,timeline} = conversationMock(t);
    const calls = [], turn = {id:'one',session_id:'study',reply:'消息原文',dynamic_card:briefing};
    ui.api = async (path,method,body) => {
        if (path === 'turns') return [turn];
        if (!method) return [];
        calls.push([path,method,body]);
        if (method === 'PATCH') return {msg_id:'one-assistant',favorite:body.favorite};
        if (body.action === 'undo') throw Error('409 revision_conflict');
        return {message:'只对以后的简报生效',revision:4};
    };
    const chat = await renderConversation(ui);
    t.after(chat.dispose);
    const card = timeline().children[0].children[0];
    const button = title => nodes(card).find(n => n.name === title || n.textContent === title);
    await button('收藏').click();
    await button('取消收藏').click();
    await Promise.all([button('更精简').click(),button('更详细').click()]);
    assert.ok(nodes(card).some(n => n.textContent === '只对以后的简报生效'));
    await button('撤销上次调整').click();
    assert.ok(nodes(card).some(n => n.textContent?.includes('样式已更新')));
    assert.deepEqual(calls,[
        ['sessions/study/messages/one-assistant','PATCH',{favorite:true}],
        ['sessions/study/messages/one-assistant','PATCH',{favorite:false}],
        ['dynamic-cards/one/feedback','POST',{action:'compact',revision:3}],
        ['dynamic-cards/one/feedback','POST',{action:'undo',revision:4}],
    ]);
});

test('only compact briefings fold articles after the first three and keep every source and warning', async () => {
    const {dynamicCard} = await import('../apps/web/dynamic-card.js');
    const ui = cardUI();
    const stories = Array.from({length:5}, (_, i) => ({
        kind:'article',title:'消息 ' + i,text:'中国新闻网',url:articleURL.replace('12345678',String(12000000+i)),
    }));
    for (const [style,count] of [['compact',5],['compact',3],['standard',5],['expanded',5]]) {
        const blocks = [{kind:'text',text:'报道未独立核实。'},...stories.slice(0,count),{kind:'text',text:'以上为全部报道。'}];
        const card = dynamicCard(ui, {id:'brief',reply:'完整原文',dynamic_card:{...briefing,blocks,style}});
        const body = nodes(card.root).find(n => n.cls === 'dc-body');
        const folded = style === 'compact' && count > 3;
        assert.equal(body.children.filter(n => n.tag === 'a').length,folded ? 3 : count);
        assert.deepEqual(nodes(body).filter(n => n.tag === 'a').map(n => n.href), stories.slice(0,count).map(s => s.url));
        assert.deepEqual(nodes(body).filter(n => n.tag === 'summary').map(n => n.text),folded ? ['其余 2 条报道'] : []);
        assert.deepEqual(nodes(body).filter(n => n.tag === 'p').map(n => n.text),['报道未独立核实。','以上为全部报道。']);
    }
});

test('browser handoff offers only trusted actions on the most recent live request', async t => {
    const {renderConversation} = await import('../apps/web/p1.js');
    const {ui,timeline} = conversationMock(t);
    const row = {id:'request', text:'查询', reply:'请在独立窗口处理', status:'completed',
        created_at:new Date().toISOString(),model_route:{provider:'searxng',browser_gate:'verification'}};
    const turns = [row];
    ui.api = async path=>path==='turns' ? turns : [];
    const chat = await renderConversation(ui);
    t.after(chat.dispose);
    function actions(el) {
        return [el.name,...(el.children||[]).flatMap(actions)].filter(label=>['继续核实网页','结束'].includes(label));
    }
    assert.deepEqual(actions(timeline()),['继续核实网页','结束']);
    turns.push({...row,id:'next',model_route:{provider:'ollama',browser_gate:'login'}});
    await chat.refresh();
    assert.deepEqual(actions(timeline()),[]);
    turns.push({...row,id:'expired',created_at:new Date(Date.now()-181000).toISOString()});
    await chat.refresh();
    assert.deepEqual(actions(timeline()),[]);
});

test('verified comparisons keep every option, starting price and source in the card', async () => {
    const {dynamicCard} = await import('../apps/web/dynamic-card.js');
    const blocks = [{kind:'table',title:'2027年4月2日 周五',rows:[['选项','价格'],['AB123\n09:15–10:30','66元起'],['12:00','70元']]},
        {kind:'text',text:'events.example · 以结算价为准'}];
    const card = dynamicCard(cardUI(), {id:'items',reply:'完整原文',dynamic_card:{...briefing,family:'offers',blocks}});
    assert.match(card.root.cls,/dc-offers/);
    assert.deepEqual(nodes(card.root).filter(n => n.tag === 'td').map(n => n.text),blocks[0].rows.slice(1).flat());
    assert.ok(nodes(card.root).some(n => n.text === blocks[1].text));
});

test('comparison links only open matching public HTTPS receipts on the same day', async () => {
    const {dynamicCard} = await import('../apps/web/dynamic-card.js');
    const blocks = [{kind:'table',title:'2027年4月2日',rows:[['选项','价格'],['12:00','70元']]}];
    const links = extra => {
        const reply = '2027-04-02 甲馆，来源报价。\n\n来源：[events.example](https://events.example/path)\n\n比价（未核价）：[compare.example](' + extra + ')';
        const card = dynamicCard(cardUI(), {id:'items',reply,dynamic_card:{...briefing,family:'offers',blocks}});
        return nodes(card.root).filter(n => n.tag === 'a').map(n=>n.href);
    };
    const url='https://compare.example/list?day=2027-04-02';
    assert.deepEqual(links(url),['https://events.example/path',url]);
    for (const wrong of [url.replace('04-02','04-03'),url.replace('https','custom'),url.replace('.example','.example.evil')])
        assert.deepEqual(links(wrong),['https://events.example/path']);
});

test('grouped comparisons preserve independent labels, context and values without inventing links', async () => {
    const {dynamicCard} = await import('../apps/web/dynamic-card.js');
    const blocks = [{kind:'text',text:'历史回复，价格未核实'},
        {kind:'table',title:'方案甲',rows:[['项目','值'],['颜色','蓝'],['容量','2 升']]},
        {kind:'table',title:'方案乙',rows:[['项目','值'],['颜色','红'],['附加条件','需预约']]}];
    const reply = '2027-04-02 方案。\n\n来源：[events.example](https://events.example/path)';
    const render = () => dynamicCard(cardUI(), {id:'test',reply,dynamic_card:{...briefing,family:'comparison',blocks}});
    const card = render();
    assert.match(card.root.cls,/dc-comparison/);
    const labels = tag => nodes(card.root).filter(n=>n.tag === tag).map(n=>n.text);
    assert.deepEqual(labels('h4'),['方案甲','方案乙']);
    assert.deepEqual(labels('dt'),['颜色','容量','颜色','附加条件']);
    assert.deepEqual(labels('dd'),['蓝','2 升','红','需预约']);
    assert.deepEqual(labels('a'),[]);
    blocks[0] = {kind:'text',text:'events.example · 以结算价为准'};
    assert.deepEqual(nodes(render().root).filter(n=>n.tag === 'a').map(n=>n.href),['https://events.example/path']);
});

test('catalog keeps the complete list and dated source behind a short preview', async () => {
    const {dynamicCard} = await import('../apps/web/dynamic-card.js');
    const blocks = [{kind:'text',text:'2027-04-02'}, {kind:'table',rows:[['选项','详情'], ...Array.from({length:8},(_,i)=>['场次'+i,'剩余2'])]}];
    const url = 'https://kyfw.12306.cn/otn/leftTicket/init?date=2027-04-02';
    const reply = '2027-04-02\n\n来源：[kyfw.12306.cn]('+url+')';
    const card = dynamicCard(cardUI(), {id:'test',reply,dynamic_card:{...briefing,family:'catalog',blocks}});
    assert.ok(nodes(card.root).some(n=>n.text==='其余 5 条'));
    assert.ok(nodes(card.root).some(n=>n.text==='场次7\n剩余2'));
    assert.ok(nodes(card.root).some(n=>n.href===url));
});

test('catalog links are bound to rows across blocks and never run instructions', async () => {
    const {validDynamicCard} = await import('../apps/web/dynamic-card.js');
    const source='https://public.example/browse';
    const card={version:1,family:'catalog',style:'standard',revision:0,title:'目录',actions:['copy'],
        blocks:['甲','乙'].map(label=>({kind:'table',rows:[['名称','信息'],[label,'介绍']]}))};
    const valid = (items, extra={}) => validDynamicCard({...card,destinations:{source,items,...extra}});
    assert.equal(valid(['',source+'/2']),true);
    const {dynamicCard} = await import('../apps/web/dynamic-card.js');
    const rendered = dynamicCard(cardUI(),{id:'new',reply:'original',dynamic_card:{...card,destinations:{source,items:['',source+'/2']}}});
    const links = nodes(rendered.root).filter(n=>n.tag==='a');
    assert.deepEqual(links.map(l=>l.href),[source+'/2',source]);
    assert.ok(links.every(l=>l.rel==='noopener noreferrer'));
    assert.equal(valid([source]),false);
    assert.equal(valid(['',''],{script:'click'}),false);
    for(const link of ['javascript:void(0)','https://fake.example/x','https://public.example@fake.example/x',
        source+'?token=test',source+'/%256cogin',source+'/%70ayment',source+'?next=https://evil.example/']) {
        assert.equal(valid(['',link]),false,link);
    }
});
