const {test} = require('node:test');
const assert = require('node:assert/strict');
const Element = require('./support/web-element.cjs');

const topology = async snapshot => (await import('../apps/web/mind-atlas.js')).mindTopology(snapshot);

test('the four layers include receipts, tasks, owner preferences, capabilities and lessons from the snapshot', async () => {
    const {groups, edges, sources, seeds} = await topology({awareness: {
        owner: ['出门前想知道天气'], environment: ['手机报告未授权'], experiences: ['下次只询问城市'],
        tasks: [{goal:'每天早上看气温', state:'待补充', next_step:'还缺城市', updated_at:'2026-12-16T10:00:00Z'}],
        capabilities: [{key:'weather', label:'查天气', state:'有条件', detail:'只需城市', related:[]}]
    }});
    assert.deepEqual(groups.map(([, , rows]) => rows.map(row => row.title)), [
        ['手机报告未授权'], ['每天早上看气温'], ['出门前想知道天气', '查天气'], ['下次只询问城市']
    ]);
    assert.deepEqual(edges, []);
    assert.deepEqual(sources, []);
    assert.deepEqual(seeds, []);
});

test('only unambiguous declared combinations connect capabilities, without creating provenance links', async () => {
    const {all, edges} = await topology({
        sources: [{id:'a', title:'原文'}], memories:[{id:'b', text:'已确认', source_ids:['a']}],
        awareness: {capabilities:[
            {key:'locate', label:'手机定位', related:['查天气','查天气','手机定位','未知','原文','同名']},
            {key:'weather', label:'查天气', related:['手机定位']},
            {key:'x', label:'同名'}, {key:'y', label:'同名'}
        ]}
    });
    assert.ok(edges.some(([a,b]) => a === 'a' && b === 'b'));
    const pairs = edges.filter(([id]) => id !== 'a').map(edge => edge.map(id => all.get(id).record.title).sort());
    assert.deepEqual(pairs, [['手机定位', '查天气']]);
});

test('a missing or empty awareness projection leaves the earlier graph intact', async () => {
    const snapshot = {memories:[{id:'m', subject:'owner', text:'早点起床'}]};
    const prior = await topology(snapshot);
    for (const awareness of [undefined, null, {}, {tasks:null, owner:[], capabilities:[]}]) {
        const current = await topology({...snapshot, awareness});
        assert.deepEqual(current.groups, prior.groups);
        assert.deepEqual(current.edges, prior.edges);
    }
});

test('new tasks do not replace the selected receipt when the live snapshot refreshes', async () => {
    const older = {goal:'获取手机位置', state:'已完成', next_step:'单次定位成功', updated_at:'2026-12-16T08:59:50Z'};
    const newer = {goal:'核实手机定位', state:'待授权', next_step:'检查权限', updated_at:'2026-12-16T09:00:30Z'};
    const before = await topology({awareness:{tasks:[older]}});
    const after = await topology({awareness:{tasks:[newer, older]}});
    const selected = before.awareness.tasks[0].id;
    assert.equal(after.all.get(selected).record.title, older.goal);
});
test('V19 current sensors, open work, current host and confirmed scenes stay in their layers', async () => {
    const {groups} = await topology({embodiment:{
        identity:'Fairy',host:'测试 Mac',state:'运行中',health:'可用内存',senses:['iPhone 后置'],tools:['视频副本'],
        goals:[{id:'g',title:'简报',state:'待继续'}],experiences:[
            {id:'a',title:'待审信息',state:'待确认'},{id:'b',title:'书店',state:'已确认'}]
    }});
    const layers = groups.map(([, , rows]) => rows.map(row => row.title));
    assert.ok(layers[0].includes('iPhone 后置'));
    assert.ok(layers[1].includes('简报'));
    assert.ok(layers[2].some(title=>title.includes('测试 Mac')));
    assert.deepEqual(layers[3],['书店']);
    assert.ok(!layers.flat().includes('待审信息'));
});

test('current commitments stay separate from historical receipts and never confer actions', async () => {
    const row = {kind:'delivery', title:'每日简报', state:'已发到聊天', detail:'手机送达未知', next_step:'在原话题查看'};
    const {awareness} = await topology({awareness:{overview:[{...row,action:'confirm'}, null, {...row,kind:'test'}]}});
    assert.deepEqual(awareness.overview,[row]);
    assert.deepEqual(awareness.tasks,[]);
    assert.deepEqual((await topology({})).awareness.overview,[]);
});

const method = {id:'route-1_a', revision:4, goal:'查找资料', method:'浏览器 · 公开检索',
    successes:3, failures:1, state:'待核实', detail:'上次没有收到结果。'};
