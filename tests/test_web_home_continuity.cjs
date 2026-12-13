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

async function mount(reply) {
    const {continuityPanel} = await import('../apps/web/home_continuity.js');
    const area = new Element(), calls = [];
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
            el: (_, text) => new Element(text), button,
            confirmButton: (name, title, msg, run) => button(name, run),
            api: async (path, method = 'GET', body) => {
                calls.push({path, method, body});
                return reply(method, calls.length);
            },
        },
    };
    await continuityPanel(ctx);
    return {area, calls, posts: () => calls.filter(c => c.method === 'POST')};
}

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
