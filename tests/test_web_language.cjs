const {test} = require('node:test');
const assert = require('node:assert/strict');
const settle = () => new Promise(resolve => setImmediate(resolve));

const Element = require('./support/web-element.cjs');

const owner = {awareness:{}, embodiment:{state:'运行中'}};
const item = {id:'a1', heard:'沙海', correct:'山海', domain:'book', status:'active',
    confirmations:1, updated_at:'2026-12-16T12:30:00Z'};
const sensitive = {...item, id:'p2', heard:'行云', correct:'星云', domain:'project', status:'pending'};
const profile = {enabled:true, revision:4, samples:12, syllables_per_second:4.2, pause_ms:180,
    endpoint_ms:620, corrections:[item, sensitive]};

async function page(t, reply = () => profile, snapshot = owner) {
    const {languageSection} = await import('../apps/web/mind-language.js');
    const lifetime = new AbortController(), calls = [], fields = {}, doc = new EventTarget(), dialog = {};
    doc.defaultView = {MutationObserver:class {
        constructor(fn) { this.fn = fn; }
        observe(root) { root.changed = this.fn; }
        disconnect() {}
    }};
    const el = (tag, text) => new Element(tag, text, doc);
    const ui = {
        el, view:el('div'), viewSignal:lifetime.signal, closeDialog() { dialog.open = false; },
        button:(label, click) => Object.assign(el('button', label), {click}),
        confirmButton:(label, title, message, confirm) => Object.assign(el('button', label), {message, async click() {
            dialog.open = true;
            if (await confirm() !== false) ui.closeDialog();
        }}),
        controlLabel(label, field, parent) { fields[label] = field; parent.append(field); },
        async api(path, method, body, signal) {
            calls.push({path, method, body, signal});
            return reply(body, calls.length);
        }
    };
    t.after(() => lifetime.abort());
    const entry = languageSection(ui, snapshot);
    assert.equal(calls.length, 0, 'opening the atlas must not preload private language data');
    if (!entry) return;
    const [label, panel] = entry;
    assert.equal(label, '语言与理解');
    const select = async visible => { panel.hidden = !visible; panel.changed(); await settle(); };
    await select(true);
    assert.equal(calls[0].path, 'cognition/language');
    return {calls, panel, fields, select, lifetime, doc, dialog};
}

test('the language tab is owner-only and never attached on a standby host', async t => {
    assert.equal(await page(t, undefined, {awareness:null}), undefined);
    assert.equal(await page(t, undefined, {...owner, embodiment:{state:'待机'}}), undefined);
});

test('rhythm, scope and pending corrections are distinct and only the selected word is confirmed', async t => {
    const {panel, calls, dialog} = await page(t, body => body
        ? {...profile, revision:5, corrections:[item, {...sensitive, status:'active'}]} : profile);
    for (const text of ['12', '4.2', '180', '620', '沙海', '山海', '书名', '待确认', '星云', '项目']) {
        assert.ok(panel.text.includes(text), text);
    }
    assert.ok(panel.button('确认使用').message);
    await panel.button('确认使用').click();
    assert.equal(dialog.open, false);
    assert.deepEqual(calls.at(-1).body, {action:'confirm', revision:4, id:'p2'});
    assert.ok(!panel.button('确认使用'));
    await panel.button('忘记').click();
    assert.deepEqual(calls.at(-1).body, {action:'forget', revision:5, id:'a1'});
});

test('teach sends only one normalized pair and its domain, then waits for an explicit decision', async t => {
    const {panel, calls, fields} = await page(t, body => body ? {...profile, revision:1}
        : {...profile, corrections:[], revision:0, samples:0});
    const heard = fields['听成了'], correct = fields['实际是'], domain = fields['适用范围'];
    assert.equal(heard.autocomplete, 'off');
    assert.equal(correct.spellcheck, false);
    assert.deepEqual(domain.children.map(n => n.value).sort(), ['app','book','general','person','place','project']);
    domain.value = 'project';
    for (const pair of [['', '词'], ['Ａ', 'A'], ['123456', '码'], ['词'.repeat(25), '名'], ['词', 'http://bad'],
        ['A', 'a'], ['甲--乙', '甲'], ['密码', '示例'], ['电话13812345678', '示例']]) {
        [heard.value, correct.value] = pair;
        await panel.button('添加纠正').click();
        assert.equal(calls.length, 1);
    }
    heard.value = ' 行云 ';
    correct.value = '星云';
    await panel.button('添加纠正').click();
    assert.equal(calls.length, 2);
    assert.equal(calls[1].method, 'POST');
    assert.deepEqual(calls[1].body, {action:'teach', revision:0, heard:'行云', correct:'星云', domain:'project'});
    assert.equal(fields['听成了'].value, '');
    await panel.button('丢弃').click();
    assert.deepEqual(calls[2].body, {action:'forget', id:'p2', revision:1});
});