const body = {state:'运行中', senses:[], tools:[], goals:[], experiences:[]};

test('method experience requires an owner projection and an active host, never adding actions to the graph', async () => {
    const awareness = {methods:[{...method, action:'run', url:'secret'}]};
    const current = await topology({awareness, embodiment:body});
    assert.deepEqual(current.awareness.methods, [method]);
    assert.deepEqual(current.groups, (await topology({embodiment:body})).groups);
    for (const snapshot of [{}, {embodiment:body}, {awareness}, {awareness, embodiment:{...body, state:'待机'}}]) {
        assert.deepEqual((await topology(snapshot)).awareness.methods, []);
    }
    for (const methods of [null, [], [null], [method, method], [{...method, revision:0}],
        [{...method, id:'../x'}], [{...method, failures:-1}], [{...method, successes:'1'}]]) {
        assert.deepEqual((await topology({awareness:{methods}, embodiment:body})).awareness.methods, []);
    }
});

test('forgetting a method requires a confirmation, checks the receipt and refreshes once even after failure', async () => {
    const {renderAwareness} = await import('../apps/web/mind-awareness.js');
    const current = await topology({awareness:{methods:[method]}, embodiment:body});
    for (const result of [{ok:true}, {ok:false}, Error('409 secret'), Error('401 secret'), Error('network')]) {
        const calls = [], notices = [], life = new AbortController();
        const el = (tag,text) => new Element(tag,text);
        const ui = {
            el, view:el('main'), mindBrowsing:{}, viewSignal:life.signal, icon:() => el('svg'),
            panel(title, parent) {
                const panel = el('section');
                panel.append(el('h2', title));
                parent.append(panel);
                return panel;
            },
            confirmButton:(label, title, message, confirm) => Object.assign(el('button', label), {confirm, message}),
            closeDialog(){}, showToast:message => notices.push(message),
            async api(path, verb, payload) {
                calls.push([path, verb, payload]);
                if (result instanceof Error) throw result;
                return result;
            },
            async refresh() { calls.push('refresh'); life.abort(); }
        };
        const panel = renderAwareness(ui, current);
        for (const text of [method.goal, method.method, method.state, method.detail, '成功 3 次', '失败 1 次']) {
            assert.ok(panel.text.includes(text), text);
        }
        const button = panel.button('忘记');
        assert.ok(button.message);
        assert.deepEqual(calls, []);
        await Promise.all([button.confirm(), button.confirm()]);
        await button.confirm();
        assert.deepEqual(calls, [['cognition/methods/route-1_a', 'POST', {action:'forget', revision:4}], 'refresh']);
        if (!result.ok) assert.match(notices.join(''), /核对/);
        assert.doesNotMatch(notices.join(''), /secret/);
    }
});

test('judgment references current seeds only, and separates method availability from correctness', async () => {
    const {renderAwareness} = await import('../apps/web/mind-awareness.js');
    const judgment = {focus:'回应当前输入', approach:'先确认范围', basis:['有两条独立记忆'],
        next_step:'核实资料', uncertainty:'缺少原文', seed_ids:['seed:ok','seed:removed']};
    const awareness = {judgment:{...judgment, action:'run', url:'secret'}, methods:[{...method, trials:3, matches:1}]};
    const seeds = [{id:'seed:ok',kind:'tendency_seed',statement:'我喜欢先看例子',memory_ids:[],source_ids:[]}];
    const snap = await topology({awareness, seeds, embodiment:body});
    const el = (tag,text) => new Element(tag,text), selected = [];
    const ui = {el, view:el('main'), mindBrowsing:{}, icon:()=>el('svg'), confirmButton:()=>el('button'),
        panel(title, parent) {
            const panel = el('section');
            panel.append(el('h2', title)); parent.append(panel); return panel;
        }};
    const panel = renderAwareness(ui, snap, null, '', id => selected.push(id));
    for (const piece of ['回应当前输入','先确认范围','有两条独立记忆','核实资料','缺少原文','我喜欢先看例子','可用性','1 / 3'])
        assert.ok(panel.text.includes(piece), piece);
    assert.doesNotMatch(panel.text, /secret|seed:removed|准确率/);
    panel.all.find(n => n.tag === 'button' && n.textContent.includes('我喜欢先看例子')).onclick();
    assert.deepEqual(selected, ['seed:ok']);
    const removed = await topology({awareness, seeds:[], embodiment:body});
    assert.ok(!renderAwareness(ui,removed).text.includes('我喜欢先看例子'));
    const malformed = await topology({awareness:{judgment:{...judgment,basis:'untrusted'}}, embodiment:body});
    assert.ok(!renderAwareness(ui,malformed).text.includes('untrusted'));
});
