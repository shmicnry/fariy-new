const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const script = path.join(__dirname, '../apps/web/portrait.js');

test('player clock owns poses and clear on silence, stale and invalid inputs', async () => {
    await import('../apps/web/portrait.js');
    const rig = globalThis.FairyPortrait;
    const track = {v:1, frames:btoa(String.fromCharCode(0,63,255,0))};
    const sample = rig.decode(track, .16);
    assert.equal(sample(0)[0],0);
    assert.ok(sample(.04)[0] > .95);
    assert.ok(sample(.08)[1] > sample(.04)[1]);
    for (const time of [-1,NaN,.16,10]) assert.equal(sample(time)[0],0);
    assert.equal(rig.decode(track, 5),null);
    for (const bad of [null,{v:2,frames:'AA=='},{v:1,frames:'!'}, {v:1,frames:'A'.repeat(1450)}])
        assert.equal(rig.decode(bad,.04), null);
});
test('only calibrated looks can move, neutral fallback on unknown imagery',async () => {
    await import('../apps/web/portrait.js');
    const rig = globalThis.FairyPortrait;
    const cat = JSON.parse(fs.readFileSync(path.join(__dirname,'../server/fairy/wardrobe.json')));
    for (const look of Object.values(cat)) assert.ok(rig.known(look.sha256));
    assert.ok(rig.known('1973465fc906f088a3e2e749f4afa62aa1127ee43ccb046a2be7d51bb9fa81b0'));
    for (const key of ['unknown','__proto__','constructor','']) assert.ok(!rig.known(key));
    assert.ok(fs.statSync(script).size < 45000);
});


test('slow first decode stays ahead of fast second and old sessions cannot speak', async () => {
    const {decodeQueue} = await import('../apps/web/duplex.js');
    const q = decodeQueue();
    const out = [];
    let release;
    q.add(new Promise(r=>{release=r}), value=>out.push(value));
    q.add(Promise.resolve('second'), value=>out.push(value));
    await new Promise(r=>setImmediate(r));
    assert.deepEqual(out, []);
    release('first');
    await new Promise(r=>setImmediate(r));
    assert.deepEqual(out,['first','second']);
    q.add(Promise.resolve('late'), value=>out.push(value));
    q.reset();
    q.add(Promise.reject(new Error('bad')), value=>out.push(value));
    q.add(Promise.resolve('new'), value=>out.push(value));
    await new Promise(r=>setImmediate(r));
    assert.deepEqual(out,['first','second',null,'new']);
});
