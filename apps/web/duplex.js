import './portrait.js';
import {panelPair, character, trackMouth} from './workspace.js';
import {explain} from './p1.js';

const workStateLabels = {
    QUEUED: '排队中',
    RUNNING: '处理中',
    COMPLETED: '已完成 · 待播报',
    DELIVERING: '正在播报',
    DELIVERED: '已播完',
    DISPLAYED: '文字已展示 · 音频未播完',
    PLAYBACK_FAILED: '音频播放失败 · 结果已保存',
    FAILED: '失败',
    CANCELLING: '取消中',
    CANCELLED: '已取消'
};
const orbLabels = {
    disconnected: '未连接',
    idle: '待命 · 开口即可',
    listening: '聆听中',
    thinking: '思考中',
    speaking: '回应中 · 可随时打断'
};

// Decode concurrently, drain in arrival order. A disconnected socket owns no future audio.
export function decodeQueue() {
    let pending = [];
    return {
        add(promise, consume) {
            const slot = {consume};
            const batch = pending;
            batch.push(slot);
            const settle = buffer => {
                if (batch !== pending) return;
                slot.ready = true;
                slot.buffer = buffer;
                while (batch === pending && batch[0]?.ready) {
                    const next = batch.shift();
                    next.consume(next.buffer);
                }
            };
            promise.then(settle, () => settle(null));
        },
        reset() { pending = []; }
    };
}

