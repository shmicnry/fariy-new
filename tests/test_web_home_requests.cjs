const {test} = require('node:test');
const assert = require('node:assert/strict');

class Node extends EventTarget {
    constructor(tag, text = '') {
        super();
        this.tag = tag;
        this.textContent = text;
        this.children = [];
        this.isConnected = true;
    }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    setAttribute(k, v) { this[k] = String(v); }
    get all() { return [this, ...this.children.flatMap(n => n.all)]; }
    get text() { return this.all.map(n => n.textContent).join(' '); }
    button(label) { return this.all.find(n => n.tag === 'button' && n.textContent === label); }
}

const id = '1902aa12-627e-4347-a820-d5e0d4069c69';
const request = {
    id, revision: 4, category: 'permission', status: 'pending', title: '需要阅读权限',
    activity: 'read', message: '想继续阅读这本书。', detail: '只限书架。', created_at: '2026-12-14T09:00:00Z',
    actions: [{choice: 'allow_once', label: '仅这一次', confirm: true},
        {choice: 'snooze', label: '稍后', confirm: false}], options: [],
};
const turn = {reply: request.message, model_route: {provider: 'initiative', trigger: 'home_help', source_id: id}};
const snapshot = (item = request, grants = []) => ({
    items: [item], pending_count: Number(item.status === 'pending'), grants,
});
const grant = {id, revision: 5, title: '自动阅读', detail: '只读书架', created_at: request.created_at};

function setup(reply = () => snapshot()) {
    const calls = [], confirmations = [], notices = [], lifetime = new AbortController();
    const el = (tag, text) => new Node(tag, text);
    const button = (label, click) => Object.assign(el('button', label), {click});
    const ui = {
        view: el('div'), viewSignal: lifetime.signal, el, button, panel: title => el('section', title),
        confirmButton: (label, title, message, accept) =>
            button(label, () => confirmations.push({title, message, accept})),
        closeDialog() {}, showToast: text => notices.push(text),
        api: async (path, method = 'GET', body) => {
            calls.push({path, method, body});
            return structuredClone(await reply(path, method, body));
        },
    };
    return {ui, calls, confirmations, notices, lifetime, posts: () => calls.filter(c => c.method === 'POST')};
}

test('known app labels match the phone, retain full scope, and always require confirmation', async () => {
    const {requestInbox} = await import('../apps/web/home_requests.js');
    const ticket = {...request, title:'打开应用', detail:'玩游戏 · Chess',
        actions:[{...request.actions[0],confirm:false}]};
    const env = setup(() => snapshot(ticket, [{...grant,title:'打开应用',detail:'操作应用 · Calculator'}]));
    const inbox = requestInbox(env.ui, () => {});
    await inbox.read();
    assert.match(inbox.card(id).text, /打开国际象棋/);
    assert.match(inbox.card(id,true).text, /打开计算器/);
    await inbox.card(id).button('仅这一次').click();
    assert.equal(env.posts().length, 0);
    assert.match(env.confirmations[0].message, /打开国际象棋.*玩游戏 · Chess/);
    ticket.detail = '任意操作 · Chess';
    await inbox.read();
    assert.doesNotMatch(inbox.card(id).text, /打开国际象棋/);
});

test('a deadline ticks locally without disrupting controls, rereading or submitting', async t => {
    const {requestPanel} = await import('../apps/web/home_requests.js');
    let now = Date.parse('2026-12-14T08:00Z');
    t.mock.method(Date, 'now', () => now);
    const env = setup(() => snapshot({...request,expires_at:'2026-12-14T08:03Z'}));
    const doc = new EventTarget(), jobs = new Map();
    doc.defaultView = {
        setTimeout(fn, delay) { jobs.set(fn, delay); return fn; },
        clearTimeout(key) { jobs.delete(key); },
    };
    env.ui.view.ownerDocument = doc;
    const {panel} = await requestPanel(env.ui);
    assert.match(panel.text, /3 分钟/);
    const action = panel.button('仅这一次');
    const [next, delay] = [...jobs].sort((a,b) => a[1]-b[1])[0];
    assert.ok(delay >= 60000 && delay < 61000);
    now += delay;
    next();
    assert.match(panel.text, /2 分钟/);
    assert.equal(panel.button('仅这一次'), action);
    assert.equal(env.calls.length, 1);
    env.lifetime.abort();
    assert.equal(jobs.size, 0);
});

