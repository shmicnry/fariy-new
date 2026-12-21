const {test} = require('node:test');
const assert = require('node:assert/strict');

class Node extends EventTarget {
    constructor(tag, text = '') {
        super();
        this.tag = tag;
        this.textContent = text;
        this.children = [];
        this.isConnected = true;
        this.classList = {add() {}};
    }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    setAttribute(name, value) { this[name] = String(value); }
    get all() { return [this, ...this.children.flatMap(n => n.all)]; }
    get text() { return this.all.filter(n => !n.hidden).map(n => n.textContent).join(' '); }
    button(label) { return this.all.find(n => n.tag === 'button' && n.textContent === label && !n.hidden); }
}

const active = {enabled: true, paused: false, revision: 4, running: true, stage: 'observing',
    summary: '正在核对目标窗口，已核对 1/3 个页面', completed: 1, total: 3};
const paused = {...active, paused: true, running: false, revision: 5, summary: '你已接管 Mac。'};
const idle = {...active, running: false, revision: 6, summary: '等待新指令', completed: 0, total: 0};
const settle = () => new Promise(resolve => setImmediate(resolve));

async function setup(t, initial = active, hidden = false) {
    const {homePanel} = await import('../apps/web/home.js');
    const option = globalThis.Option;
    globalThis.Option = Node;
    const lifetime = new AbortController();
    t.after(() => {
        lifetime.abort();
        if (option) globalThis.Option = option;
        else delete globalThis.Option;
    });
    const home = new Node('section'), doc = new EventTarget(), view = new EventTarget();
    const timers = new Set(), calls = [], fields = {};
    let observe, refreshes = 0;
    home.hidden = hidden;
    home.ownerDocument = doc;
    doc.defaultView = view;
    view.setTimeout = fn => { timers.add(fn); return fn; };
    view.clearTimeout = fn => timers.delete(fn);
    view.MutationObserver = class {
        constructor(fn) { this.fn = fn; }
        observe(node) { assert.equal(node, home); observe = this.fn; }
        disconnect() { observe = null; }
    };
    await homePanel({
        panel: () => home, viewSignal: lifetime.signal,
        el: (tag, text) => new Node(tag, text),
        button: (text, click) => Object.assign(new Node('button', text), {click}),
        controlLabel(label, input, area) { fields[label] = input; area.append(input); },
        refresh: () => refreshes++,
        api(path, method = 'GET', body, signal) {
            if (path === 'home/status') return {
                same_machine: true, environment: {}, recent: [], desktop: initial,
                preferences: {enabled: true, activities: [], interests: {}}
            };
            if (path === 'initiative/preferences') return {};
            if (path === 'home/spaces/life') return null;
            return new Promise((resolve, reject) => calls.push({path, method, body, signal, resolve, reject}));
        },
    }, {});
    return {
        home, calls, fields, lifetime, timers, refreshes: () => refreshes,
        tick() {
            assert.equal(timers.size, 1);
            const [fn] = timers;
            timers.delete(fn);
            fn();
        },
        hide(hidden) { home.hidden = hidden; observe?.(); },
        background(hidden) { doc.hidden = hidden; doc.dispatchEvent(new Event('visibilitychange')); },
    };
}

test('Mac takeover interrupts a pending read, preserves edits and never replays an action', async t => {
    const {home, calls, fields, tick, refreshes} = await setup(t);
    assert.match(home.text, /Mac 桌面/);
    assert.match(home.text, /正在核对目标窗口，已核对 1\/3 个页面/);
    const progress = home.all.find(node => node.tag === 'progress');
    assert.equal(progress.max, 3);
    assert.equal(progress.value, 1);
    const field = fields['最短间隔（分钟）'];
    field.value = '57';
    tick();
    assert.equal(calls[0].path, 'home/desktop');
    const take = home.button('我来接管');
    const submit = take.click();
    take.click();
    assert.equal(calls[0].signal.aborted, true);
    assert.equal(calls.length, 2);
    calls[1].resolve(paused);
    await submit;
    calls[0].resolve({...active, summary: '迟到的结果'});
    await settle();
    assert.doesNotMatch(home.text, /迟到的结果/);
    assert.match(home.text, /由你接管/);
    assert.ok(progress.hidden);
    assert.match(home.text, /不会.*(重做|重放|继续|重新执行)/);
    const resume = home.button('解除接管').click();
    calls[2].resolve(idle);
    await resume;
    assert.deepEqual(calls.map(({path, method, body}) => [path, method, body]), [
        ['home/desktop', 'GET', undefined],
        ['home/desktop/pause', 'POST', {revision: 4}],
        ['home/desktop/resume', 'POST', {revision: 5}],
    ]);
    assert.ok(home.button('我来接管'));
    assert.equal(field.value, '57');
    assert.ok(home.all.includes(field));
    assert.equal(refreshes(), 0);
});