export async function renderDuplex(ui) {
    const {el, api, panel, button, controlLabel, validateFields, openDialog, closeDialog, showToast} = ui;
    let disposed = false;
    let connected = false;
    let ready = false;
    let ws = null;
    let audioCtx = null;
    let micStream = null;
    let micSource = null;
    let processor = null;
    let worksTimer = null;
    let flashTimer = null;
    let stopMouth;
    let playing = null;
    let worksSnapshot = '';
    const queue = [];
    const decoding = decodeQueue();
    const items = new Map();
    const works = new Map();
    const stale = () => disposed || (location.hash.slice(1) || 'overview') !== 'duplex';

    const stagePanel = panel('全双工对话');
    const statusRow = el('div', undefined, 'duplex-capabilities');
    stagePanel.append(statusRow);
    const stage = el('div', undefined, 'duplex-stage');
    stage.dataset.state = 'disconnected';
    const actor = character(ui, {label:'全双工对话'}, true, true);
    const orbWrap = el('div', undefined, 'duplex-orb-wrap');
    const orb = el('div', undefined, 'duplex-orb');
    orbWrap.append(
        orb,
        el('div', undefined, 'duplex-ring'),
        el('div', undefined, 'duplex-ring duplex-ring-b'),
        el('div', undefined, 'duplex-orbit')
    );
    const bars = el('div', undefined, 'duplex-bars');
    for (let i = 0; i < 5; i += 1) bars.append(el('span'));
    const stateLabel = el('p', orbLabels.disconnected, 'duplex-state-label');
    stateLabel.setAttribute('aria-live', 'polite');
    const voiceState = el('div', undefined, 'duplex-voice-state');
    voiceState.append(orbWrap, bars, stateLabel);
    stage.append(actor, voiceState);
    stagePanel.append(stage);
    const setOrb = (state) => {
        const next = orbLabels[state] ? state : 'idle';
        stage.dataset.state = next;
        stateLabel.textContent = orbLabels[next];
        actor.updateInteraction(next === 'disconnected' ? 'idle' : playing ? 'speaking' : next);
    };

    const controls = el('div', undefined, 'button-row duplex-controls');
    const connectBtn = el('button', '开始对话', 'button button-primary');
    connectBtn.type = 'button';
    const canConnect = location.protocol !== 'file:' && Boolean(navigator.mediaDevices?.getUserMedia && window.AudioContext);
    const restoreConnect = () => {
        connectBtn.disabled = !canConnect;
        connectBtn.textContent = '开始对话';
        connectBtn.className = 'button button-primary';
    };
    restoreConnect();
    if (!canConnect) stagePanel.append(el('p', '全双工对话需要连接 Fairy 服务并使用支持麦克风的浏览器。', 'muted'));
    connectBtn.onclick = () => {
        if (connected) teardown('对话结束');
        else connect();
    };
    const interruptBtn = button('中断', async () => {
        if (!connected) throw new Error('请先开始对话');
        if (!send({type: 'interrupt'})) throw Error('连接已断开，请重新连接。');
    });
    const delegateBtn = el('button', '委派后台任务', 'button button-secondary');
    delegateBtn.type = 'button';
    delegateBtn.onclick = () => {
        if (!connected) {
            showToast('请先开始对话', 'error');
            return
        }
        const body = el('div', undefined, 'confirm-content');
        const textarea = el('textarea');
        controlLabel('任务说明', textarea, body, {rows: 4, maxChars: 16000, required: true, help: '任务结果会在你空闲时播报。'});
        const actions = el('div', undefined, 'button-row dialog-actions');
        const cancel = el('button', '取消', 'button button-secondary');
        cancel.type = 'button';
        cancel.onclick = closeDialog;
        const submit = button('开始委派', async () => {
            if (!validateFields(textarea)) return false;
            const text = textarea.value.trim();
            if (!send({type: 'delegate', text})) throw Error('连接已断开，已保留任务说明。');
            closeDialog();
            return false;
        });
        actions.append(cancel, submit);
        body.append(actions);
        openDialog('委派后台任务', body, {variant: 'modal', dismissOnBackdrop: false});
        textarea.focus();
    };
    controls.append(connectBtn, interruptBtn);
    stagePanel.append(controls);

    const transcriptPanel = panel('对话记录');
    const sessionLog = el('div', undefined, 'duplex-log');
    transcriptPanel.before(sessionLog);
    sessionLog.append(transcriptPanel);
    panelPair(ui, stagePanel, sessionLog).classList.add('duplex-room');
    const scroll = el('div', undefined, 'conversation-scroll duplex-scroll');
    scroll.tabIndex = 0;
    scroll.setAttribute('aria-label', '对话记录');
    const emptyTranscript = el('p', '开始对话后，在这里查看转写和回答。', 'workspace-empty');
    scroll.append(emptyTranscript);
    transcriptPanel.append(scroll);
    const addBubble = (role, text, tag) => {
        const article = el('article', undefined, 'conversation');
        const p = el('p', text, role === 'user' ? 'user-message' : 'assistant-message');
        article.append(p);
        if (tag) article.append(el('small', tag, 'route-note'));
        emptyTranscript.remove();
        scroll.append(article);
        scroll.scrollTop = scroll.scrollHeight;
        return p
    };
    const composer = el('div', undefined, 'duplex-composer');
    const input = el('input');
    input.type = 'text';
    controlLabel('文字消息', input, composer, {maxChars: 16000, required: true});
    const sendText = () => {
        if (!validateFields(input)) return false;
        const text = input.value.trim();
        if (!connected || !send({type: 'text', text})) {
            showToast(connected ? '连接已断开，已保留文字。' : '请先开始对话', 'error');
            return false;
        }
        addBubble('user', text);
        input.value = '';
        input.dispatchEvent(new Event('input', {bubbles:true}));
        input.focus();
        return false;
    };
    const sendButton = el('button', '发送', 'button button-primary');
    sendButton.type = 'button';
    sendButton.onclick = sendText;
    const syncSessionControls = () => {
        sendButton.disabled = !connected || !input.value.trim();
        interruptBtn.disabled = !connected;
        delegateBtn.disabled = !connected;
    };
    input.addEventListener('input', syncSessionControls);
    syncSessionControls();
    input.addEventListener('keydown', event => {
        if (event.key === 'Enter' && !event.repeat && !event.isComposing && event.keyCode !== 229) {
            event.preventDefault();
            sendButton.click();
        }
    });
    composer.append(sendButton);
    transcriptPanel.append(composer);

    const worksPanel = panel('后台任务', sessionLog);
    const worksActions = el('div', undefined, 'duplex-work-actions');
    worksActions.append(delegateBtn, el('p', '已完成的结果会在空闲时播报，播放回执决定送达状态。', 'muted'));
    worksPanel.append(worksActions);
    const worksList = el('div', undefined, 'duplex-works');
    worksPanel.append(worksList);
    const renderWorks = () => {
        const snapshot = JSON.stringify([...works.values()]);
        if (snapshot === worksSnapshot) return;
        worksSnapshot = snapshot;
        worksList.replaceChildren();
        if (!works.size) {
            worksList.append(el('p', '还没有后台任务。开始对话后点「委派后台任务」。', 'muted'));
            return
        }
        for (const work of [...works.values()].reverse()) {
            const row = el('article', undefined, 'memory-row');
            row.append(el('p', work.text));
            let label = workStateLabels[work.state] || work.state;
            if (work.state === 'FAILED' && work.error) label += ' · ' + work.error;
            row.append(el('small', label, 'muted'));
            if (['QUEUED', 'RUNNING', 'COMPLETED', 'DELIVERING'].includes(work.state)) {
                row.append(button('取消任务', async () => {
                    await api('duplex/works/' + work.id + '/cancel', 'POST', {});
                    await refreshWorks();
                }));
            }
            worksList.append(row);
        }
    };
    const refreshWorks = async () => {
        try {
            const list = await api('duplex/works');
            works.clear();
            for (const work of list) works.set(work.id, work);
            renderWorks();
        } catch {
            if (!worksSnapshot) worksList.replaceChildren(el('p', '暂时无法读取后台任务。', 'route-note'));
        }
    };
    try {
        const status = await api('duplex/status');
        statusRow.append(
            el('span', status.voice?.local_asr ? '本地识别可用' : '本地识别未配置', 'tag'),
            el('span', status.voice?.local_tts ? '本地合成可用' : '本地合成不可用', 'tag')
        );
    } catch { /* 状态行可选 */ }
    if (stale()) return {dispose};
    await refreshWorks();
    if (stale()) return {dispose};
    renderWorks();

    const downsample = (samples, from, to) => {
        const ratio = from / to;
        const length = Math.floor(samples.length / ratio);
        const out = new Int16Array(length);
        for (let i = 0; i < length; i += 1) {
            const start = Math.floor(i * ratio);
            const end = Math.min(samples.length, Math.floor((i + 1) * ratio));
            let sum = 0;
            let count = 0;
            for (let j = start; j < end; j += 1) {
                sum += samples[j];
                count += 1;
            }
            let v = count ? sum / count : 0;
            v = Math.max(-1, Math.min(1, v));
            out[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
        }
        return out
    };

    async function connect() {
        connectBtn.disabled = true;
        connectBtn.textContent = '正在连接…';
        try {
            if (!audioCtx) audioCtx = new AudioContext();
            if (audioCtx.state === 'suspended') await audioCtx.resume();
            micStream = await navigator.mediaDevices.getUserMedia({
                audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}
            });
        } catch {
            showToast('无法访问麦克风，请检查浏览器权限', 'error');
            restoreConnect();
            return
        }
        if (disposed) {
            stopMic();
            return
        }
        micSource = audioCtx.createMediaStreamSource(micStream);
        processor = audioCtx.createScriptProcessor(4096, 1, 1);
        processor.onaudioprocess = (event) => {
            if (ws && ws.readyState === 1 && ready) {
                ws.send(downsample(event.inputBuffer.getChannelData(0), audioCtx.sampleRate, 16000).buffer);
            }
        };
        micSource.connect(processor);
        processor.connect(audioCtx.destination);
        let socket;
        try {
            socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/v2/duplex/ws`);
        } catch {
            teardown('连接失败，请重试', 'error');
            return;
        }
        ws = socket;
        socket.onopen = () => send({type: 'auth'});
        socket.onmessage = (event) => {
            if (ws !== socket) return;
            let msg;
            try {
                msg = JSON.parse(event.data);
            } catch {
                return
            }
            handle(msg);
        };
        socket.onclose = () => {
            if (disposed || ws !== socket) return;
            if (connected) teardown('连接已断开', 'error');
            else {
                stopMic();
                restoreConnect();
                showToast('连接失败，请重试', 'error');
            }
        };
    }

    function handle(msg) {
        if (disposed) return;
        switch (msg.type) {
            case 'ready':
                connected = true;
                ready = true;
                syncSessionControls();
                setOrb(msg.state || 'idle');
                connectBtn.disabled = false;
                connectBtn.textContent = '结束对话';
                connectBtn.className = 'button button-secondary';
                worksTimer = setInterval(refreshWorks, 4000);
                refreshWorks();
                showToast('已连接，可以直接说话');
                break;
            case 'state':
                setOrb(msg.state);
                break;
            case 'vad':
                if (msg.event === 'speech_start') orbWrap.classList.add('is-voiced');
                else orbWrap.classList.remove('is-voiced');
                break;
            case 'transcript':
                addBubble('user', msg.text);
                break;
            case 'reply': {
                const route = msg.route;
                const source = route?.provider === 'memory' ? '已确认记忆'
                    : route?.cloud_used ? '云副模型' : '本地主模型';
                addBubble('assistant', msg.text, route?.model ? source + ' · ' + route.model : source);
                break;
            }
            case 'speech':
                onSpeech(msg);
                break;
            case 'stop_playback':
                stopItem(msg.playback_id ?? msg.item_id);
                break;
            case 'backchannel':
                orbWrap.classList.add('is-backchannel');
                clearTimeout(flashTimer);
                flashTimer = setTimeout(() => orbWrap.classList.remove('is-backchannel'), 600);
                break;
            case 'work':
                works.set(msg.work.id, msg.work);
                renderWorks();
                break;
            case 'error':
            case 'asr_error':
                showToast(msg.detail ? explain(msg.detail) : '发生错误', 'error');
                break;
        }
    }

    const itemFor = (id) => {
        if (!items.has(id)) items.set(id, {cancelled: false, acked: new Set(), bubble: null});
        return items.get(id)
    };
    function ack(item, seq, played, outcome) {
        if (item.acked.has(seq)) return;
        item.acked.add(seq);
        send({type: 'playback_ack', item_id: item.id, playback_id: item.playbackId, seq, played, outcome});
    }
    function onSpeech(msg) {
        const playbackKey = msg.playback_id ?? msg.item_id;
        const item = itemFor(playbackKey);
        item.id = msg.item_id;
        item.playbackId = msg.playback_id;
        if (msg.kind === 'work') {
            if (!item.bubble) item.bubble = addBubble('assistant', msg.text || '', '后台任务结果');
            else if (msg.text) item.bubble.textContent += msg.text;
            scroll.scrollTop = scroll.scrollHeight;
        }
        if (item.cancelled) {
            ack(item, msg.seq, false);
            return
        }
        if (!msg.audio_base64) {
            ack(item, msg.seq, false, 'displayed');
            return
        }
        let bytes;
        try {
            const raw = atob(msg.audio_base64);
            bytes = new Uint8Array(raw.length);
            for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
        } catch {
            ack(item, msg.seq, false, 'failed');
            return
        }
        decoding.add(audioCtx.decodeAudioData(bytes.buffer), buffer => {
            if (!buffer || disposed || item.cancelled) {
                ack(item, msg.seq, false);
                return
            }
            queue.push({playbackKey, seq: msg.seq, buffer, item, track:msg.performance});
            pump();
        });
    }
    function pump() {
        if (playing || !queue.length || disposed) return;
        const next = queue.shift();
        if (next.item.cancelled) {
            ack(next.item, next.seq, false);
            pump();
            return
        }
        const src = audioCtx.createBufferSource();
        src.buffer = next.buffer;
        src.connect(audioCtx.destination);
        playing = {src, playbackKey: next.playbackKey, seq: next.seq, item: next.item};
        const started = audioCtx.currentTime;
        actor.updateInteraction('speaking');
        stopMouth?.();
        stopMouth = trackMouth(actor, next.buffer, () => playing?.src === src ? audioCtx.currentTime - started : null, next.track);
        src.onended = () => {
            if (playing?.src !== src) return;
            playing = null;
            stopMouth?.();
            ack(next.item, next.seq, !next.item.cancelled && !disposed);
            pump();
            if (!playing) setOrb(stage.dataset.state);
        };
        src.start();
    }
    function stopItem(playbackKey) {
        const item = itemFor(playbackKey);
        item.cancelled = true;
        if (playing && playing.playbackKey === playbackKey) {
            stopMouth?.();
            try {
                playing.src.stop();
            } catch { /* 已停止 */ }
        }
        for (let i = queue.length - 1; i >= 0; i -= 1) {
            if (queue[i].playbackKey === playbackKey) {
                const [entry] = queue.splice(i, 1);
                ack(entry.item, entry.seq, false);
            }
        }
    }

    function stopMic() {
        if (processor) {
            processor.onaudioprocess = null;
            try {
                processor.disconnect();
            } catch { /* 已断开 */ }
            processor = null;
        }
        if (micSource) {
            try {
                micSource.disconnect();
            } catch { /* 已断开 */ }
            micSource = null;
        }
        if (micStream) {
            for (const track of micStream.getTracks()) track.stop();
            micStream = null;
        }
    }
    function teardown(reason, tone = 'success') {
        connected = false;
        ready = false;
        syncSessionControls();
        clearInterval(worksTimer);
        worksTimer = null;
        stopMic();
        const socket = ws;
        ws = null;
        if (socket) {
            try {
                socket.close();
            } catch { /* 已关闭 */ }
        }
        decoding.reset();
        items.clear();
        queue.length = 0;
        stopMouth?.();
        if (playing) {
            try {
                playing.src.stop();
            } catch { /* 已停止 */ }
            playing = null;
        }
        setOrb('disconnected');
        restoreConnect();
        if (reason && !disposed) showToast(reason, tone);
    }
    function dispose() {
        if (disposed) return;
        disposed = true;
        actor.dispose();
        teardown();
        clearTimeout(flashTimer);
        if (audioCtx) {
            audioCtx.close().catch(() => {});
            audioCtx = null;
        }
    }
    function send(obj) {
        if (ws?.readyState !== WebSocket.OPEN) return false;
        try {
            ws.send(JSON.stringify(obj));
            return true;
        } catch {
            return false;
        }
    }
    return {dispose}
}