test('only visible assistant help deliveries match an owner request', async () => {
    const {helpId} = await import('../apps/web/home_requests.js');
    assert.equal(helpId(turn), id);
    assert.equal(helpId({...turn, help_id: id, model_route: {...turn.model_route, source_id: null}}), id);
    for (const other of [{...turn, role: 'user'}, {...turn, hidden_roles: ['assistant']}, {...turn, reply: ''},
        {...turn, model_route: {...turn.model_route, trigger: 'life_share'}},
        {...turn, model_route: {...turn.model_route, provider: 'model'}}]) assert.ok(!helpId(other));
});

test('a request requires its confirmation, submits only its revision and choice, then rereads the receipt', async () => {
    let data = snapshot();
    const env = setup((_, method) => {
        if (method === 'POST') data = snapshot({...request, revision: 5, status: 'resolved', actions: [], outcome: '已核实范围'});
        return method === 'GET' ? data : data.items[0];
    });
    const {requestInbox} = await import('../apps/web/home_requests.js');
    const inbox = requestInbox(env.ui, () => {});
    await inbox.read();
    const row = inbox.card(id);
    assert.match(row.text, /阅读/);
    assert.equal(inbox.card('missing'), null);
    assert.equal(row.button('始终允许'), undefined);
    row.button('仅这一次').click();
    assert.equal(env.posts().length, 0);
    assert.match(env.confirmations[0].message, /只限书架/);
    await env.confirmations[0].accept();
    assert.deepEqual(env.posts(), [{path:'home/requests/' + id + '/respond', method:'POST',
        body:{revision:4, choice:'allow_once'}}]);
    assert.match(inbox.card(id).text, /已核实范围/);
    assert.equal(inbox.card(id).button('仅这一次'), undefined);
});

test('answer options are literal text and scoped IDs with no credential, link or arbitrary choice UI', async () => {
    const env = setup(() => snapshot({...request, category:'account', message:'<img src=x>',
        options: [{id:'official', label:'去 Mac 操作'}],
        actions: [{choice:'select', label:'选择', confirm:false}, {choice:'password', label:'填写密码', confirm:false}]}));
    const {requestInbox} = await import('../apps/web/home_requests.js');
    const inbox = requestInbox(env.ui, () => {});
    await inbox.read();
    const card = inbox.card(id);
    assert.match(card.text, /<img src=x>/);
    assert.match(card.text, /验证码/);
    assert.equal(card.all.some(node => ['a','input','form','textarea','img'].includes(node.tag)), false);
    assert.equal(card.button('填写密码'), undefined);
    await card.button('去 Mac 操作').click();
    assert.deepEqual(env.posts()[0].body, {revision:4, choice:'select', option:'official'});
});

test('overlapping choices lock out repeats and conflicts reread without replay', async () => {
    let data = snapshot(), release;
    const wait = new Promise(resolve => { release = resolve; });
    const env = setup(async (_, method) => {
        if (method === 'GET') return data;
        await wait;
        data = snapshot({...request, revision:5, status:'rejected', actions:[]});
        throw Error('409 revision_conflict');
    });
    const {requestInbox} = await import('../apps/web/home_requests.js');
    const inbox = requestInbox(env.ui, () => {});
    await inbox.read();
    const row = inbox.card(id);
    const submitting = row.button('稍后').click();
    await row.button('稍后').click();
    release();
    await submitting;
    assert.equal(env.posts().length, 1);
    assert.match(inbox.card(id).text, /已拒绝/);
    assert.match(env.notices.join(''), /更新/);
});

test('expiry, replaced request revisions and disposed sessions cannot confirm an old dialog', async () => {
    const {requestInbox} = await import('../apps/web/home_requests.js');
    for (const mode of ['expired','replaced','disposed']) {
        let data = snapshot();
        const env = setup(() => data);
        const inbox = requestInbox(env.ui, () => {});
        await inbox.read();
        inbox.card(id).button('仅这一次').click();
        if (mode === 'disposed') env.lifetime.abort();
        else {
            data = snapshot({...request, revision:mode === 'replaced' ? 5 : 4,
                expires_at:mode === 'expired' ? '2000-01-01T00:00:00Z' : null});
            await inbox.read();
        }
        await env.confirmations[0].accept();
        assert.deepEqual(env.posts(), []);
    }
});