test('only the visible home polls and late results cannot update a hidden or disposed panel', async t => {
    const {home, tick, calls, timers, hide, background, lifetime} = await setup(t);
    tick();
    hide(true);
    assert.ok(calls[0].signal.aborted);
    calls[0].resolve(paused);
    await settle();
    assert.doesNotMatch(home.text, /由你接管/);
    assert.equal(timers.size, 0);
    background(true);
    hide(false);
    assert.equal(calls.length, 1);
    background(false);
    calls[1].resolve({...active, completed: 2});
    await settle();
    assert.equal(home.all.find(node => node.tag === 'progress').value, 2);
    tick();
    lifetime.abort();
    assert.ok(calls[2].signal.aborted);
    calls[2].resolve(paused);
    await settle();
    background(false);
    hide(false);
    assert.doesNotMatch(home.text, /由你接管/);
    assert.equal(calls.length, 3);
    assert.equal(timers.size, 0);
});

test('revision conflict reads current state without retrying the write', async t => {
    const {home, calls} = await setup(t, paused);
    home.button('解除接管').click();
    calls[0].reject(Error('409 private detail'));
    await settle();
    assert.equal(calls[1].path, 'home/desktop');
    calls[1].resolve({...paused, revision: 8});
    await settle();
    assert.doesNotMatch(home.text, /private detail/);
    assert.match(home.text, /状态已变更/);
    assert.equal(calls.length, 2);
    const submit = home.button('解除接管').click();
    assert.deepEqual(calls[2].body, {revision: 8});
    calls[2].resolve(idle);
    await submit;
});

test('an old backend without desktop status keeps home settings usable', async t => {
    const {home, calls, timers} = await setup(t, null);
    assert.equal(timers.size, 0);
    assert.equal(calls.length, 0);
    assert.equal(home.button('我来接管'), undefined);
    assert.ok(home.button('保存居家设置'));
});

test('a malformed revision never prevents editing the home settings or enables a blind takeover', async t => {
    const {home, calls} = await setup(t, {...active, revision: '4'});
    assert.ok(home.button('保存居家设置'));
    assert.equal(home.button('我来接管'), undefined);
    assert.equal(calls.length, 0);
});

test('a failed read does not block takeover and late writes cannot update a disposed panel', async t => {
    const {home, calls, tick, timers, lifetime} = await setup(t);
    tick();
    calls[0].reject(Error('network'));
    await settle();
    const submit = home.button('我来接管').click();
    assert.equal(calls[1].path, 'home/desktop/pause');
    lifetime.abort();
    calls[1].resolve(paused);
    await submit;
    assert.doesNotMatch(home.text, /由你接管/);
    assert.equal(timers.size, 0);
});

test('takeover remains available when home desktop activities are off', async t => {
    const {home, calls, hide, timers} = await setup(t, {...idle, enabled: false});
    assert.match(home.text, /居家桌面.*未启用/);
    const submit = home.button('我来接管').click();
    hide(true);
    calls[0].resolve({...paused, revision: 7});
    await submit;
    assert.doesNotMatch(home.text, /由你接管/);
    assert.equal(timers.size, 0);
    hide(false);
    assert.equal(calls[1].path, 'home/desktop');
    calls[1].resolve({...paused, revision: 7});
    await settle();
    assert.ok(home.button('解除接管'));
});

test('losing owner access stops polling until a new view is created', async t => {
    const {home, calls, tick, timers, hide} = await setup(t);
    tick();
    calls[0].reject(Error('403 private detail'));
    await settle();
    assert.match(home.text, /登录/);
    assert.doesNotMatch(home.text, /private detail/);
    hide(true);
    hide(false);
    assert.equal(calls.length, 1);
    assert.equal(timers.size, 0);
});

const plan = {status: 'running', completed: 1, steps: ['打开计算器', '打开预览', '核对预览窗口']};
const vision = {summary: '检测到作品画面', samples: 3, stable: true};
const stepList = home => home.all.find(node => node.tag === 'ol' && !node.hidden);
const currentStep = home => home.all.find(node => node['aria-current'] === 'step');

