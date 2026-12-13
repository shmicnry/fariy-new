const {test} = require('node:test');
const assert = require('node:assert/strict');

class Element extends EventTarget {
    constructor(text = '') {
        super();
        this.textContent = text;
        this.items = [];
    }
    append(...items) { this.items.push(...items); }
    replaceChildren(...items) { this.items = items; }
    setAttribute() {}
    get content() { return [this.textContent, ...this.items.map(i => i.content)].join(' '); }
    get controls() { return [this, ...this.items.flatMap(i => i.controls)]; }
    contains(node) { return this.controls.includes(node); }
    find(name) { return this.controls.find(e => e.name === name); }
}

const at = '2027-01-01T00:00:00+00:00';
function task(id, fields = {}) {
    return {
        id, space: 'work', due_at: at, revision: 4, checkpoint: 1, attempts: 1,
        status: 'paused', kind: 'learn', actions: ['resume', 'cancel'],
        next_step: '核对已摘录的片段。', ...fields,
    };
}

function snapshot(tasks, fields = {}) {
    return {
        space: 'work', as_of: at,
        selection: ['none', 'single'][tasks.length] || 'choose',
        worker: {status: 'stale', age_seconds: 130, heartbeat_at: at, advice: '请检查后端 Mac。'},
        backlog: {open: tasks.length, due: 1, carried: 1, expired: 0, attention: 0, paused: 1, awaiting_approval: 0},
        history: {days: 45, completed: 32, cancelled: 2, recovered: 1, incidents: 2},
        tasks, recent: [], next_offset: null, ...fields,
    };
}

async function mount(reply, {doc, open = true, home, viewSignal} = {}) {
    const {continuityPanel} = await import('../apps/web/home_continuity.js');
    const area = new Element(), calls = [];
    Object.assign(area, {ownerDocument: doc, isConnected: true, open});
    area.closest = selector => selector === '.home-panel' ? home : null;
    const button = (name, onclick) => Object.assign(new Element(name), {name, onclick});
    const ctx = {
        space: 'work', state: {knowledge: []}, section: () => area, note: text => new Element(text),
        bar: (...items) => { const box = new Element(); box.append(...items); return box; },
        select: (group, name, labels) => {
            const picker = Object.assign(new Element(), {name, value: '', labels});
            group.append(picker);
            return picker;
        },
        ui: {
            el: (_, text) => new Element(text), button, viewSignal,
            confirmButton: (name, title, msg, run) => button(name, run),
            api: async (path, method = 'GET', body, signal) => {
                calls.push({path, method, body});
                return reply(method, calls.length, signal);
            },
        },
    };
    await continuityPanel(ctx);
    return {area, calls, posts: () => calls.filter(c => c.method === 'POST')};
}

const settle = () => new Promise(resolve => setImmediate(resolve));
function clock() {
    const view = new EventTarget(), doc = new EventTarget(), jobs = new Map();
    doc.defaultView = view;
    doc.querySelector = () => doc.dialog;
    view.setTimeout = (fn, ms) => {
        assert.equal(ms, 30000);
        const key = Symbol();
        jobs.set(key, fn);
        return key;
    };
    view.clearTimeout = key => jobs.delete(key);
    return {doc, jobs, async tick() {
        assert.equal(jobs.size, 1);
        const [[key, fn]] = jobs;
        jobs.delete(key);
        fn();
        await settle();
    }};
}