test('out-of-order reads do not restore superseded buttons', async () => {
    let finish;
    const first = new Promise(resolve => { finish = resolve; });
    let calls = 0;
    const env = setup(() => ++calls === 1 ? first : snapshot({...request,revision:5,status:'checking',actions:[]}));
    const {requestInbox} = await import('../apps/web/home_requests.js');
    const inbox = requestInbox(env.ui, () => {});
    const old = inbox.read();
    await inbox.read();
    finish(snapshot());
    await old;
    assert.equal(inbox.card(id).button('仅这一次'), undefined);
    assert.match(inbox.card(id).text, /核/);
});

test('request center filters, counts pending and revokes only the confirmed grant revision', async () => {
    const data = snapshot(request, [grant]);
    data.items.push({...request,id:'other',status:'snoozed',title:'等我处理',actions:[]});
    const env = setup((_, method) => {
        if (method === 'GET') return data;
        data.grants = [];
        return {ok:true};
    });
    const {requestPanel} = await import('../apps/web/home_requests.js');
    const {panel:area} = await requestPanel(env.ui);
    assert.match(area.text, /待处理.*1/);
    assert.doesNotMatch(area.text, /等我处理/);
    await area.button('稍后处理').click();
    assert.match(area.text, /等我处理/);
    assert.doesNotMatch(area.text, /需要阅读权限/);
    area.button('撤销授权').click();
    assert.equal(env.posts().length, 0);
    await env.confirmations[0].accept();
    assert.deepEqual(env.posts(), [{path:'home/grants/' + id + '/revoke',method:'POST',body:{revision:5}}]);
    assert.equal(area.button('撤销授权'), undefined);
});

test('old API shows read-only requests and transient failure never falls back to resolve', async () => {
    const {requestPanel} = await import('../apps/web/home_requests.js');
    for (const code of [404, 503]) {
        const env = setup(path => {
            if (path === 'home/status') return {help:[request]};
            throw Error(code + ' error');
        });
        const {panel:area} = await requestPanel(env.ui);
        if (code === 404) assert.match(area.text, /想继续阅读/);
        else assert.equal(env.calls.length, 1);
        assert.equal(area.button('已处理'), undefined);
        assert.equal(area.button('仅这一次'), undefined);
        assert.deepEqual(env.posts(), []);
    }
});

test('linked tasks and unavailable help snapshots cannot bypass the card via legacy approval', async () => {
    const {requestPanel} = await import('../apps/web/home_requests.js');
    const {taskPanel} = await import('../apps/web/home_task_ui.js');
    for (const mode of ['linked','offline','unlinked']) {
        const task = {id:'task-1', status:'awaiting_approval', approval:{activity:'read',action:'open'}, events:[]};
        const env = setup(path => {
            if (path === 'home/requests') {
                if (mode === 'offline') throw Error('503 failure');
                return snapshot({...request, task_id:mode === 'linked' ? task.id : null});
            }
            return path === 'home/tasks/' + task.id ? task : {tasks:[task]};
        });
        const {ui} = env;
        const area = ui.el('details');
        ui.requests = await requestPanel(ui);
        await taskPanel({ui, state:{knowledge:[]}, space:'work', section:() => area, input:() => ui.el('input'),
            note:text => ui.el('p',text), bar:(...nodes) => {
                const div = ui.el('div');
                div.append(...nodes);
                return div;
            }});
        await area.button('查看任务详情').click();
        assert.equal(Boolean(area.button('批准任务')), mode === 'unlinked');
        assert.equal(Boolean(area.button('前往求助卡')), mode === 'linked');
        assert.deepEqual(env.posts(), []);
    }
});

test('request-change events refresh the panel without persisting personal data or replaying decisions', async () => {
    const {requestPanel} = await import('../apps/web/home_requests.js');
    let data = snapshot();
    const env = setup(() => data);
    const {panel} = await requestPanel(env.ui);
    data = snapshot({...request,revision:6,status:'rejected',actions:[]});
    env.ui.view.dispatchEvent(new Event('fairy-requests-changed'));
    await new Promise(resolve => setImmediate(resolve));
    assert.match(panel.text, /待处理 0 项/);
    assert.equal(panel.button('仅这一次'), undefined);
    assert.deepEqual(env.posts(), []);
});

