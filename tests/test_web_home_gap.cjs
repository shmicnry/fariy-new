const {test} = require('node:test');
const assert = require('node:assert/strict');

class Element extends EventTarget {
    constructor(tag, label = '') {
        super();
        Object.assign(this, {tag, label, value: '', children: [], isConnected: true});
    }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    setAttribute() {}
    set innerHTML(_) { assert.fail('Source must be rendered as plain text'); }
    scrollIntoView() { this.scrolled = true; }
    focus() { this.focused = true; }
    type(value) { this.value = value; this.dispatchEvent(new Event('input')); }
    click() { return this.onclick(); }
    get content() { return this.label + this.children.map(e => e.content).join(''); }
    find(tag) { return this.tag === tag ? this : this.children.map(e => e.find(tag)).find(Boolean); }
}

const quote = '青鸟项目的预算为六万元。<b>原文</b>';
const before = '🪶' + quote + '附注。';
const offset = [...before].length + 1;
const hit = {id: 'doc-one', version: 2, revision: 1, title: '纪要', location: '第 3 页 · 字符 ' + offset, quote};
const article = {...hit, status: 'active', space: 'work', coverage: '仅部分识别', text: before + '  ' + quote + '结尾'};
const question = '请帮我交叉验证：青鸟项目的预算？';
const one = {space: 'work', mode: 'sag2', rounds: 2, answer: '[1] 纪要', steps: [], hits: [hit],
    gaps: ['青鸟项目的预算 缺少第二份可对照的来源。']};

async function panel(t, {plan = null, tools = ['search', 'learn', 'import'], shared = [], chat = false, save} = {}) {
    const {spacePanel} = await import('../apps/web/home_spaces.js');
    const {studyPanel} = await import('../apps/web/home_study.js');
    const calls = [], controls = {}, alerts = [], dialogs = [], saved = [], areas = {};
    const home = new Element('div');
    const policy = {space: 'work', tools, chat_search: chat, shared, grants: [], knowledge: [], revision: 1, goal: '工作'};
    const replies = {
        'home/spaces/work': policy,
        'home/study/work': {plan, progress: {total: 0}, ready: true},
        'home/research': one,
        'home/search': {results: [hit]},
        'home/knowledge/doc-one?space=work': article,
    };
    const previous = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
    Object.defineProperty(globalThis, 'sessionStorage', {configurable: true, value: {
        getItem: () => 'work', setItem: (...args) => saved.push(args)
    }});
    t.after(() => {
        if (previous) Object.defineProperty(globalThis, 'sessionStorage', previous);
        else delete globalThis.sessionStorage;
    });
    const ui = {
        el: (...args) => new Element(...args),
        button: (label, onclick) => controls[label] = Object.assign(new Element('button', label), {onclick}),
        confirmButton: (label, title, message, callback) => ui.button(label, callback),
        refresh() {},
        validateFields: box => !!box.value.trim(),
        showToast: text => alerts.push(text),
        openDialog: (title, body) => dialogs.push(body),
        api: async (path, method = 'GET', data) => {
            calls.push({path, method, data});
            const reply = replies[path];
            if (reply instanceof Error) throw reply;
            return reply;
        }
    };
    const input = (parent, label, tag = 'input') => {
        const box = controls[label] = new Element(tag, label);
        parent.append(box);
        return box;
    };
    const select = (parent, label, options) => Object.assign(input(parent, label, 'select'), {
        value: Object.keys(options)[0]
    });
    const section = label => {
        const area = areas[label] = new Element('details', label);
        home.append(area);
        return area;
    };
    const bar = (...items) => { const row = new Element('div'); row.append(...items); return row; };
    const context = {ui, home, section, input, select, check: (el, name, checked) => Object.assign(input(el, name), {checked}), bar, note: text => new Element('p', text),
        update: save || (() => assert.fail('Unexpected write'))};
    const {state, space} = await spacePanel(context);
    await studyPanel({...context, state, space});
    calls.length = 0;
    const run = async (value = question) => {
        controls['检索词'].type(value);
        await controls['智能研读'].click();
    };
    return {ui, home, run, calls, replies, controls, alerts, dialogs, areas, saved};
}

