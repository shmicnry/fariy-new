// Each playback starts decoding on arrival, but only its next sequence can play.
export function createDuplexPlayer({context, ack, onPlaying, onFailure, waitMs = 15000}) {
    const items = new Map();
    let playing = null;

    function itemFor(key) {
        if (!items.has(key)) items.set(key, {next: 0, chunks: new Map()});
        return items.get(key);
    }

    function stop(key, outcome) {
        const item = itemFor(key);
        if (item.closed && !item.cancelOutputMark) return;
        const chunk = item.chunks.get(item.next);
        const msg = item.message;
        const wasOpen = !item.closed;
        item.closed = true;
        clearTimeout(item.timer);
        item.chunks.clear();
        item.cancelOutputMark?.();
        if (playing?.item === item) {
            const {source} = playing;
            playing = null;
            source.onended = null;
            try { source.stop(); } catch { /* 已停止 */ }
            source.disconnect();
            onPlaying(null);
        }
        if (wasOpen && msg) {
            if (outcome === 'failed') onFailure();
            ack(chunk?.msg ?? {...msg, seq: item.next}, false, outcome);
        }
        pump();
    }

    function pump() {
        if (playing) return;
        for (const [key, item] of items) {
            if (item.closed || !item.message) continue;
            const chunk = item.chunks.get(item.next);
            if (!chunk || chunk.state === 'decoding') {
                item.timer ??= setTimeout(() => stop(key, 'failed'), waitMs);
                return;
            }
            clearTimeout(item.timer);
            item.timer = null;
            if (chunk.state === 'displayed') {
                item.chunks.delete(item.next++);
                ack(chunk.msg, false, 'displayed');
                if (item.next === item.message.total) item.closed = true;
                queueMicrotask(pump);
                return;
            }
            const ctx = context();
            let source;
            let started;
            try {
                source = ctx.createBufferSource();
                source.buffer = chunk.buffer;
                source.connect(ctx.destination);
                started = ctx.currentTime;
                playing = {item, source};
                source.start(started);
            } catch {
                stop(key, 'failed');
                return;
            }
            item.timer = setTimeout(() => stop(key, 'failed'), chunk.buffer.duration * 1000 + waitMs);
            source.onended = () => {
                if (playing?.source !== source) return;
                playing = null;
                clearTimeout(item.timer);
                item.timer = null;
                source.disconnect();
                item.chunks.delete(item.next++);
                ack(chunk.msg, true);
                if (item.next === item.message.total) item.closed = true;
                onPlaying(null);
                pump();
            };
            onPlaying({buffer: chunk.buffer, elapsed: () => playing?.source === source ? ctx.currentTime - started : null});
            if (!item.outputStarted) {
                item.outputStarted = true;
                item.cancelOutputMark = recordOutputStart(ctx, started, chunk.msg, () => {
                    item.cancelOutputMark = null;
                });
            }
            return;
        }
    }

    async function receive(msg) {
        const key = msg.playback_id ?? msg.item_id;
        const item = itemFor(key);
        if (item.closed || msg.seq < item.next || item.chunks.has(msg.seq)) return;
        item.message ??= msg;
        const chunk = {msg, state: msg.audio_base64 ? 'decoding' : 'displayed'};
        item.chunks.set(msg.seq, chunk);
        pump();
        if (chunk.state === 'displayed') return;
        try {
            const bytes = Uint8Array.from(atob(msg.audio_base64), (char) => char.charCodeAt(0));
            chunk.buffer = await context().decodeAudioData(bytes.buffer);
        } catch {
            if (!item.closed) stop(key, 'failed');
            return;
        }
        if (item.closed) return;
        chunk.state = 'ready';
        pump();
    }

    function clear() {
        // Close everything before stopping a source so pump cannot start a queued item.
        for (const item of items.values()) {
            item.closed = true;
            clearTimeout(item.timer);
            item.cancelOutputMark?.();
        }
        if (playing) {
            const {source} = playing;
            playing = null;
            source.onended = null;
            try { source.stop(); } catch { /* 已停止 */ }
            source.disconnect();
            onPlaying(null);
        }
        items.clear();
    }

    return {receive, stop, clear, get playing() { return playing !== null; }};
}

function recordOutputStart(ctx, started, msg, done) {
    const scheduledAt = performance.now();
    const fallback = scheduledAt + ((ctx.baseLatency || 0) + (ctx.outputLatency || 0)) * 1000;
    let timer;
    function sample() {
        const stamp = ctx.getOutputTimestamp?.();
        const hasClock = stamp?.performanceTime > 0;
        let startTime;
        let method;
        if (hasClock && stamp.contextTime >= started) {
            startTime = Math.max(0, stamp.performanceTime + (started - stamp.contextTime) * 1000);
            method = 'output-timestamp';
        } else if (!ctx.getOutputTimestamp && ctx.state === 'running' && ctx.currentTime > started && performance.now() >= fallback) {
            startTime = fallback;
            method = 'latency-estimate';
        }
        if (startTime !== undefined) {
            performance.mark('fairy-duplex-first-output', {startTime, detail: {
                playbackId: msg.playback_id ?? msg.item_id, itemId: msg.item_id, kind: msg.kind, seq: msg.seq, method
            }});
            done();
        } else if (performance.now() - scheduledAt < 15000) {
            timer = setTimeout(sample, 20);
        } else {
            done();
        }
    }
    timer = setTimeout(sample, 20);
    return () => clearTimeout(timer);
}