test('a choice between conflicting corrections explains what is removed without copying names to a dialog', async t => {
    const {panel} = await page(t, () => ({...profile, corrections:[
        {...sensitive, confirmations:0}, {...sensitive, id:'older', correct:'兴云', confirmations:2}
    ]}));
    assert.match(panel.text, /原词对/);
    const prompt = panel.button('确认使用').message;
    assert.match(prompt, /冲突/);
    assert.doesNotMatch(prompt, /星云|兴云/);
});

test('pausing stops teaching and confirmation but permits deletion, rhythm reset and resumption', async t => {
    let enabled = true, revision = 4;
    const {panel, calls} = await page(t, body => {
        if (body?.action === 'disable') enabled = false;
        if (body?.action === 'enable') enabled = true;
        return {...profile, enabled, revision:revision++};
    });
    await panel.button('暂停学习').click();
    assert.ok(!panel.button('添加纠正') && !panel.button('确认使用'));
    assert.ok(panel.button('忘记') && panel.button('丢弃'));
    assert.ok(panel.button('清空节奏').message);
    await panel.button('清空节奏').click();
    await panel.button('恢复学习').click();
    assert.deepEqual(calls.slice(1).map(call => call.body), [
        {action:'disable', revision:4}, {action:'reset_rhythm', revision:5}, {action:'enable', revision:6}
    ]);
    assert.ok(panel.button('添加纠正'));
});

test('conflicts and ambiguous write failures read back once without replay, stale controls or error details', async t => {
    for (const failure of ['409', '404', 'network']) {
        const {panel, calls} = await page(t, (body, n) => {
            if (body) throw Error(failure + ' private_word');
            return n === 1 ? profile : {...profile, revision:5, corrections:[]};
        });
        const old = panel.button('忘记');
        await old.click();
        await old.click();
        assert.deepEqual(calls.map(c => c.method), ['GET', 'POST', 'GET']);
        assert.match(panel.text, /核对/);
        assert.doesNotMatch(panel.text, /private_word|山海/);
    }
});

test('desk changes, tab switches and logout discard private controls and late responses', async t => {
    let release;
    const {panel, calls, select, lifetime, doc} = await page(t, body =>
        body ? new Promise(resolve => { release = resolve; }) : profile);
    const save = panel.button('忘记').click();
    await panel.button('丢弃').click();
    assert.equal(calls.length, 2);
    await select(false);
    assert.equal(panel.children.length, 0);
    assert.ok(calls[1].signal.aborted);
    await select(true);
    release({...profile, revision:5, corrections:[]});
    await save;
    assert.match(panel.text, /星云/);
    doc.hidden = true;
    doc.dispatchEvent(new Event('visibilitychange'));
    assert.equal(panel.children.length, 0);
    doc.hidden = false;
    doc.dispatchEvent(new Event('visibilitychange'));
    await settle();
    assert.match(panel.text, /星云/);
    lifetime.abort();
    assert.equal(panel.children.length, 0);
});

test('permission errors, legacy servers and malformed replies leave no data or write controls', async t => {
    for (const [value, hint] of [
        [Error('403 private_word'), /主人/], [Error('404 private_word'), /版本/],
        [{...profile, corrections:[{...item, usage:'unknown'}]}, /版本/],
        [{...profile, revision:null}, /版本/], [{...profile, corrections:[{...item, status:'unknown'}]}, /版本/]
    ]) {
        const {panel} = await page(t, () => { if (value instanceof Error) throw value; return value; });
        assert.match(panel.text, hint);
        assert.doesNotMatch(panel.text, /private_word|山海/);
        assert.ok(!panel.button('暂停学习') && !panel.button('添加纠正'));
    }
});

test('revoked owner rights invalidate old actions and never echo rejected words', async t => {
    const {panel, calls} = await page(t, body => {
        if (body) throw Error('403 private_word');
        return profile;
    });
    const previous = panel.button('忘记');
    await previous.click();
    assert.match(panel.text, /主人/);
    assert.doesNotMatch(panel.text, /山海|private_word/);
    await previous.click();
    assert.equal(calls.length, 2);
});

test('speech corrections are not aliases until the owner explicitly promotes a word', async t => {
    const old = {...item, usage:'speech'};
    const {panel, calls} = await page(t, body => ({...profile, continuations:3, corrections:[
        {...old, usage:body ? 'alias' : 'speech'}, {...sensitive, usage:'alias'}]}));
    assert.match(panel.text, /仅语音/);
    assert.match(panel.text, /语音和文字/);
    assert.match(panel.text, /提前断句.*3 次/);
    await panel.button('用于文字').click();
    assert.deepEqual(calls.at(-1).body, {action:'teach', revision:4, heard:item.heard, correct:item.correct, domain:item.domain});
    assert.ok(!panel.button('用于文字'));
});

test('older profiles cannot broaden the use of an unlabeled correction', async t => {
    const {panel} = await page(t, () => profile);
    assert.ok(!panel.button('用于文字'));
    assert.doesNotMatch(panel.text, /提前断句/);
});