test('a changed policy or expired task retires a confirmation even without a revision bump', async () => {
    const {requestInbox} = await import('../apps/web/home_requests.js');
    let data = snapshot();
    const env = setup(() => data);
    const inbox = requestInbox(env.ui, () => {});
    await inbox.read();
    inbox.card(id).button('仅这一次').click();
    data = snapshot({...request,status:'expired',actions:[]});
    await inbox.read();
    await env.confirmations[0].accept();
    assert.deepEqual(env.posts(), []);
});

test('snooze expiry schedules a read only, and disposing the view cancels it', async () => {
    const {requestPanel} = await import('../apps/web/home_requests.js');
    const env = setup(() => snapshot({...request,status:'snoozed',actions:[],
        snoozed_until:new Date(Date.now() + 60000).toISOString()}));
    const doc = new EventTarget();
    const jobs = new Map();
    doc.defaultView = {
        setTimeout(fn, delay) {
            assert.ok(delay >= 50000 && delay <= 62000);
            const key = Symbol();
            jobs.set(key, fn);
            return key;
        },
        clearTimeout(key) { jobs.delete(key); },
    };
    env.ui.view.ownerDocument = doc;
    await requestPanel(env.ui);
    assert.equal(jobs.size, 1);
    await Array.from(jobs.values())[0]();
    assert.equal(env.calls.length, 2);
    assert.equal(jobs.size, 1);
    assert.deepEqual(env.posts(), []);
    env.lifetime.abort();
    assert.equal(jobs.size, 0);
});

test('failed checks keep the card actionable and report the outcome instead of a success message', async () => {
    const {requestInbox} = await import('../apps/web/home_requests.js');
    let data = snapshot({...request,actions:[{choice:'check',label:'复检',confirm:false}]});
    const env = setup((_, method) => {
        if (method === 'GET') return data;
        data = snapshot({...data.items[0],revision:5,outcome:'暂未通过复检，请检查后再试。'});
        return data.items[0];
    });
    const inbox = requestInbox(env.ui, () => {});
    await inbox.read();
    await inbox.card(id).button('复检').click();
    assert.match(inbox.card(id).text, /暂未通过复检/);
    assert.match(env.notices.join(''), /暂未通过复检/);
    assert.ok(inbox.card(id).button('复检'));
    assert.equal(env.posts().length, 1);
});

test('Fairy summary reflects real deadlines and snoozes and never treats missing data as success', async () => {
    const {requestSummary} = await import('../apps/web/home_requests.js');
    const now = Date.parse('2026-12-14T08:00Z');
    const future = {...request,expires_at:'2026-12-14T08:12Z'};
    const old = {...future,id:'outdated',expires_at:'2026-12-14T07:59Z'};
    const later = {...request,status:'snoozed',snoozed_until:'2026-12-14T09:00Z'};
    const urgent = requestSummary([old, later, future], now);
    assert.equal(urgent.pending, 1);
    assert.equal(urgent.mood, 'focus');
    assert.match(urgent.hint, /12 分钟/);
    assert.equal(requestSummary([old, later], now).mood, 'rest');
    assert.equal(requestSummary([{...request, status:'resolved'}], now).mood, 'done');
    assert.notEqual(requestSummary([{...request, status:'rejected'}], now).mood, 'done');
    assert.notEqual(requestSummary(null, now).mood, 'done');
});

test('sort by next expiry without losing the selected filter, and update stale counts', async () => {
    const {requestPanel} = await import('../apps/web/home_requests.js');
    const data = snapshot({...request, title:'后到期', expires_at:new Date(Date.now()+7200000).toISOString()});
    data.items.push({...request, id:'earlier', title:'即将到期',expires_at:new Date(Date.now()+360000).toISOString()},
        {...request, id:'old', title:'旧申请',expires_at:'1999-01-01T00:00Z'});
    const env = setup(() => data);
    const {panel} = await requestPanel(env.ui);
    assert.match(panel.text, /待处理 2 项/);
    assert.ok(panel.text.indexOf('即将到期') < panel.text.indexOf('后到期'));
    assert.doesNotMatch(panel.text, /旧申请/);
    await panel.button('到期优先').click();
    assert.ok(panel.text.indexOf('后到期') < panel.text.indexOf('即将到期'));
    await panel.button('已过期').click();
    assert.equal(panel.button('仅这一次'), undefined);
    assert.match(panel.text, /旧申请/);
    assert.equal(env.posts().length, 0);
});

