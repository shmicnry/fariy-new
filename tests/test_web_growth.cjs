const {test} = require('node:test');
const assert = require('node:assert/strict');

class Element {
    constructor(tag, text = '') {
        this.tag = tag;
        this.textContent = text;
        this.children = [];
        this.dataset = {};
    }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; }
    setAttribute(name, value) { this[name] = value; }
    get nodes() { return [this, ...this.children.flatMap(n => n.nodes)]; }
    get text() { return this.nodes.map(n => n.textContent).join(' '); }
    button(name) { return this.nodes.find(n => n.tag === 'button' && n.textContent === name); }
}

function snapshot(task = {}) {
    return {
        mode: 'review', revision: 9, storage: 'fairy/学习成果',
        capabilities: [{key: 'test', label: '隔离测试', available: false, detail: '缺少测试环境'}],
        tasks: [{
            id: 'rule-1', revision: 3, title: '识别同一句里的两项提醒', reason: '遗漏第二项',
            status: 'review', updated_at: '2026-12-14T08:09:00Z', occurrences: 2,
            summary: '已覆盖两项不同时间', passed: 12, total: 12, runtime_changed: false,
            actions: ['approve', 'reject', 'unrecognized'], diff: '+ <img src=x>', ...task,
        }],
    };
}

async function mount(reply) {
    const {renderGrowth} = await import('../apps/web/p5.js');
    const root = new Element('section'), outlook = new Element('section'), requests = [], messages = [];
    const button = (text, onclick) => Object.assign(new Element('button', text), {onclick});
    const view = new AbortController();
    await renderGrowth({
        el: (tag, text) => new Element(tag, text), button,
        confirmButton: (text, title, message, confirm) => Object.assign(button(text), {confirm, title, message}),
        showToast: (message, tone) => messages.push({message, tone}), closeDialog() {},
        viewSignal: view.signal,
        api: async (path, method = 'GET', body) => {
            requests.push({path, method, body});
            return reply(requests.length);
        },
    }, root, outlook);
    return {root, outlook, requests, messages, view};
}

test('growth reads without acting, exposes evidence and limits actions to known server options', async () => {
    const {root, requests} = await mount(() => snapshot());
    assert.deepEqual(requests, [{path: 'evolution/growth', method: 'GET', body: undefined}]);
    assert.match(root.text, /缺少测试环境/);
    assert.match(root.text, /fairy\/学习成果/);
    assert.match(root.text, /待审核/);
    assert.match(root.text, /未生效/);
    assert.match(root.text, /12 \/ 12/);
    assert.match(root.text, /遗漏第二项/);
    assert.equal(root.nodes.find(n => n.tag === 'pre').textContent, '+ <img src=x>');
    assert.ok(root.button('采纳规则').confirm);
    assert.ok(root.button('拒绝').confirm);
    assert.equal(root.button('回退规则'), undefined);
    assert.doesNotMatch(root.text, /unrecognized/);
});

test('growth approval sends the task revision and only refreshed evidence shows an active rule', async () => {
    const {root, requests} = await mount(i => i === 3
        ? snapshot({status: 'active', runtime_changed: true, revision: 4, actions: ['rollback']}) : snapshot());
    const action = root.button('采纳规则');
    assert.match(action.message, /识别同一句里的两项提醒/);
    await action.confirm();
    assert.deepEqual(requests.slice(1), [
        {path: 'evolution/growth/rule-1/approve', method: 'POST', body: {revision: 3}},
        {path: 'evolution/growth', method: 'GET', body: undefined},
    ]);
    assert.match(root.text, /已生效/);
    assert.equal(root.button('采纳规则'), undefined);
    await action.confirm();
    assert.equal(requests.length, 3);
    await root.button('回退规则').confirm();
    assert.deepEqual(requests[3], {path: 'evolution/growth/rule-1/rollback', method: 'POST', body: {revision: 4}});
});

test('changing mode explains the limited scope and uses the settings revision', async () => {
    const {root, requests} = await mount(i => ({...snapshot(), mode: i === 3 ? 'auto' : 'review'}));
    const auto = root.button('自动启用');
    assert.match(auto.message, /低风险语言规则/);
    assert.match(auto.message, /高影响/);
    assert.match(auto.message, /手动测试.*审核/);
    assert.match(auto.message, /暂停/);
    assert.match(root.button('仅记录').message, /已生效规则继续/);
    assert.match(root.button('停止学习').message, /停用全部/);
    await auto.confirm();
    assert.deepEqual(requests[1], {path: 'evolution/growth/mode', method: 'POST', body: {mode: 'auto', revision: 9}});
    assert.equal(root.button('自动启用').disabled, true);
    assert.equal(requests.length, 3);
});

test('a stale revision reloads without retrying or claiming activation', async () => {
    const {root, requests, messages} = await mount(i => {
        if (i === 2) throw Error('409 conflict');
        return i === 1 ? snapshot() : snapshot({status: 'rejected', actions: []});
    });
    await root.button('采纳规则').confirm();
    assert.equal(requests.length, 3);
    assert.match(root.text, /已拒绝/);
    assert.equal(root.button('采纳规则'), undefined);
    assert.equal(messages.at(-1).tone, 'error');
    assert.match(messages.at(-1).message, /已更新/);
});

