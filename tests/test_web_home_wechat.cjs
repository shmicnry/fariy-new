const {test} = require('node:test');
const assert = require('node:assert/strict');

class Element extends EventTarget {
    constructor(text = '') {
        super();
        this.textContent = text;
        this.value = '';
        this.children = [];
    }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    setAttribute() {}
    get content() { return [this.textContent, ...this.children.map(child => child.content)].join(' '); }
    typeText(value) { this.value = value; this.dispatchEvent(new Event('input')); }
    async click() { if (!this.disabled && !this.hidden) await this.onclick(); }
}

async function panel(t, overrides = {}) {
    const {wechatPanel} = await import('../apps/web/home_wechat.js');
    const calls = [], controls = {};
    const area = new Element();
    area.open = true;
    const replies = {
        status: {enabled: false, allowed: true}, enable: {enabled: true, expires_in: 900},
        read: {target: '模拟联系人', messages: ['<b>对话内容</b>'], can_send: true, token: 'read', expires_in: 120},
        preview: {target: '模拟联系人', text: '草稿', token: 'preview', expires_in: 45},
        confirm: {verification: 'sent'}, cancel: {cancelled: true}, disable: {enabled: false},
        ...overrides,
    };
    t.mock.timers.enable({apis: ['setTimeout']});
    const ui = {
        el: (_, value) => new Element(value),
        validateFields: (...items) => items.every(item => item.value.trim()),
        button: (label, onclick) => controls[label] = Object.assign(new Element(label), {onclick}),
        async api(path, method = 'GET', data) {
            assert.ok(path.startsWith('home/wechat/'));
            const operation = path.split('/').pop();
            calls.push({operation, method, data});
            const result = replies[operation];
            if (result instanceof Error) throw result;
            return result;
        },
    };
    const input = (parent, label) => {
        const item = controls[label] = new Element();
        parent.append(item);
        return item;
    };
    const bar = (...items) => { const row = new Element(); row.append(...items); return row; };
    await wechatPanel({ui, home: area, section: () => area, note: text => new Element(text), bar, input, check: input});
    assert.deepEqual(calls.map(x => x.operation), ['status']);
    await controls['启用微信 15 分钟'].click();
    controls['微信联系人'].typeText('模拟联系人');
    await controls['读取当前单聊'].click();
    controls['回复草稿'].typeText('草稿');
    return {calls, area, controls};
}

test('only the reviewed text and target are sent on a separate, checked confirmation', async t => {
    const {calls, controls, area} = await panel(t);
    assert.match(area.content, /<b>对话内容<\/b>/);
    await controls['预览回复'].click();
    assert.match(area.content, /草稿/);
    await controls['确认发送'].click();
    assert.deepEqual(calls.map(x => x.operation), ['status', 'enable', 'read', 'preview']);
    const checkbox = controls['我已核对收件人和正文'];
    checkbox.checked = true;
    checkbox.dispatchEvent(new Event('change'));
    await controls['确认发送'].click();
    await controls['确认发送'].click();
    assert.deepEqual(calls.filter(x => x.operation === 'confirm'), [{
        method: 'POST', operation: 'confirm',
        data: {token: 'preview', target: '模拟联系人', text: '草稿', confirmed: true},
    }]);
    assert.equal(controls['回复草稿'].value, '');
    assert.doesNotMatch(area.content, /对话内容/);
});

test('the old bridge shows manual handoff and never posts a draft', async t => {
    const {calls, area, controls} = await panel(t, {read: Error('409 "wechat_read_unavailable"')});
    assert.match(area.content, /手工接力/);
    await controls['预览回复'].click();
    assert.deepEqual(calls.map(x => x.operation), ['status', 'enable', 'read']);
    await controls['取消并清空'].click();
    assert.equal(controls['回复草稿'].value + controls['微信联系人'].value, '');
});

for (const action of ['edit', 'close', 'expire', 'cancel']) {
    test('preview is unusable after ' + action, async t => {
        const {calls, area, controls} = await panel(t);
        await controls['预览回复'].click();
        if (action === 'edit') controls['回复草稿'].typeText('已修改');
        if (action === 'close') { area.open = false; area.dispatchEvent(new Event('toggle')); }
        if (action === 'expire') t.mock.timers.tick(46000);
        if (action === 'cancel') await controls['取消并清空'].click();
        controls['我已核对收件人和正文'].checked = true;
        await controls['确认发送'].click();
        assert.equal(calls.filter(x => x.operation === 'confirm').length, 0);
        assert.doesNotMatch(area.content, /对话内容/);
        if (action !== 'expire') assert.ok(calls.some(x => x.operation === 'cancel' && x.data.token === 'preview'));
    });
}

test('lost delivery receipts cannot be retried by clicking again', async t => {
    const {controls, area, calls} = await panel(t, {confirm: Error('Network timeout')});
    await controls['预览回复'].click();
    const checkbox = controls['我已核对收件人和正文'];
    checkbox.checked = true;
    checkbox.dispatchEvent(new Event('change'));
    await controls['确认发送'].click();
    await controls['确认发送'].click();
    assert.equal(calls.filter(x => x.operation === 'confirm').length, 1);
    assert.match(area.content, /结果不确定/);
});

test('changing the target clears the earlier contact’s draft and read receipt', async t => {
    const {controls, area, calls} = await panel(t);
    controls['微信联系人'].typeText('另一位联系人');
    assert.equal(controls['回复草稿'].value, '');
    assert.doesNotMatch(area.content, /对话内容/);
    assert.ok(calls.some(x => x.operation === 'cancel' && x.data.token === 'read'));
});

test('web page explains per-operation local confirmation and draft cleanup', async t => {
    const {controls, area} = await panel(t, {confirm: Error('409 "wechat_draft_remaining"')});
    assert.match(area.content, /20 秒/);
    await controls['预览回复'].click();
    controls['我已核对收件人和正文'].checked = true;
    await controls['确认发送'].click();
    assert.match(area.content, /手动清空/);
    assert.doesNotMatch(area.content, /已在微信中发送/);
});

test('cancellation while waiting for the native send prompt revokes the in-flight token', async t => {
    let finish;
    const answer = new Promise(resolve => { finish = resolve; });
    const {calls, area, controls} = await panel(t, {confirm: answer});
    await controls['预览回复'].click();
    controls['我已核对收件人和正文'].checked = true;
    const waiting = controls['确认发送'].click();
    assert.match(area.content, /Mac/);
    await controls['取消并清空'].click();
    assert.deepEqual(calls.at(-1), {method: 'POST', operation: 'cancel', data: {token: 'preview'}});
    finish({verification: 'outcome_unknown'});
    await waiting;
    assert.match(area.content, /结果不确定/);
});
