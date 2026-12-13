const {test} = require('node:test');
const assert = require('node:assert/strict');

const blocked = {
    activity: 'video', action: 'start', status: 'blocked', verification: 'unsafe_focus',
    summary: '原有摘要', source: '/mock/private.mp4', application: '<mock-player>'
};
const messages = {
    initial_observe: '首次观察时发现当前窗口不适合操作，Fairy 未按下播放键。',
    pre_play_observe: '播放前再次检查时发现当前窗口不适合操作，Fairy 未按下播放键。',
    play_file: '按键前的窗口安全检查未通过，Fairy 未按下播放键。',
    post_play_observe: '复查时窗口安全检查未通过。可能已播放，请先核对播放进度，避免重复按键。'
};

for (const [playback_stage, message] of Object.entries(messages)) {
    test('fixed playback feedback for ' + playback_stage, async () => {
        const {activitySummary} = await import('../apps/web/home_media.js');
        for (const activity of ['music', 'video']) {
            const item = Object.freeze({...blocked, activity, playback_stage});
            assert.equal(activitySummary(item), message);
            assert.equal(activitySummary({...item, summary: ''}), message);
        }
    });
}

test('legacy and malformed stages keep the summary without coercion', async () => {
    const {activitySummary} = await import('../apps/web/home_media.js');
    assert.equal(activitySummary(blocked), blocked.summary);
    assert.equal(activitySummary({}), undefined);
    assert.equal(activitySummary(null), undefined);
    for (const playback_stage of [null, false, 1, '', 'unknown', 'constructor', '__proto__',
        'play_file ', 'PLAY_FILE', '/mock/play_file', ['play_file'], new String('play_file'),
        {toString() { throw Error('unexpected conversion'); }}]) {
        assert.equal(activitySummary({...blocked, playback_stage}), blocked.summary);
    }
});

test('only blocked media starts with unsafe focus get playback feedback', async () => {
    const {activitySummary} = await import('../apps/web/home_media.js');
    for (const override of [
        {activity: 'read'}, {activity: 'douyin'}, {activity: ['video']},
        {action: undefined}, {action: 'play_pause'}, {action: 'open'},
        {status: 'cancelled'}, {status: 'completed'}, {status: 'running'}, {status: 'revoked'},
        {verification: 'playback_unverified'}, {verification: 'focus_mismatch'}
    ]) {
        const item = {...blocked, playback_stage: 'post_play_observe', ...override};
        assert.equal(activitySummary(item), blocked.summary);
        assert.equal(activitySummary({...item, summary: ''}), '');
    }
});

// The home panel only needs the first option of each simulated selector.
class Element extends EventTarget {
    constructor(text, value) {
        super();
        this.text = text;
        this.value = value;
        this.children = [];
        this.classList = {add() {}};
    }
    append(...items) {
        if (!this.children.length) this.value ??= items[0]?.value;
        this.children.push(...items);
    }
    replaceChildren(...items) {
        this.children = items;
        this.value = items[0]?.value;
    }
    closest() { return this; }
    setAttribute(name, value) { this[name] = String(value); }
}

async function render(t, item) {
    const {homePanel} = await import('../apps/web/home.js');
    const original = Object.getOwnPropertyDescriptor(globalThis, 'Option');
    globalThis.Option = Element;
    t.after(() => {
        if (original) Object.defineProperty(globalThis, 'Option', original);
        else delete globalThis.Option;
    });
    const file = {id: 'sample', title: '模拟视频', kind: 'video'};
    const responses = {
        'home/status': {
            same_machine: true, environment: {}, help: [], recent: [item],
            preferences: {enabled: true, desktop_enabled: true, interests: {}, activities: ['video']}
        },
        'initiative/preferences': {},
        'home/spaces/life': {space: 'life', tools: [], grants: [], knowledge: [], sources: [file]},
        'home/study/life': {plan: null, ready: false},
        'home/media': {items: [file], players: {video: ['模拟播放器']}, recent: []},
        'home/tasks?space=life': {tasks: []},
        'home/growth/life': {lessons: [], skills: []}
    };
    const buttons = {}, posts = [], toasts = [];
    const home = await homePanel({
        panel: () => new Element(),
        el: (_, text) => new Element(text),
        controlLabel: (_, field, group) => group.append(field),
        button(label, handler) {
            buttons[label] = handler;
            return new Element(label);
        },
        showToast: (...args) => toasts.push(args),
        async api(path, method = 'GET', data) {
            if (method === 'GET') return responses[path];
            posts.push({path, method, data});
            return item;
        }
    }, {});
    const latest = home.children.findIndex(child => child.text === '最近一次 · 待协助');
    const history = home.children.find(child => child.children[0]?.text === '查看活动与调整偏好');
    assert.ok(latest >= 0);
    const recentText = home.children[latest + 1].text;
    const historyText = history.children[1].children.at(-1).text;
    assert.equal(posts.length, 0);
    await buttons['看视频']();
    await buttons['播放这一份']();
    assert.deepEqual(posts, [
        {path: 'home/actions', method: 'POST', data: {activity: 'video', source: file.id}},
        {path: 'home/actions', method: 'POST', data: {activity: 'video', action: 'start', source: file.id}}
    ]);
    return {recentText, historyText, toasts};
}

test('recent activity, history and both toasts share the same warning without retries', async t => {
    const message = messages.post_play_observe;
    assert.deepEqual(await render(t, {...blocked, playback_stage: 'post_play_observe'}), {
        recentText: message, historyText: message, toasts: [[message, 'error'], [message, 'error']]
    });
});

test('legacy records with no summary keep all four original fallbacks', async t => {
    assert.deepEqual(await render(t, {...blocked, summary: ''}), {
        recentText: '正在执行…', historyText: '处理中…',
        toasts: [['待协助', 'error'], ['请核对最近一次活动。', 'error']]
    });
});
