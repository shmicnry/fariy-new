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
const unverified = {
    ...blocked, status: 'completed', verification: 'playback_unverified',
    media: {state: 'unverified', reason: 'clock_stalled', input_receipt: 'button_pressed'}
};
const stationary = '已收到播放按钮回执，但播放时钟没有前进。请先核对播放器的画面和进度，避免重复按键。';

test('media diagnostics distinguish a button receipt, key event and observation only', async () => {
    const {activitySummary} = await import('../apps/web/home_media.js');
    assert.equal(activitySummary(unverified), stationary);
    for (const [reason, input_receipt, message] of [
        ['clock_jump', 'button_pressed', /播放进度.*跳变/],
        ['clock_stalled', 'input_posted_effect_unverified', /已发出播放控制按键.*时钟没有前进/],
        ['snapshot_unavailable', 'none', /未按键.*窗口/],
        ['clock_missing', 'none', /未按键.*时钟/],
        ['evidence_changed', 'none', /未按键.*预期不符/],
        ['control_unavailable', 'none', /未按键.*播放控件/],
    ]) {
        const media = {state: 'unverified', reason, input_receipt};
        const text = activitySummary({...unverified, media, activity: 'music'});
        assert.match(text, message);
        assert.doesNotMatch(text, /mock|private|已开始播放/);
    }
});

test('unverified media hints never override unrelated, invalid or legacy records', async () => {
    const {activitySummary} = await import('../apps/web/home_media.js');
    for (const change of [
        {status: 'cancelled'}, {activity: 'read'}, {action: 'open'}, {verification: 'unsafe_focus'},
        {media: undefined}, {media: {state: 'unverified'}}, {media: {...unverified.media, state: 'progress'}},
        {media: {...unverified.media, input_receipt: ['button_pressed']}},
        {media: {...unverified.media, reason: '__proto__'}},
        {media: {...unverified.media, reason: {toString() { throw Error('unexpected conversion'); }}}},
    ]) {
        assert.equal(activitySummary({...unverified, ...change}), blocked.summary);
    }
});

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
    reportValidity() { return true; }
    setAttribute(name, value) { this[name] = String(value); }
}