test('only visible expanded panels read on a timer and stale reads cannot reopen controls', async () => {
    const {doc, jobs, tick} = clock();
    let complete, slowSignal;
    const {area, calls, posts} = await mount((_, n, signal) => {
        if (n === 2) {
            slowSignal = signal;
            return new Promise(resolve => { complete = resolve; });
        }
        if (n === 4) throw Error('401 "expired"');
        return snapshot(n === 1 ? [task('old')] : []);
    }, {doc, open: false});
    assert.equal(calls.length, 0);
    area.open = true;
    area.dispatchEvent(new Event('toggle'));
    await settle();
    await tick();
    assert.equal(jobs.size, 0);
    doc.hidden = true;
    doc.dispatchEvent(new Event('visibilitychange'));
    assert.equal(slowSignal.aborted, true);
    assert.equal(jobs.size, 0);
    doc.hidden = false;
    doc.dispatchEvent(new Event('visibilitychange'));
    await settle();
    complete(snapshot([task('stale')]));
    await settle();
    assert.equal(area.find('继续此任务'), undefined);
    await tick();
    assert.equal(calls.length, 4);
    assert.equal(jobs.size, 0);
    area.dispatchEvent(new Event('toggle'));
    assert.equal(calls.length, 4);
    assert.equal(posts().length, 0);
});

test('automatic reads preserve the selected task and page, and defer to focus and dialogs', async () => {
    const {doc, tick, jobs} = clock();
    const {area, calls, posts} = await mount((_, n) => snapshot(
        [task('a'), task('b', {checkpoint: n})], {next_offset: n === 1 ? 25 : null}
    ), {doc});
    await area.find('查看下一批任务').onclick();
    const picker = area.find('选择接力任务');
    picker.value = 'b';
    picker.dispatchEvent(new Event('change'));
    doc.activeElement = picker;
    await tick();
    assert.equal(area.find('选择接力任务'), picker);
    doc.activeElement = null;
    doc.dialog = true;
    await tick();
    assert.equal(calls.length, 2);
    doc.dialog = false;
    await tick();
    assert.match(calls.at(-1).path, /space=work&offset=25$/);
    assert.equal(area.find('选择接力任务').value, 'b');
    assert.match(area.content, /检查点 3/);
    area.open = false;
    area.dispatchEvent(new Event('toggle'));
    assert.equal(jobs.size, 0);
    assert.equal(posts().length, 0);
});

test('switching Mac sections cancels handoff reads, returning refreshes once without replaying', async () => {
    const {doc, jobs, tick} = clock();
    const lifetime = new AbortController();
    const home = new Element();
    doc.defaultView.MutationObserver = class {
        constructor(callback) { this.callback = callback; }
        observe(node) { node.addEventListener('mutation', this.callback); }
        disconnect() { home.removeEventListener('mutation', this.callback); }
    };
    const hide = hidden => {
        home.hidden = hidden;
        home.dispatchEvent(new Event('mutation'));
    };
    let complete, signal;
    const {area, calls, posts} = await mount((_, n, request) => {
        if (n !== 2) return snapshot([task('visible', {checkpoint: n})]);
        signal = request;
        return new Promise(resolve => { complete = resolve; });
    }, {doc, home, viewSignal: lifetime.signal});
    await tick();
    hide(true);
    assert.equal(signal.aborted, true);
    complete(snapshot([task('obsolete', {checkpoint: 99})]));
    await settle();
    assert.equal(jobs.size, 0);
    assert.doesNotMatch(area.content, /检查点 99/);
    hide(false);
    await settle();
    assert.equal(calls.length, 3);
    assert.match(area.content, /检查点 3/);
    hide(true);
    assert.equal(jobs.size, 0);
    lifetime.abort();
    hide(false);
    assert.equal(area.find('继续此任务'), undefined);
    assert.equal(calls.length, 3);
    assert.equal(posts().length, 0);
});

test('disposing a view cancels in-flight handoff reads without waiting for a hash change', async () => {
    const {doc, jobs, tick} = clock();
    const lifetime = new AbortController();
    let complete, signal;
    const {area, calls} = await mount((_, n, request) => {
        if (n === 1) return snapshot([task('old')]);
        signal = request;
        return new Promise(resolve => { complete = resolve; });
    }, {doc, viewSignal: lifetime.signal});
    await tick();
    lifetime.abort();
    assert.equal(signal.aborted, true);
    complete(snapshot([task('obsolete')]));
    await settle();
    doc.dispatchEvent(new Event('visibilitychange'));
    assert.equal(calls.length, 2);
    assert.equal(jobs.size, 0);
    assert.equal(area.find('继续此任务'), undefined);
});