test('desktop progress shows ordered steps and a separate sampled observation without replaying actions', async t => {
    const snapshot = {...active, plan, vision};
    const {home, calls, tick, refreshes} = await setup(t, snapshot);
    assert.match(home.text, /操作计划 · 执行中 · 已完成 1\/3 步/);
    const list = stepList(home);
    assert.ok(list['aria-label']);
    assert.deepEqual(list.children.map(n => n.textContent), ['已完成 · 打开计算器', '执行中 · 打开预览', '核对预览窗口']);
    assert.equal(currentStep(home), list.children[1]);
    assert.ok(home.all.some(n => n.role === 'status' && n.textContent.includes('操作计划')));
    assert.ok(home.all.some(n => n.role === 'status' && /采样 3 次.*已确认.*检测到作品画面/.test(n.textContent)));
    assert.match(home.text, /在 Mac 上先打开计算器，再打开预览/);
    assert.match(home.text, /在 Mac 上观察抖音画面/);
    assert.match(home.text, /求助与授权.*批准/);
    assert.doesNotMatch(home.text, /直播|实时视频/);
    const item = currentStep(home);
    tick();
    calls[0].resolve(structuredClone(snapshot));
    await settle();
    assert.equal(currentStep(home), item, 'an unchanged read should preserve the list');
    tick();
    calls[1].resolve({...active, plan: {...plan, completed: 2}, vision: {...vision, samples: 1, stable: false}});
    await settle();
    assert.equal(currentStep(home), stepList(home).children[2]);
    assert.match(home.text, /采样 1 次.*尚未确认/);
    assert.doesNotMatch(home.text, /采样 3 次/);
    assert.ok(calls.every(call => call.method === 'GET'));
    assert.equal(refreshes(), 0);
});

test('plan states remain distinct and only a running plan has a current step', async t => {
    const {home, calls, tick} = await setup(t, idle);
    assert.equal(stepList(home), undefined);
    for (const [status, label] of Object.entries({
        awaiting_approval: '待批准', queued: '排队中', paused: '已暂停', cancelled: '已取消',
        blocked: '待协助', unknown: '结果待核实', failed: '执行失败', completed: '已完成',
    })) {
        tick();
        const completed = status === 'completed' ? 3 : 0;
        calls.at(-1).resolve({...idle, plan: {...plan, status, completed}});
        await settle();
        assert.ok(home.text.includes('操作计划 · ' + label + ' · 已完成 ' + completed + '/3 步'), status);
        assert.equal(currentStep(home), undefined);
        assert.doesNotMatch(home.text, /采样 \d 次/);
    }
    tick();
    calls.at(-1).resolve({...idle, paused: true, plan});
    await settle();
    assert.equal(currentStep(home), undefined);
    assert.doesNotMatch(home.text, /执行中/);
    assert.ok(home.button('解除接管'));
    const release = home.button('解除接管').click();
    calls.at(-1).resolve({...active, revision: 7, stage: 'stopping', plan});
    await release;
    assert.match(home.text, /操作计划 · 正在停止/);
    assert.equal(currentStep(home), undefined);
    assert.ok(home.all.find(node => node.tag === 'progress').hidden);
});

test('malformed or missing plan and vision clear independently, and all text stays literal', async t => {
    const literal = '<img src=x onerror=alert(1)>';
    const {home, tick, calls} = await setup(t, {...active, plan: {...plan, steps: [literal, '下一步']},
        vision: {...vision, summary: literal}});
    assert.ok(stepList(home).children[0].textContent.includes(literal));
    assert.ok(home.all.some(n => n.role === 'status' && n.textContent.includes(literal)));
    assert.ok(!home.all.some(n => n.tag === 'img' || n.innerHTML));
    for (const bad of [{steps: []}, {steps: Array(9).fill('打开预览')}, {steps: [{}]},
        {completed: -1}, {completed: 4}, {status: '__proto__'}, {status: 'completed', completed: 0}]) {
        tick();
        calls.at(-1).resolve({...active, plan: {...plan, ...bad}, vision});
        await settle();
        assert.equal(stepList(home), undefined);
        assert.match(home.text, /检测到作品画面/);
    }
    for (const bad of [{samples: 0}, {samples: 4}, {summary: {}}, {stable: 'true'}]) {
        tick();
        calls.at(-1).resolve({...active, plan, vision: {...vision, ...bad}});
        await settle();
        assert.ok(stepList(home));
        assert.doesNotMatch(home.text, /采样 \d 次|检测到作品画面/);
    }
    tick();
    calls.at(-1).resolve({...idle, plan: null, vision: null});
    await settle();
    assert.equal(stepList(home), undefined);
    assert.doesNotMatch(home.text, /操作计划 ·|核对预览窗口|检测到作品画面/);
    assert.ok(home.button('我来接管'));
});