async function render(t, item, latestLabel = '待协助', desktop = false, contact = null) {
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
            same_machine: true, environment: {}, help: [], recent: [item], feedback: {},
            preferences: {enabled: true, desktop_enabled: true, interests: {}, activities: ['video']}
        },
        'initiative/preferences': contact ?? {},
        'home/spaces/life': {space: 'life', tools: [], grants: [], knowledge: [], sources: [file]},
        'home/study/life': {plan: null, ready: false},
        'home/gaps/life': {space: 'life', enabled: false, revision: 0, items: []},
        'home/media': {items: [file], players: {video: ['模拟播放器']}, recent: item.media ?
            [{...item.media, source: file.id, at: '2026-01-01', summary: item.summary}] : []},
        'home/tasks?space=life': {tasks: []},
        'home/growth/life': {lessons: [], skills: []}
    };
    const buttons = {}, posts = [], toasts = [];
    const home = await homePanel({
        panel: () => new Element(),
        refresh: async () => {},
        el: (_, text) => new Element(text),
        controlLabel(label, field, group) {
            field.label = label;
            group.append(field);
        },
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
    if (contact) return {buttons, posts, home};
    const latest = home.children.findIndex(child => child.text === '最近一次 · ' + latestLabel);
    const history = home.children.find(child => child.children[0]?.text === '查看活动与调整偏好');
    assert.ok(latest >= 0);
    const recentText = home.children[latest + 1].text;
    const historyText = history.children[1].children[2].text;
    if (item.media) {
        const review = home.children.find(child => child.children[0]?.text === '阅读与影音复盘');
        assert.equal(review.children.at(-1).children[2].text, recentText);
    }
    assert.equal(posts.length, 0);
    if (desktop) {
        const result = await buttons['执行一次']();
        assert.equal(posts.length, 1);
        assert.equal(result, false, 'suppress the generic completion toast after the action receipt');
        return toasts;
    }
    await buttons['看视频']();
    await buttons['播放这一份']();
    assert.deepEqual(posts, [
        {path: 'home/actions', method: 'POST', data: {activity: 'video', source: file.id}},
        {path: 'home/actions', method: 'POST', data: {activity: 'video', action: 'start', source: file.id}}
    ]);
    return {recentText, historyText, toasts};
}

test('sharing can be disabled independently without changing contact hours', async t => {
    const prefs = {enabled: true, quiet_start: '22:05', quiet_end: '08:15', share_experiences: true};
    const {buttons, posts, home} = await render(t, blocked, undefined, false, prefs);
    const group = home.children.find(e => e.children[0]?.text === '求助与安静时段');
    const mode = group.children.find(e => e.label === '联系频率');
    assert.equal(mode?.value, 'limited');
    assert.equal(mode.disabled, true, 'old servers do not accept contact_mode');
    const box = group.children.find(e => e.children[1]?.text === '分享自主活动中的发现')?.children[0];
    assert.equal(box?.checked, true);
    box.checked = false;
    await buttons['保存联系设置']();
    assert.deepEqual(posts, [{path: 'initiative/preferences', method: 'PATCH', data: {share_experiences: false}}]);
    assert.deepEqual({...prefs, ...posts[0].data}, {...prefs, share_experiences: false});
});

const contactPrefs = {
    enabled: true, share_experiences: true, quiet_start: '21:45', quiet_end: '09:30',
    daily_limit: 2, weekly_limit: 5, contact_mode: 'limited'
};

async function contactPanel(t, changes = {}) {
    const {buttons, posts, home} = await render(t, blocked, undefined, false, {...contactPrefs, ...changes});
    const group = home.children.find(e => e.children[0]?.text === '求助与安静时段');
    const mode = group.children.find(e => e.label === '联系频率');
    assert.ok(mode && !mode.disabled);
    return {
        mode, posts, save: buttons['保存联系设置'], group,
        explanation: () => group.children.map(e => e.textContent ?? e.text).join('')
    };
}

test('contact mode shows real limits, previews adaptive rules and saves only a deliberate change', async t => {
    const {mode, posts, save, explanation} = await contactPanel(t);
    assert.equal(mode.value, 'limited');
    assert.deepEqual(mode.children.map(e => e.value), ['limited', 'adaptive']);
    assert.match(explanation(), /每天最多 2 次.*每周最多 5 次/);
    assert.match(explanation(), /分享.*每天最多一次/);
    await save();
    assert.deepEqual(posts, []);
    mode.value = 'adaptive';
    mode.dispatchEvent(new Event('change'));
    assert.match(explanation(), /近期互动.*间隔/);
    assert.match(explanation(), /未回复.*普通话题/);
    assert.match(explanation(), /安静时段.*暂停/);
    assert.doesNotMatch(explanation(), /每天最多|每周最多/);
    assert.deepEqual(posts, []);
    await save();
    assert.deepEqual(posts, [{path: 'initiative/preferences', method: 'PATCH', data: {contact_mode: 'adaptive'}}]);
});

test('editing quiet hours and sharing leaves adaptive contact and all other settings untouched', async t => {
    const {mode, group, posts, save} = await contactPanel(t, {contact_mode: 'adaptive'});
    assert.equal(mode.value, 'adaptive');
    assert.equal(group.children.find(e => e.label === '安静模式'), undefined);
    group.children.find(e => e.label === '结束静默').value = '10:15';
    group.children.find(e => e.children[1]?.text === '分享自主活动中的发现').children[0].checked = false;
    await save();
    assert.deepEqual(posts, [{path: 'initiative/preferences', method: 'PATCH',
        data: {quiet_end: '10:15', share_experiences: false}}]);
});

test('quiet mode follows the server and previews late nights without changing contact frequency', async t => {
    const {mode, group, posts, save, explanation} = await contactPanel(t, {quiet_mode: 'fixed'});
    const quiet = group.children.find(e => e.label === '安静模式');
    assert.equal(quiet?.value, 'fixed');
    assert.deepEqual(quiet.children.map(e => e.value), ['adaptive', 'fixed', 'off']);
    assert.match(explanation(), /北京时间/);
    assert.doesNotMatch(explanation(), /熬夜/);
    quiet.value = 'adaptive';
    quiet.dispatchEvent(new Event('change'));
    assert.match(explanation(), /持续文字聊天.*熬夜/);
    assert.match(explanation(), /不触发锁屏推送或自动播放/);
    assert.match(explanation(), /晚安.*恢复安静/);
    assert.match(explanation(), /暂停.*连发/);
    assert.match(explanation(), /定时提醒/);
    assert.match(explanation(), /推送/);
    assert.equal(mode.value, 'limited');
    assert.deepEqual(posts, []);
    await save();
    assert.deepEqual(posts, [{path: 'initiative/preferences', method: 'PATCH', data: {quiet_mode: 'adaptive'}}]);
});

test('turning off quiet hours retains the saved hours and does not enable any contact', async t => {
    const {group, posts, save, explanation} = await contactPanel(t, {quiet_mode: 'adaptive', enabled: false});
    const quiet = group.children.find(e => e.label === '安静模式');
    assert.equal(quiet?.value, 'adaptive');
    const hours = group.children.filter(e => e.type === 'time');
    assert.equal(hours.length, 2);
    hours[0].value = '';
    hours[0].reportValidity = () => false;
    await save();
    assert.deepEqual(posts, []);
    quiet.value = 'off';
    quiet.dispatchEvent(new Event('change'));
    assert.ok(hours.every(hour => hour.disabled));
    assert.doesNotMatch(explanation(), /熬夜/);
    assert.match(explanation(), /夜间/);
    await save();
    assert.deepEqual(posts, [{path: 'initiative/preferences', method: 'PATCH', data: {quiet_mode: 'off'}}]);
});

test('restoring fixed hours reuses saved values and allows changing just one time', async t => {
    const {group, posts, save} = await contactPanel(t, {quiet_mode: 'off', contact_mode: 'adaptive'});
    const hours = group.children.filter(e => e.type === 'time');
    assert.ok(hours.every(hour => hour.disabled));
    const quiet = group.children.find(e => e.label === '安静模式');
    quiet.value = 'fixed';
    quiet.dispatchEvent(new Event('change'));
    assert.ok(hours.every(hour => !hour.disabled));
    assert.deepEqual(hours.map(hour => hour.value), ['21:45', '09:30']);
    hours[0].value = '23:10';
    await save();
    assert.deepEqual(posts, [{path: 'initiative/preferences', method: 'PATCH',
        data: {quiet_mode: 'fixed', quiet_start: '23:10'}}]);
});

test('an omitted sharing preference is not created by an unrelated mode change', async t => {
    const {mode, posts, save} = await contactPanel(t, {share_experiences: undefined});
    mode.value = 'adaptive';
    await save();
    assert.deepEqual(posts, [{path: 'initiative/preferences', method: 'PATCH', data: {contact_mode: 'adaptive'}}]);
});

test('zero quotas still stop adaptive contact, and returning to fixed limits does not enable contact', async t => {
    const {mode, posts, save, explanation} = await contactPanel(t, {
        contact_mode: 'adaptive', enabled: false, weekly_limit: 0
    });
    assert.match(explanation(), /上限.*0.*不会主动/);
    mode.value = 'limited';
    mode.dispatchEvent(new Event('change'));
    assert.match(explanation(), /每周最多 0 次/);
    await save();
    assert.deepEqual(posts, [{path: 'initiative/preferences', method: 'PATCH', data: {contact_mode: 'limited'}}]);
});

test('blocked desktop controls report only the real result of the single requested action', async t => {
    const item = {...blocked, action: 'open', summary: '播放器未能打开'};
    assert.deepEqual(await render(t, item, '待协助', true), [[item.summary, 'error']]);
});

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

test('a stationary video clock warns across both toasts, home and media history', async t => {
    assert.deepEqual(await render(t, unverified, '播放未核实'), {
        recentText: stationary, historyText: stationary, toasts: [[stationary, 'error'], [stationary, 'error']]
    });
});