test('a pending post supersedes a late background read, leaving the route stops polling', async () => {
    const {doc, jobs, tick} = clock();
    let read, write;
    const {area, posts, calls} = await mount((method, n) => {
        if (method === 'POST') return new Promise(resolve => { write = resolve; });
        if (n === 2) return new Promise(resolve => { read = resolve; });
        return snapshot(n === 1 ? [task('a')] : []);
    }, {doc});
    await tick();
    const pending = area.find('继续此任务').onclick();
    read(snapshot([task('stale')]));
    await settle();
    assert.equal(jobs.size, 0);
    assert.equal(area.find('继续此任务'), undefined);
    write(task('a', {status: 'queued'}));
    await pending;
    assert.equal(posts().length, 1);
    assert.equal(calls.length, 4);
    area.isConnected = false;
    await tick();
    assert.equal(jobs.size, 0);
    assert.equal(calls.length, 4);
});

test('a confirmation opened mid-read keeps its original version and navigation cancels further reads', async () => {
    const {doc, jobs, tick} = clock();
    let reply, signal;
    const {area, posts} = await mount((_, n, token) => {
        if (n === 1) return snapshot([task('before')]);
        signal = token;
        return new Promise(resolve => { reply = resolve; });
    }, {doc});
    const cancel = area.find('取消此任务');
    await tick();
    doc.dialog = true;
    reply(snapshot([task('obsolete')]));
    await settle();
    assert.equal(area.find('取消此任务'), cancel);
    doc.dialog = false;
    await tick();
    doc.defaultView.dispatchEvent(new Event('hashchange'));
    assert.equal(signal.aborted, true);
    reply(snapshot([task('obsolete')]));
    await settle();
    assert.equal(area.find('取消此任务'), undefined);
    await cancel.onclick();
    assert.equal(posts().length, 0);
    assert.equal(jobs.size, 0);
});

test('single handoff issues one conditional resume and reloads the shared checkpoint', async () => {
    const initial = task('first');
    const {area, calls, posts} = await mount((method, n) => n === 1 ? snapshot([initial]) :
        method === 'POST' ? {...initial, status: 'queued'} : snapshot([]));
    assert.match(area.content, /请检查后端 Mac/);
    assert.match(area.content, /检查点 1/);
    assert.match(area.content, /45 天/);
    const resume = area.find('继续此任务');
    await Promise.all([resume.onclick(), resume.onclick()]);
    assert.deepEqual(posts(), [{
        path: 'home/continuity/first/resume', method: 'POST', body: {space: 'work', revision: 4}
    }]);
    assert.ok(calls.at(-1).path.startsWith('home/continuity?space=work'));
    assert.equal(area.find('继续此任务'), undefined);
});

test('selection is mandatory when several shareable tasks exist, with no implicit approval', async () => {
    const tasks = [
        task('pending', {status: 'awaiting_approval', actions: ['recheck', 'cancel'], next_step: '请在任务与续办批准。'}),
        task('unknown', {status: 'unknown', actions: ['recheck'], next_step: '仅核对回执。'})
    ];
    const {area, posts} = await mount(() => snapshot(tasks));
    const selection = area.find('选择接力任务');
    assert.equal(selection.value, '');
    assert.equal(area.find('只核对回执'), undefined);
    for (const row of tasks) {
        selection.value = row.id;
        selection.dispatchEvent(new Event('change'));
        assert.match(area.content, new RegExp(row.next_step));
        assert.equal(area.find('继续此任务'), undefined);
        assert.equal(area.find('批准任务'), undefined);
    }
    await area.find('只核对回执').onclick();
    assert.equal(posts()[0].path, 'home/continuity/unknown/recheck');
});

