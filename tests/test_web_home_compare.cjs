const {test} = require('node:test');
const assert = require('node:assert/strict');

class Element extends EventTarget {
    constructor(tag, text = '') {
        super();
        this.tag = tag;
        this.textContent = text;
        this.children = [];
        this.value = '';
        this.open = true;
        this.isConnected = true;
    }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    setAttribute(key, value) { this[key] = value; }
    set innerHTML(_) { assert.fail('Unsafe HTML'); }
    get content() { return [this.textContent, ...this.children.map(item => item.content)].join(' '); }
    type(value) { this.value = value; this.dispatchEvent(new Event('input')); }
    click() { return this.onclick(); }
}

const topic = '项目A & B';
const evidence = (value, title) => ({
    source_id: title, title, location: '第 3 页 · 字符 21', version: 2, revision: 1,
    quote: topic + '的地点：' + value
});
const result = {
    space: 'work', query: topic,
    groups: [
        {subject: topic, field: '地点', status: 'conflict', values: [
            {value: '北楼', sources: [evidence('北楼', '<img src=x>')]},
            {value: '南楼', sources: [evidence('南楼', '纪要')]}
        ]},
        {subject: topic, field: '负责人', status: 'agreement', values: [
            {value: '<b>甲</b>', sources: ['通知', '日程'].map(title => ({
                ...evidence('', title), quote: topic + '的负责人：<b>甲</b>'
            }))}
        ]}
    ]
};

async function panel(tools = ['search']) {
    const {comparePanel} = await import('../apps/web/home_compare.js');
    const calls = [], replies = [], state = {space: 'work', tools};
    const area = new Element('details');
    let query, run;
    const ui = {
        el: (...args) => new Element(...args),
        button: (label, onclick) => run = Object.assign(new Element('button', label), {onclick}),
        validateFields: field => field.value.trim() && [...field.value].length <= field.maxChars,
        async api(path, method = 'GET', body) {
            calls.push({path, method, body});
            const reply = replies.shift();
            if (reply instanceof Error) throw reply;
            return reply;
        }
    };
    const input = (parent, label, tag, options) => {
        query = Object.assign(new Element(tag), options);
        parent.append(query);
        return query;
    };
    const bar = (...items) => { const row = ui.el('div'); row.append(...items); return row; };
    await comparePanel({ui, space: state.space, state, section: label => {
        area.append(ui.el('summary', label));
        return area;
    }, bar, note: text => ui.el('p', text), input});
    return {query, run, area, calls, replies, state};
}

test('only an explicit scoped query displays both kinds of evidence as literal text', async () => {
    const {query, run, area, calls, replies} = await panel();
    assert.equal(calls.length, 0);
    assert.equal(query.required, true);
    assert.equal(query.maxChars, 120);
    query.type(' ' + topic + ' ');
    replies.push(result);
    await run.click();
    assert.deepEqual(calls, [{path: 'home/compare/work', method: 'POST', body: {query: topic}}]);
    for (const text of ['来源交叉核对', '待核对', '一致', '地点', '负责人', '第 2 版', '第 3 页 · 字符 21',
        '<img src=x>', '纪要', '通知', '日程', '的地点：北楼', '的地点：南楼', '<b>甲</b>']) {
        assert.ok(area.content.includes(text), text);
    }
});

test('disabled search and invalid topics never issue requests', async () => {
    const disabled = await panel([]);
    assert.match(disabled.area.content, /检索/);
    assert.equal(disabled.run, undefined);
    const {query, calls, run} = await panel();
    for (const text of [' ', '甲'.repeat(121), '?', '_', '甲\0乙', '㍿'.repeat(31)]) {
        query.type(text);
        await run.click();
    }
    assert.equal(calls.length, 0);
});

test('Enter waits for IME composition and issues a normalized request', async () => {
    const {query, calls, replies} = await panel();
    query.type('项目Ａ');
    replies.push({space: 'work', query: '项目A', groups: []});
    const enter = isComposing => query.dispatchEvent(Object.assign(new Event('keydown'), {
        key: 'Enter', isComposing
    }));
    enter(true);
    assert.equal(calls.length, 0);
    enter(false);
    assert.deepEqual(calls, [{path: 'home/compare/work', method: 'POST', body: {query: '项目A'}}]);
});

test('new reads clear immediately, including failures, empty sets and mismatched responses', async () => {
    const {query, run, area, replies} = await panel();
    query.type(topic);
    for (const reply of [Error('private detail'), {...result, groups: []}, {...result, space: 'life'},
        {...result, query: '另一个主题'}]) {
        replies.push(result, reply);
        await run.click();
        assert.match(area.content, /北楼/);
        const next = run.click();
        assert.doesNotMatch(area.content, /北楼/);
        await next;
        assert.doesNotMatch(area.content, /北楼|private detail/);
        assert.match(area.content, /没有|未找到|重试|刷新/);
    }
});

for (const action of ['edit', 'collapse', 'detach', 'permission', 'newer request']) {
    test('a late response cannot restore evidence after ' + action, async () => {
        const {query, run, area, replies, state} = await panel();
        query.type(topic);
        let finish;
        replies.push(new Promise(resolve => { finish = resolve; }));
        const pending = run.click();
        if (action === 'edit') { query.type('其他'); query.type(topic); }
        if (action === 'collapse') {
            area.open = false;
            area.dispatchEvent(new Event('toggle'));
            area.open = true;
        }
        if (action === 'detach') area.isConnected = false;
        if (action === 'permission') state.tools = [];
        if (action === 'newer request') {
            replies.push({...result, groups: []});
            await run.click();
        }
        finish(result);
        await pending;
        assert.doesNotMatch(area.content, /北楼|日程/);
    });
}

test('editing or closing also removes already rendered quotations', async () => {
    const {query, run, area, replies} = await panel();
    replies.push(result, result);
    query.type(topic);
    await run.click();
    query.type('其他');
    assert.doesNotMatch(area.content, /北楼/);
    query.type(topic);
    await run.click();
    area.open = false;
    area.dispatchEvent(new Event('toggle'));
    assert.doesNotMatch(area.content, /北楼/);
});