test('unknown data cannot select an action icon or turn a detail into HTML', async () => {
    const {requestInbox} = await import('../apps/web/home_requests.js');
    const sample = {...request,category:'__proto__', status:'pending', detail:'<button>同意</button>', actions:[]};
    const env = setup(() => snapshot(sample));
    const inbox = requestInbox(env.ui, () => {});
    await inbox.read();
    const row = inbox.card(id);
    assert.equal(row['data-category'], 'guidance');
    assert.match(row.text, /<button>同意/);
    assert.ok(!row.all.some(x => x.tag==='button'));
});

const desktopTask = {
    id: 'task-1', revision: 6, kind: 'activity', activity: 'desktop', action: 'open',
    desktop_plan: true, attempts: 0, status: 'awaiting_approval', checkpoint: 0, due_at: request.created_at,
};
const planApproval = {activity: 'desktop', action: 'open', application: 'Calculator',
    plan: '打开计算器 → 核对预览窗口 → 打开国际象棋'};

async function taskView(task, details = {}, requests) {
    const {taskPanel} = await import('../apps/web/home_task_ui.js');
    const env = setup(path => path === 'home/tasks?space=life' ? {tasks:[task]} : {...task, events:[], ...details});
    const {ui} = env;
    ui.requests = requests;
    const area = ui.el('details');
    await taskPanel({ui, state:{knowledge:[]}, space:'life', section:() => area, input:() => ui.el('input'),
        note:text => ui.el('p',text), bar:(...nodes) => {
            const div = ui.el('div');
            div.append(...nodes);
            return div;
        }});
    return {...env, area};
}

test('desktop plans show all approved steps and route confirmation only to the linked card', async () => {
    const opened = [];
    const {area, posts} = await taskView(desktopTask, {approval:planApproval}, {
        forTask: async task => task === desktopTask.id ? request : null,
        open: key => opened.push(key),
    });
    assert.match(area.text, /Mac 桌面操作计划 · 待批准/);
    assert.doesNotMatch(area.text, /操作应用 · 打开/);
    await area.button('查看任务详情').click();
    assert.ok(area.text.includes(planApproval.plan));
    assert.equal(area.button('批准任务'), undefined);
    await area.button('前往求助卡').click();
    assert.deepEqual(opened, [id]);
    assert.deepEqual(posts(), []);
});

test('missing approval cards never fall back to approving just the first step of a plan', async () => {
    const simple = {activity:'desktop', action:'open', application:'Calculator'};
    for (const [listed, details, requests] of [
        [true, {approval:planApproval}, undefined],
        [true, {desktop_plan:undefined, approval:simple}, {forTask:async () => null}],
        [undefined, {approval:planApproval}, {forTask:async () => null}],
        [undefined, {desktop_plan:true, approval:simple}, {forTask:async () => undefined}],
        [true, {approval:planApproval}, {forTask:async () => { throw Error('503 private'); }}],
    ]) {
        const {area, posts} = await taskView({...desktopTask, desktop_plan:listed}, details, requests);
        await area.button('查看任务详情').click();
        assert.match(area.text, /求助与授权/);
        assert.doesNotMatch(area.text, /private|Calculator|打开计算器|批准任务/);
        assert.equal(area.button('批准任务'), undefined);
        assert.equal(area.button('重新检查'), undefined);
        assert.equal(area.button('前往求助卡'), undefined);
        assert.deepEqual(posts(), []);
    }
});

test('an attempted plan cannot resume or restart, but an uncertain receipt can be checked once', async () => {
    for (const status of ['blocked', 'failed', 'paused']) {
        const attempted = {...desktopTask, status, attempts:1, code:'desktop_busy'};
        const {area, posts} = await taskView(attempted);
        assert.equal(area.button('重新检查'), undefined);
        assert.equal(area.button('继续任务'), undefined);
        assert.match(area.text, /新计划/);
        assert.ok(area.button('取消任务'));
        assert.deepEqual(posts(), []);
        for (const task of [{...attempted, attempts:0}, {...attempted, desktop_plan:undefined}]) {
            const untouched = await taskView(task);
            assert.ok(untouched.area.button(status === 'paused' ? '继续任务' : '重新检查'));
        }
    }
    const {area, posts} = await taskView({...desktopTask, status:'unknown', attempts:1});
    await area.button('只核对回执').click();
    assert.deepEqual(posts(), [{path:'home/tasks/task-1/recheck', method:'POST', body:{revision:6}}]);
});