test('failed verification clears stale controls and offers read-only retry', async () => {
    const {root, requests} = await mount(i => {
        if (i === 3) throw Error('502');
        return snapshot({status: 'observed', actions: ['test']});
    });
    await root.button('运行测试').confirm();
    assert.match(root.text, /无法核实/);
    assert.equal(root.button('运行测试'), undefined);
    await root.button('重新读取').onclick();
    assert.equal(requests.filter(r => r.method === 'POST').length, 1);
    assert.ok(root.button('运行测试'));
});

test('unsupported growth service keeps the old lab accessible and never writes on navigation', async () => {
    const legacy = await mount(() => { throw Error('404 missing'); });
    assert.match(legacy.root.text, /隔离评测/);
    assert.equal(legacy.root.button('自动启用'), undefined);
    const {root, requests, view} = await mount(() => snapshot());
    view.abort();
    await root.button('拒绝').confirm();
    assert.equal(requests.length, 1);
});

test('different runtime and approval states do not assert a successful rollout', async () => {
    const {root} = await mount(() => snapshot({status: 'active', runtime_changed: false, actions: []}));
    assert.match(root.text, /待核实/);
    assert.doesNotMatch(root.text, /已生效|未生效/);
});

test('unknown API data cannot create actions for an invalid revision or unknown state', async () => {
    const {root} = await mount(() => snapshot({revision: null, status: 'future_status'}));
    assert.equal(root.button('采纳规则'), undefined);
    const missing = await mount(() => ({...snapshot(), revision: undefined}));
    assert.equal(missing.root.button('自动启用'), undefined);
});

test('refresh after a write skips the new session if the view was disposed', async () => {
    const {root, requests, view} = await mount(i => {
        if (i === 2) view.abort();
        return snapshot();
    });
    await root.button('拒绝').confirm();
    assert.equal(requests.length, 2);
});

test('a code draft with no approval action can be inspected but not enabled', async () => {
    const {root} = await mount(() => snapshot({kind: 'draft', actions: ['test', 'reject']}));
    assert.match(root.text, /仅供审查/);
    assert.match(root.text, /静态检查/);
    assert.match(root.button('运行测试').message, /不会执行或启用/);
    assert.equal(root.button('采纳规则'), undefined);
});

test('a rule with an obsolete source revision is not a code draft', async () => {
    const {root} = await mount(() => snapshot({kind: 'rule', actions: ['test', 'reject']}));
    assert.match(root.text, /待重测/);
    assert.doesNotMatch(root.text, /静态检查/);
    assert.equal(root.button('采纳规则'), undefined);
});

test('even a malformed server response cannot offer to activate a code draft', async () => {
    const {root} = await mount(() => snapshot({kind: 'draft', actions: ['approve', 'reject']}));
    assert.equal(root.button('采纳规则'), undefined);
});

test('an active rule with a failed verification can still be rolled back', async () => {
    const {root} = await mount(() => snapshot({status: 'active', runtime_changed: false, actions: ['rollback']}));
    assert.match(root.text, /待核实/);
    assert.match(root.button('回退规则').message, /已创建的卡片/);
});

function withOutlook(fields = {}) {
    return {...snapshot(), outlook: {
        revision: 22, news_enabled: true, status: '已整理公开新闻索引。', experience_days: 5,
        direction: '我想试着分辨不同说法', reason: '有几次理解得太快', next_step: '先看上下文',
        updated_at: '2026-12-14T08:09:00Z', checked_at: '2026-12-14T09:20:00Z', method: 'local_model',
        history: [{direction: '我想把时间记得更准', reason: '上次漏了第二件事', at: '2026-12-13T02:00:00Z'}],
        articles: [
            {title: '<img src=x>', source: '<script>hello</script>', url: 'javascript:alert(1)',
                section: 'domestic', topic: '文化', published_at: '2026-12-13T07:00:00Z'},
            {title: '海洋探索', source: '公共索引', url: 'https://example.invalid/new',
                section: 'world', topic: '科技', published_at: '2026-12-12T07:00:00Z'},
        ],
        ...fields,
    }};
}

test('outlook shares one snapshot and presents the basis, next choice and history without editorial controls', async () => {
    const {root, outlook, requests} = await mount(() => withOutlook());
    assert.equal(requests.length, 1);
    assert.doesNotMatch(root.text, /我想试着分辨/);
    for (const label of ['已整理公开新闻索引。', '5 天', '本机模型', '我想试着分辨不同说法', '有几次理解得太快',
        '先看上下文', '变化轨迹', '我想把时间记得更准', '上次漏了第二件事', '2026年12月14日']) {
        assert.ok(outlook.text.includes(label), label);
    }
    assert.deepEqual(outlook.nodes.filter(n => n.tag === 'button').map(n => n.textContent).sort(),
        ['刷新见闻', '关闭新闻阅读'].sort());
    assert.ok(!outlook.nodes.some(n => ['input', 'textarea', 'select'].includes(n.tag)));
});

