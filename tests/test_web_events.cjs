const {test} = require('node:test');
const assert = require('node:assert/strict');

test('revocation of a paired device does not stop the owner event stream', async t => {
    const {watchEvents} = await import('../apps/web/p1.js');
    const events = [
        {seq: 8, type: 'device.revoked', payload: {id: 'old-device'}},
        {seq: 9, type: 'card.created'},
        {type: 'session.expired'},
    ];
    const frames = events.map(event => 'data: ' + JSON.stringify(event) + '\n\n');
    t.mock.method(globalThis, 'fetch', async () => new Response(frames.join('')));
    const seen = [];
    const stop = watchEvents(event => seen.push(event), () => {}, 7);
    t.after(stop);
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(seen, events);
});

test('a restored server resumes live updates from its own head', async () => {
    const {resumeEventCursor} = await import('../apps/web/p1.js');
    assert.equal(resumeEventCursor('150', 5), 5);
    assert.equal(resumeEventCursor('4', 5), 4);
    assert.equal(resumeEventCursor(null, 5), 5);
    assert.equal(resumeEventCursor('corrupt', 5), 5);
});