test('a missing second source offers an explicit local draft without using evidence as instructions', async t => {
    const {home, run, calls, controls, saved, areas} = await panel(t);
    await run();
    assert.match(home.content, /独立|不同出处/);
    assert.match(home.content, /转载|副本/);
    assert.equal(controls['研读方向'].value, '');
    assert.deepEqual(calls, [{path: 'home/research', method: 'POST',
        data: {query: question, mode: 'auto', shared: [], space: 'work'}}]);
    await controls['预填研读方向'].click();
    assert.equal(controls['研读方向'].value, '青鸟项目的预算');
    assert.equal(controls['资料范围'].value, 'existing');
    assert.equal(areas['自动研读与回忆练习'].open, true);
    assert.equal(controls['研读方向'].focused, true);
    assert.ok(calls.slice(1).every(call => call.method === 'GET' &&
        ['home/study/work', 'home/spaces/work'].includes(call.path)));
    assert.deepEqual(saved, []);
});

test('absence of evidence suggests narrower local queries and respects disabled tools', async t => {
    const {home, run, replies, controls} = await panel(t, {tools: ['search']});
    replies['home/research'] = {...one, hits: [], gaps: ['青鸟项目'], answer: '没有原文。'};
    await run('青鸟项目');
    assert.match(home.content, /关键词|别名|全称/);
    assert.match(home.content, /未允许收录|未开启收录|未开放收录/);
    assert.match(home.content, /未允许学习|未开启学习/);
    assert.equal(controls['预填研读方向'], undefined);
});

for (const enabled of [true, false]) {
    test('existing plan stays intact when enabled=' + enabled, async t => {
        const {controls, run} = await panel(t, {plan: {topic: '旧方向', collect: true, revision: 2, enabled}});
        await run();
        assert.equal(controls['预填研读方向'], undefined);
        assert.equal(controls['研读方向'].value, '旧方向');
        assert.equal(controls['资料范围'].value, 'shelf');
    });
}

for (const action of ['draft', 'mode', 'plan', 'permission', 'space', 'edit']) {
    test('a suggestion expires or preserves the draft after ' + action, async t => {
        const {controls, replies, run} = await panel(t);
        await run();
        if (action === 'draft') controls['研读方向'].type('尚未保存');
        if (action === 'mode') controls['资料范围'].value = 'shelf';
        if (action === 'plan') replies['home/study/work'] = {plan: {enabled: false}};
        if (action === 'permission') replies['home/spaces/work'] = {space: 'work', tools: ['search']};
        if (action === 'edit') controls['检索词'].type('换一个问题');
        if (action === 'space') {
            controls['知识空间'].value = 'life';
            controls['知识空间'].dispatchEvent(new Event('change'));
        }
        await controls['预填研读方向'].click();
        assert.equal(controls['研读方向'].value, action === 'draft' ? '尚未保存' : '');
        assert.equal(controls['资料范围'].value, action === 'mode' ? 'shelf' : 'existing');
    });
}

test('avoid unsuitable or oversized draft text and avoid asking for more when evidence is sufficient', async t => {
    const {run, controls, replies} = await panel(t);
    for (const text of ['交叉验证', 'https://example.invalid', '<b>主题</b>', '甲'.repeat(121)]) {
        await run(text);
        assert.equal(controls['预填研读方向'], undefined);
    }
    replies['home/research'] = {...one, gaps: []};
    await run();
    assert.equal(controls['预填研读方向'], undefined);
});

test('ask for a qualifier instead of planning to study an ambiguous question', async t => {
    const {run, controls, replies} = await panel(t);
    replies['home/research'] = {...one, mode: 'rag', hits: [], ambiguous: true, gaps: ['请明确对象。']};
    await run('园区的入场费是多少？');
    assert.equal(controls['预填研读方向'], undefined);
});

for (const research of [true, false]) {
    test('the cited occurrence is located in Unicode code points with whitespace, research=' + research, async t => {
        const {dialogs, controls, run} = await panel(t);
        if (research) await run();
        else {
            controls['检索词'].type('预算');
            await controls['查知识库'].click();
        }
        await controls['查看原文'].click();
        const [body] = dialogs;
        assert.match(body.content, /仅部分识别/);
        assert.match(body.content, /第 3 页/);
        const mark = body.find('mark');
        assert.equal(mark.content, quote);
        assert.equal(mark.scrolled, true);
        const text = body.children.find(node => node.find('mark'));
        assert.equal(text.content, article.text);
        assert.equal(text.children[0].content, before + '  ');
    });
}

