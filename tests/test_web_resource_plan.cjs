const {test} = require('node:test');
const assert = require('node:assert/strict');

test('resource plans distinguish a verified alternative from an unresolved original goal', async () => {
    const {resourceLines} = await import('../apps/web/home.js');
    const plan = {goal:'视频', selected:'阅读', missing:['视频'], verified:false, status:'unknown',
        attempts:[{method:'read.pdf', result:'book_extract_failed'}]};
    const data = {active:true, resources:[], tools:[], skills:[], peers:0, experience:[], pending:1, running:0, waiting:0, recent:[plan]};
    assert.match(resourceLines(data).join(' '), /视频 → 阅读.*待核实.*read.pdf.*解析失败/);
    plan.verified = true;
    plan.status = 'completed';
    assert.match(resourceLines(data).join(' '), /视频 → 阅读.*阅读已验证/);
    assert.doesNotMatch(resourceLines({...data, active:false}).join(' '), /视频/);
});
