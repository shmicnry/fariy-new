import assert from 'node:assert/strict';
import {setTimeout as delay} from 'node:timers/promises';
import {test} from 'node:test';
import {createDuplexPlayer} from '../apps/web/duplex-player.js';

function fixture(waitMs) {
    const decoders = new Map();
    const sources = [];
    const acks = [];
    const failures = [];
    const ctx = {
        currentTime: 5,
        destination: {},
        decodeAudioData(bytes) {
            const seq = new Uint8Array(bytes)[0];
            return new Promise((resolve, reject) => decoders.set(seq, {
                resolve: () => resolve({seq, duration: 0.1}), reject
            }));
        },
        createBufferSource() {
            return {
                connect() {}, disconnect() {},
                start(when) { this.when = when; sources.push(this); },
                stop() { this.stopped = true; },
            };
        },
    };
    const player = createDuplexPlayer({
        context: () => ctx, onPlaying: () => {}, onFailure: () => failures.push(true), waitMs,
        ack: (msg, played, outcome) => acks.push([msg.seq, played, outcome]),
    });
    const receive = (seq, {total = 2, hasAudio = true} = {}) => player.receive({
        item_id: 'turn', playback_id: 'playback', kind: 'reply', seq, total,
        audio_base64: hasAudio ? btoa(String.fromCharCode(seq)) : null
    });
    return {player, ctx, decoders, sources, acks, failures, receive};
}

test('reverse decoding still plays in order and marks the output clock once', async (t) => {
    const f = fixture();
    t.after(() => f.player.clear());
    performance.clearMarks('fairy-duplex-first-output');
    let outputClock;
    f.ctx.getOutputTimestamp = () => outputClock;

    const p0 = f.receive(0);
    const p1 = f.receive(1);
    f.decoders.get(1).resolve();
    await p1;
    assert.deepEqual(f.sources, []);
    f.decoders.get(0).resolve();
    await p0;
    assert.deepEqual(f.sources.map(s => s.buffer.seq), [0]);
    assert.deepEqual(f.acks, []);
    assert.equal(performance.getEntriesByName('fairy-duplex-first-output').length, 0);
    outputClock = {contextTime: 5.01, performanceTime: performance.now() + 10};
    await delay(60);
    const [mark] = performance.getEntriesByName('fairy-duplex-first-output');
    assert.ok(Math.abs(mark.startTime - (outputClock.performanceTime - 10)) < 1e-3);
    assert.equal(mark.detail.method, 'output-timestamp');
    assert.equal(mark.detail.seq, 0);

    f.sources[0].onended();
    assert.deepEqual(f.sources.map(s => s.buffer.seq), [0, 1]);
    f.sources[1].onended();
    assert.deepEqual(f.acks, [[0, true, undefined], [1, true, undefined]]);
    assert.equal(performance.getEntriesByName('fairy-duplex-first-output').length, 1);
});

test('starts sequence zero even if sequence one has not arrived', async (t) => {
    const f = fixture();
    t.after(() => f.player.clear());
    const p0 = f.receive(0);
    f.decoders.get(0).resolve();
    await p0;
    assert.deepEqual(f.sources.map(s => s.buffer.seq), [0]);
});

test('interrupt invalidates active and still-decoding audio', async (t) => {
    const f = fixture();
    t.after(() => f.player.clear());
    const p0 = f.receive(0);
    const p1 = f.receive(1);
    f.decoders.get(0).resolve();
    await p0;
    const staleEnd = f.sources[0].onended;
    f.player.stop('playback');
    f.decoders.get(1).resolve();
    await p1;
    await f.receive(1);
    staleEnd();
    assert.equal(f.sources.length, 1);
    assert.equal(f.sources[0].stopped, true);
    assert.deepEqual(f.acks, [[0, false, undefined]]);
});

test('disconnect clears pending decoding without acknowledging a stale session', async () => {
    const f = fixture();
    const p0 = f.receive(0);
    f.player.clear();
    f.decoders.get(0).resolve();
    await p0;
    assert.deepEqual(f.sources, []);
    assert.deepEqual(f.acks, []);
});

test('invalid audio stops playback and never advances to a decoded later chunk', async (t) => {
    const f = fixture();
    t.after(() => f.player.clear());
    const p0 = f.receive(0);
    const p1 = f.receive(1);
    f.decoders.get(1).resolve();
    await p1;
    f.decoders.get(0).reject(new Error('decode failed'));
    await p0;
    assert.equal(f.failures.length, 1);
    assert.deepEqual(f.acks, [[0, false, 'failed']]);
    assert.deepEqual(f.sources, []);
});

test('missing next segment times out without skipping it', async (t) => {
    const f = fixture(10);
    t.after(() => f.player.clear());
    const p1 = f.receive(1);
    f.decoders.get(1).resolve();
    await p1;
    await delay(30);
    assert.deepEqual(f.acks, [[0, false, 'failed']]);
    assert.deepEqual(f.sources, []);
});

test('text-only segments acknowledge display but never audio playback', async (t) => {
    const f = fixture();
    t.after(() => f.player.clear());
    await f.receive(1, {hasAudio: false});
    await f.receive(0, {hasAudio: false});
    assert.deepEqual(f.acks, [[0, false, 'displayed'], [1, false, 'displayed']]);
    assert.deepEqual(f.sources, []);
});
