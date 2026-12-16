const {test} = require('node:test');
const assert = require('node:assert/strict');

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