test('news and private thoughts render as inert text, with no outbound requests or previews', async () => {
    const {outlook, requests} = await mount(() => withOutlook({reason: '<a href="https://private.invalid">私有</a>'}));
    for (const literal of ['<img src=x>', '<script>hello</script>', 'javascript:alert(1)', 'https://example.invalid/new',
        'https://private.invalid', '国内', '国际', '文化', '科技', '未核实']) assert.ok(outlook.text.includes(literal), literal);
    assert.equal(outlook.nodes.some(n => ['a', 'img', 'iframe', 'script'].includes(n.tag) || n.href || n.src), false);
    assert.deepEqual(requests, [{path: 'evolution/growth', method: 'GET', body: undefined}]);
});

test('disabling public reading warns about erasure, uses only its own revision and drops expired sources', async () => {
    const closed = withOutlook({news_enabled: false, revision: 23, method: 'evidence',
        status: '从本地经历整理。', direction: '只看当天的经历', articles: [], history: []});
    const {outlook, requests} = await mount(i => i === 1 ? withOutlook() : i === 2 ? {ok: true} : closed);
    const close = outlook.button('关闭新闻阅读');
    assert.match(close.message, /清空.*方向/);
    assert.match(close.message, /保留.*经历/);
    await close.confirm();
    assert.deepEqual(requests.slice(1), [
        {path: 'evolution/growth/outlook', method: 'POST', body: {news_enabled: false, revision: 22}},
        {path: 'evolution/growth', method: 'GET', body: undefined},
    ]);
    assert.match(outlook.text, /只看当天的经历/);
    assert.doesNotMatch(outlook.text, /海洋探索|上次漏了第二件事|我想试着分辨/);
    const open = outlook.button('开启新闻阅读');
    assert.match(open.message, /不会.*私密|不会.*私人/);
    await close.confirm();
    assert.equal(requests.length, 3);
});

test('disabled growth pauses autonomous reflection and reading but preserves the preference', async () => {
    const {root, outlook} = await mount(() => ({...withOutlook(), mode: 'off'}));
    assert.match(outlook.text, /暂停/);
    assert.match(outlook.text, /保留/);
    assert.ok(outlook.button('关闭新闻阅读'));
    assert.match(root.button('停止学习').message, /暂停.*反思.*新闻/);
});

test('outlook handles legacy servers, missing evidence, conflicts and bad revisions without affecting growth', async () => {
    const legacy = await mount(() => snapshot());
    assert.match(legacy.outlook.text, /尚未提供/);
    assert.ok(legacy.root.button('采纳规则'));
    const empty = withOutlook({status: '暂无可读来源', method: 'none', direction: '', next_step: '', reason: '',
        articles: [], history: [], checked_at: null, updated_at: null, revision: undefined});
    const {outlook, requests, messages} = await mount(i => {
        if (i === 2) throw Error('409 conflict');
        return i === 1 ? withOutlook() : empty;
    });
    await outlook.button('关闭新闻阅读').confirm();
    assert.equal(requests.length, 3);
    assert.equal(messages.at(-1).tone, 'error');
    assert.match(outlook.text, /暂无可读来源/);
    assert.doesNotMatch(outlook.text, /海洋探索|1970|NaN|undefined/);
    assert.equal(outlook.button('关闭新闻阅读'), undefined);
});

test('outlook does not report success if the confirmed switch did not take effect', async () => {
    const {outlook, requests, messages} = await mount(i => i === 2 ? {ok: true} : withOutlook({news_enabled: false}));
    assert.doesNotMatch(outlook.text, /海洋探索/);
    await outlook.button('开启新闻阅读').confirm();
    assert.deepEqual(requests[1], {
        path: 'evolution/growth/outlook', method: 'POST', body: {news_enabled: true, revision: 22},
    });
    assert.equal(messages.at(-1).tone, 'error');
    assert.match(messages.at(-1).message, /不一致/);
    assert.ok(outlook.button('开启新闻阅读'));
    assert.equal(outlook.button('关闭新闻阅读'), undefined);
});

test('failed post-write read discards stale news evidence and stale growth actions together', async () => {
    const {root, outlook, requests} = await mount(i => {
        if (i === 3) throw Error('502');
        return i === 2 ? {ok: true} : withOutlook();
    });
    const stale = root.button('采纳规则');
    await outlook.button('关闭新闻阅读').confirm();
    assert.match(outlook.text, /无法核实/);
    assert.doesNotMatch(outlook.text, /海洋探索/);
    assert.equal(root.button('采纳规则'), undefined);
    await stale.confirm();
    assert.equal(requests.length, 3);
    await outlook.button('重新读取').onclick();
    assert.equal(requests[3].method, 'GET');
    assert.ok(root.button('采纳规则'));
});
