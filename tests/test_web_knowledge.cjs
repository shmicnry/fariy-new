const {test} = require('node:test');
const assert = require('node:assert/strict');

class Element extends EventTarget {
    constructor(tag, text = '') {
        super();
        this.tag = tag;
        this.textContent = text;
        this.children = [];
        this.value = '';
        this.isConnected = true;
        this.classList = {add() {}};
    }
    before() {}
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    setAttribute() {}
    querySelector() { return this.children[0]; }
}

async function sourcePanel(t, source, proposal, capabilities = {}) {
    const {renderKnowledge} = await import('../apps/web/knowledge.js');
    for (const [key, value] of [['Option', Element], ['history', {state: null}]]) {
        const original = Object.getOwnPropertyDescriptor(globalThis, key);
        Object.defineProperty(globalThis, key, {configurable: true, value});
        t.after(() => {
            if (original) Object.defineProperty(globalThis, key, original);
            else delete globalThis[key];
        });
    }
    const fields = {}, buttons = {}, elements = [], writes = [], reads = [], dialogs = [], notices = [];
    const view = new AbortController();
    await renderKnowledge({
        view: new Element('div'),
        viewSignal: view.signal, capabilities,
        el(tag, text) {
            const node = new Element(tag, text);
            elements.push(node);
            return node;
        },
        panel: () => new Element('div'),
        button(label, run) { buttons[label] = run; return new Element('button', label); },
        confirmButton: label => new Element('button', label),
        controlLabel(label, field) { return fields[label] = field; },
        validateFields: field => Boolean(field.value.trim()),
        openDialog(title, body) { dialogs.push({title, body}); },
        closeDialog() { dialogs.at(-1).body.isConnected = false; },
        showToast(text) { notices.push(text); },
        refresh() {},
        async api(path, method = 'GET', data) {
            if (method !== 'GET') writes.push({path, method, data});
            if (path.startsWith('home/courses/')) {
                if (method === 'POST') return {id: 'entry', space: data.space};
                reads.push(path);
                return proposal;
            }
            return path === 'learning/sources' ? [source] : [];
        }
    });
    return {fields, elements, writes, buttons, reads, dialogs, notices, view, save: buttons['保存复核结果']};
}

test('editing a review keeps its existing expiry until the owner clears it', async t => {
    const quality = {rating: 'primary', reason: '已校对', expires_at: '2025-02-04T18:30:00+08:00'};
    const {fields, save, writes} = await sourcePanel(t, {id: 'test', title: '资料', revision: 4, quality});
    const reason = fields['复核理由'], expiry = fields['有效期截止（可选）'];
    assert.equal(reason.value, quality.reason);
    assert.equal(expiry.value, quality.expires_at);
    reason.value = '核对了新版';
    await save();
    assert.deepEqual(writes, [{path: 'learning/sources/test', method: 'PATCH',
        data: {...quality, revision: 4, reason: reason.value}}]);
    expiry.value = '';
    await save();
    assert.equal(writes[1].data.expires_at, null);
});

const source = {id: 'sample', revision: 5, title: '预算安排', text: '本季预算', source_version: 2, source_eligible: true};
const proposal = {revision: 5, source_version: 2, space: 'work', home_revision: 1, space_revision: 3, restore_id: null};

test('course import requires a target and a separate confirmation for the displayed revision', async t => {
    const {fields, reads, writes, buttons, dialogs, notices} = await sourcePanel(t, source, proposal);
    const target = fields['目标知识空间'];
    assert.equal(target?.value, '');
    await buttons['收录到知识库']();
    assert.deepEqual(reads, []);
    target.value = 'work';
    await buttons['收录到知识库']();
    assert.deepEqual(reads, ['home/courses/sample?space=work']);
    assert.deepEqual(writes, []);
    assert.match(dialogs[0].title, /工作空间/);
    assert.ok(dialogs[0].body.children.some(item => item.textContent.includes(source.title)));
    await buttons['确认收录']();
    assert.deepEqual(writes, [{path: 'home/courses/sample', method: 'POST', data: {...proposal, confirmed: true}}]);
    assert.match(notices.at(-1), /工作空间/);
    assert.equal(dialogs[0].body.isConnected, false);
});