test('after a connection loss, there is no cached action or automatic retry', async () => {
    const {area, posts} = await mount((method, n) => {
        if (n === 1) return snapshot([task('offline')]);
        throw Error('untrusted response');
    });
    await area.find('继续此任务').onclick();
    assert.match(area.content, /刷新/);
    assert.doesNotMatch(area.content, /untrusted response/);
    assert.equal(area.find('继续此任务'), undefined);
    await area.find('刷新接力状态').onclick();
    assert.equal(posts().length, 1);
});

test('mismatched space or incomplete service response exposes no actions', async () => {
    for (const data of [{}, snapshot([task('other')], {space: 'life'}), snapshot([task('x', {space: 'life'})])]) {
        const {area, calls} = await mount(() => data);
        assert.equal(area.find('继续此任务'), undefined);
        assert.equal(calls.length, 1);
    }
});

test('out-of-order refresh cannot restore controls from an older snapshot', async () => {
    let done;
    const pending = new Promise(resolve => { done = resolve; });
    const {area, posts} = await mount((_, n) => n === 2 ? pending : snapshot([]));
    const refresh = area.find('刷新接力状态');
    const older = refresh.onclick();
    await refresh.onclick();
    done(snapshot([task('obsolete')]));
    await older;
    assert.equal(area.find('继续此任务'), undefined);
    assert.equal(posts().length, 0);
});

test('a partial or stale action list cannot bypass approval or an expired running lease', async () => {
    for (const record of [
        task('pending', {status: 'awaiting_approval'}),
        task('unknown', {status: 'unknown'}),
        task('expired', {status: 'running', expired: true, actions: ['pause']})
    ]) {
        const {area} = await mount(() => snapshot([record]));
        assert.equal(area.find('继续此任务'), undefined);
        assert.equal(area.find('暂停交接'), undefined);
    }
});

test('conflict on another device does not post the same action again', async () => {
    const {area, posts} = await mount(method => {
        if (method === 'POST') throw Error('409 "revision_conflict"');
        return snapshot([task('owner')]);
    });
    const resume = area.find('继续此任务');
    await resume.onclick();
    assert.match(area.content, /另一台设备/);
    await resume.onclick();
    assert.equal(posts().length, 1);
});

test('family backoff is separate from the main heartbeat and shows recovery time', async () => {
    const states = [
        {status: 'backoff', failures: 3, retry_at: at, failed_at: at},
        {status: 'recovered', failures: 0, recovered_at: at}
    ];
    const {area, posts} = await mount(() => snapshot([], {
        worker: {status: 'running', heartbeat_at: at}, home_cycle: states.shift()
    }));
    assert.match(area.content, /后台服务 · 运行中/);
    assert.match(area.content, /家庭活动.*连续失败 3 次/);
    assert.match(area.content, /下次检查/);
    await area.find('刷新接力状态').onclick();
    assert.match(area.content, /家庭活动.*已恢复/);
    assert.doesNotMatch(area.content, /连续失败/);
    assert.equal(posts().length, 0);
});

test('a stalled home check overrides historical recovery and clears on a fresh heartbeat', async () => {
    const {area, posts} = await mount((_, n) => snapshot([], {
        worker: {status: 'running', heartbeat_at: at, home_stalled_seconds: n === 1 ? 361 : undefined},
        home_cycle: {status: 'recovered', failures: 0, recovered_at: at}
    }));
    assert.match(area.content, /后台服务 · 运行中/);
    assert.match(area.content, /家庭活动.*超时.*6 分钟/);
    assert.match(area.content, /不要重复提交/);
    assert.doesNotMatch(area.content, /已恢复/);
    await area.find('刷新接力状态').onclick();
    assert.doesNotMatch(area.content, /超时/);
    assert.equal(posts().length, 0);
});
