const {test} = require('node:test');
const assert = require('node:assert/strict');

test('software evidence distinguishes transfer, recovery and stale claims', async () => {
    const {softwareLines} = await import('../apps/web/home.js');
    const record = {application:'NewApp', goal:'搜索', level:'candidate', evidence:1, origin:'transfer',
        proof:'结果匹配', steps:['探索栏目','搜索'], reused:1, repairs:0, attempts:2, observations:4, subject:'私密参数'};
    const text = softwareLines(record).join(' ');
    assert.match(text, /迁移/);
    assert.match(text, /待复验/);
    assert.doesNotMatch(text, /私密参数|已掌握/);
    assert.match(softwareLines({...record, level:'recheck',origin:'repair'}).join(' '), /需重新核实.*修复/);
    assert.match(softwareLines({...record, level:'verified',evidence:3}).join(' '), /已验证.*3/);
});