test('shared citations never fetch the original', async t => {
    const {controls, run, calls} = await panel(t, {shared: [{id: hit.id, title: hit.title, origin: 'life'}]});
    controls['本次研读使用 · 纪要'].checked = true;
    await run();
    assert.equal(controls['查看原文'], undefined);
    assert.deepEqual(calls[0].data.shared, [hit.id]);
});

for (const change of ['space', 'version', 'revision', 'withdrawn', 'later', 'wrong occurrence']) {
    test('stale evidence cannot display the wrong original after ' + change, async t => {
        const {controls, replies, run, dialogs} = await panel(t);
        await run();
        let finish;
        replies['home/knowledge/doc-one?space=work'] = new Promise(resolve => { finish = resolve; });
        const opening = controls['查看原文'].click();
        const response = {...article};
        if (change === 'space') response.space = 'life';
        if (change === 'version') response.version += 1;
        if (change === 'revision') response.revision += 1;
        if (change === 'withdrawn') response.status = 'revoked';
        if (change === 'later') controls['检索词'].type('变更');
        if (change === 'wrong occurrence') response.text = before + '这里已经没有证据。';
        finish(response);
        await opening;
        assert.equal(dialogs.length, 0);
    });
}

test('an empty personal space explains the separate course library and chat scope', async t => {
    const {home, calls} = await panel(t);
    assert.match(home.content, /当前空间尚未收录资料/);
    assert.match(home.content, /收录笔记/);
    assert.match(home.content, /课程材料/);
    assert.match(home.content, /聊天.*生活空间/);
    assert.deepEqual(calls, []);
});

test('an empty read-only space does not suggest importing through disabled controls', async t => {
    const {home} = await panel(t, {tools: ['search']});
    assert.match(home.content, /当前空间尚未收录资料/);
    assert.doesNotMatch(home.content, /收录笔记|课程材料/);
    assert.match(home.content, /空间设置.*收录资料/);
});

test('study drafts keep the field without requiring interrogatives in the source', async t => {
    for (const [query, topic] of [
        ['青鸟项目的预算是多少？', '青鸟项目的预算'],
        ['帮我查一下青鸟项目的负责人是谁？', '青鸟项目的负责人'],
        ['青鸟项目的办公室在哪里？', '青鸟项目的办公室'],
        ['什么是知识库？', '什么是知识库']
    ]) {
        const {controls, run, calls} = await panel(t);
        await run(query);
        await controls['预填研读方向'].click();
        assert.equal(controls['研读方向'].value, topic);
        assert.equal(calls[0].data.query, query);
        assert.ok(calls.slice(1).every(call => call.method === 'GET'));
    }
});


test('chat permission is independent of grants and is saved only by the current space', async t => {
    const writes = [];
    const {home, controls} = await panel(t, {save: (...args) => writes.push(args)});
    const chat = controls['允许聊天查询本空间'];
    assert.equal(chat.checked, false);
    assert.match(home.content, /聊天查询已关闭/);
    chat.checked = true;
    assert.deepEqual(writes, []);
    await controls['保存空间设置'].click();
    assert.deepEqual(writes, [['spaces/work', 'PUT', {
        revision: 1, goal: '工作', tools: ['import', 'search', 'learn'], chat_search: true
    }]]);
    controls['知识空间'].value = 'research';
    controls['知识空间'].dispatchEvent(new Event('change'));
    await controls['保存空间设置'].click();
    assert.equal(writes.length, 1);
});

test('disabling search also turns off chat and shows the scoped example only when enabled', async t => {
    const writes = [];
    const {home, controls} = await panel(t, {chat: true, save: (...args) => writes.push(args)});
    assert.match(home.content, /查工作知识库/);
    const search = controls['检索与研读'];
    const chat = controls['允许聊天查询本空间'];
    assert.equal(chat.checked, true);
    search.checked = false;
    search.dispatchEvent(new Event('change'));
    assert.equal(chat.checked, false);
    assert.equal(chat.disabled, true);
    await controls['保存空间设置'].click();
    assert.equal(writes[0][2].chat_search, false);
    assert.ok(!writes[0][2].tools.includes('search'));
});