test('hidden, unreachable and unauthorized panels discard stale plan and observation data', async t => {
    const snapshot = {...active, plan, vision};
    const {home, calls, tick, hide, timers} = await setup(t, snapshot);
    const cleared = () => {
        assert.doesNotMatch(home.all.map(n => n.textContent).join(' '), /核对预览窗口|检测到作品画面/);
        assert.equal(currentStep(home), undefined);
    };
    assert.ok(currentStep(home));
    hide(true);
    cleared();
    hide(false);
    calls[0].resolve(snapshot);
    await settle();
    assert.ok(currentStep(home));
    tick();
    calls[1].reject(Error('network'));
    await settle();
    cleared();
    assert.ok(home.button('我来接管'));
    tick();
    calls[2].resolve(snapshot);
    await settle();
    assert.ok(currentStep(home));
    tick();
    calls[3].reject(Error('401 owner'));
    await settle();
    cleared();
    assert.equal(timers.size, 0);
});

test('a hidden panel waits for a fresh observation and disposal clears it without another read', async t => {
    const snapshot = {...active, plan, vision};
    const {home, calls, hide, timers, lifetime} = await setup(t, snapshot, true);
    assert.equal(stepList(home), undefined);
    assert.equal(timers.size, 0);
    hide(false);
    assert.doesNotMatch(home.text, /检测到作品画面/);
    calls[0].resolve(snapshot);
    await settle();
    assert.ok(currentStep(home));
    lifetime.abort();
    assert.doesNotMatch(home.text, /检测到作品画面|核对预览窗口/);
    assert.equal(stepList(home), undefined);
    assert.equal(timers.size, 0);
    assert.equal(calls.length, 1);
});

test('eight verified steps can be rendered together', async t => {
    const steps=Array.from({length:8},(_,i)=>'步骤 '+i);
    const {home}=await setup(t,{...active,plan:{steps,status:'running',completed:5}});
    assert.equal(stepList(home)?.children.length,8);
    assert.equal(currentStep(home),stepList(home).children[5]);
});

test('dispatch is not proof that the first window action was issued', async t => {
    const {home, calls, tick} = await setup(t, {...idle, stage:'dispatching', plan:{...plan, completed:0}});
    assert.match(home.text, /Mac 桌面 · 准备启动/);
    assert.match(home.text, /操作计划 · 准备启动/);
    assert.equal(currentStep(home), undefined);
    tick();
    calls.at(-1).resolve({...active, revision:7, plan:{...plan,completed:0}});
    await settle();
    assert.match(home.text,/Mac 桌面 · 正在操作/);
    assert.ok(currentStep(home));
});

test('window checks belong only to the current fully verified plan and clear on stale reads', async t => {
    const evidence = {source: 'window_verification', checks: 4, rereads: 1, switches: 2, documents: 1};
    const done = {...idle, stage: 'idle', plan: {...plan, status: 'completed', completed: plan.steps.length}, evidence};
    const {home, calls, tick, hide} = await setup(t, done);
    const clear = () => assert.doesNotMatch(home.all.map(n => n.textContent).join(' '), /窗口核验|重新读取成功/);
    const refresh = async patch => {
        tick();
        calls.at(-1).resolve({...done, ...patch});
        await settle();
    };
    assert.match(home.text, /窗口核验 4 次 · 切换窗口 2 次 · 文档副本 1 份/);
    assert.match(home.text, /重新读取成功 1 次，未重复执行操作/);
    for (const patch of [{source: 'simulated'}, {checks: 0}, {checks: 33}, {checks: true}, {rereads: 5},
        {rereads: -1}, {documents: 5}, {documents: '1'}, {switches: 13}, {switches: 1.2}, {checks: undefined}]) {
        await refresh({evidence: {...evidence, ...patch}});
        clear();
        assert.ok(stepList(home));
    }
    for (const patch of [{plan: null}, {plan}, {plan: {...done.plan, completed: 0}}, {stage: 'dispatching'},
        {paused: true}, {running: true}, {enabled: false}, {evidence: null}]) {
        await refresh(patch);
        clear();
    }
    await refresh({evidence: {...evidence, rereads: 0}});
    assert.match(home.text, /窗口核验 4 次/);
    assert.doesNotMatch(home.text, /重新读取成功/);
    await refresh({revision: done.revision - 1});
    clear();
    await refresh({});
    hide(true);
    clear();
});