test('an expired source or an empty text cannot be imported, and expiry explains withdrawal', async t => {
    const state = await sourcePanel(t, {...source, quality: {expires_at: '2099-01-01T00:00:00Z'}});
    assert.ok(state.elements.some(node => /有效期.*撤回/.test(node.textContent)));
    assert.equal(state.buttons['收录到知识库'], undefined);
    const empty = await sourcePanel(t, {...source, text: '  '});
    assert.equal(empty.buttons['收录到知识库'], undefined);
});

test('a withdrawn copy needs a new explicit restore and cannot be sent by a stale view', async t => {
    const state = await sourcePanel(t, source, {...proposal, restore_id: 'removed'});
    const target = state.fields['目标知识空间'];
    target.value = 'work';
    await state.buttons['收录到知识库']();
    assert.match(state.dialogs[0].title, /重新收录/);
    state.view.abort();
    await state.buttons['确认重新收录']();
    assert.deepEqual(state.writes, []);
});

test('unsaved review fields, cancellation and a changed target cannot authorize collection', async t => {
    const state = await sourcePanel(t, source, proposal);
    const target = state.fields['目标知识空间'];
    const expiry = state.fields['有效期截止（可选）'];
    target.value = 'work';
    expiry.value = '2099-01-01T00:00:00Z';
    await assert.rejects(state.buttons['收录到知识库'](), /先保存复核/);
    assert.deepEqual(state.reads, []);
    expiry.value = '';
    await state.buttons['收录到知识库']();
    await state.buttons['取消']();
    await state.buttons['确认收录']();
    await state.buttons['收录到知识库']();
    target.value = 'research';
    await state.buttons['确认收录']();
    assert.deepEqual(state.writes, []);
});

test('changed course metadata cannot silently import a newer version', async t => {
    const state = await sourcePanel(t, source, {...proposal, source_version: 3});
    state.fields['目标知识空间'].value = 'work';
    await assert.rejects(state.buttons['收录到知识库'](), /刷新/);
    assert.deepEqual(state.dialogs, []);
    assert.deepEqual(state.writes, []);
});

test('an updated web source can be inspected as literal text before it is eligible for study', async t => {
    const text = '<b>未核实的原文</b>\n第二行';
    const {elements, fields, writes} = await sourcePanel(t, {
        id: 'new', title: '新版本', revision: 2, text, source_type: 'web_link', previous_source_id: 'old',
        quality: {rating: 'unreviewed', reason: '来源已更新，等待复核'}, source_eligible: false
    });
    const preview = elements.find(e => e.tag === 'details' && e.children[0]?.textContent === '查看来源原文');
    assert.ok(preview);
    preview.open = true;
    preview.dispatchEvent(new Event('toggle'));
    assert.ok(preview.children.some(e => e.textContent === text));
    assert.equal(fields['复核理由'].value, '', 'system notes are not a human review');
    assert.deepEqual(writes, []);
});

test('world assertions distinguish objects and dated predictions, legacy payload stays minimal', async t => {
    const {fields, buttons, writes} = await sourcePanel(t, source, null, {world_context:true});
    for (const [label,v] of Object.entries({'实体':'瓶','关系':'容量','主张值':'2L','引用材料':'s1','原文依据':'2L'}))
        fields[label].value = v;
    const save = buttons['登记知识主张'];
    await save();
    const common = {subject:'瓶',predicate:'容量',value:'2L',source_id:'s1',quote:'2L'};
    assert.deepEqual(writes[0].data,common);
    fields['对象标记'].value = '甲';
    fields['依据类型'].value = 'prediction';
    fields['生效时间'].value = '2028-01-02T10:00';
    fields['截止时间'].value = '2028-01-01T10:00';
    await assert.rejects(save(), /截止/);
    assert.equal(writes.length, 1);
    fields['截止时间'].value = '2028-01-03T10:00';
    await save();
    assert.deepEqual(writes[1].data, {...common,instance:'甲', basis:'prediction',
        valid_from:new Date(2028,0,2,10).toISOString(), valid_to:new Date(2028,0,3,10).toISOString()});
});

test('reported hypotheses and later observations remain separate from tool availability', async () => {
    const {claimContext} = await import('../apps/web/explorers.js');
    assert.equal(claimContext({}),'');
    const prediction = {basis:'prediction',assessment:'prediction',prediction_result:'supported'};
    assert.equal(claimContext(prediction),'预测 · 后续观察支持');
    assert.equal(claimContext({...prediction,assessment:'past',prediction_result:'refuted'}),'预测 · 已过期 · 后续观察不支持');
    assert.equal(claimContext({basis:'inference',assessment:'hypothesis'}),'推测 · 待实证');
});
