const {test} = require('node:test');
const assert = require('node:assert/strict');
const settle = () => new Promise(resolve => setImmediate(resolve));

class Element extends EventTarget {
    constructor(tag, text, doc) {
        super();
        Object.assign(this, {tag, textContent:text || '', ownerDocument:doc, children:[], isConnected:true});
    }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    setAttribute(key, value) { this[key] = value; }
    get all() { return [this, ...this.children.flatMap(n => n.all)]; }
    get text() { return this.all.map(n => n.textContent).join(' '); }
    button(name) { return this.all.find(n => n.tag === 'button' && n.textContent === name); }
}

const candidate = {url:'https://example.org/ffmpeg', sha256:'b'.repeat(64)};
const id = '5c46a008-d191-4550-9860-688c79b42314';
const invite = {catalog:'b'.repeat(32), token_hash:'c'.repeat(64)};
const sample = {devices:[], installations:[], tools:['可查询公开资料'], skills:[], summary:'已配对 0 台'};
const desktop = {revision:4, paused:false, summary:'正在核对', attention:{
    source:'mac_window', completed:1, remaining:2, uncertain:1, summary:'已核对 1 步，1 步待核实，2 步尚未执行。',
    observed_at:'2026-12-16T00:00:00Z'}};

async function fixture(t, data, reply) {
    const {renderResources} = await import('../apps/web/mind-resources.js');
    const life = new AbortController(), calls = [], doc = new EventTarget(), fields = {};
    const el = (tag, text) => new Element(tag, text, doc);
    const root = el('section');
    doc.defaultView = {setTimeout(){}, clearTimeout(){}, MutationObserver: class { observe(){} disconnect(){} }};
    const ui = {
        el, viewSignal:life.signal, closeDialog(){},
        button:(label, click) => Object.assign(el('button', label), {click}),
        confirmButton:(label, title, message, click) => Object.assign(el('button', label), {click, message}),
        controlLabel(label, node, parent) { fields[label] = node; parent.append(node); },
        async api(path, method='GET', body) {
            calls.push([path, method, body]);
            if (path === 'home/desktop') return desktop;
            if (path === 'resources') return data;
            return reply?.(path, body);
        }
    };
    renderResources(ui, root);
    const panel = root.children[0];
    t.after(() => life.abort());
    assert.equal(calls.length, 0);
    const toggle = async value => {
        panel.open = value;
        await panel.ontoggle();
        await settle();
    };
    await toggle(true);
    return {calls, panel, fields, toggle};
}

test('desktop takeover uses the displayed revision without blocking behind tool status', async t => {
    let release;
    const page = await fixture(t, new Promise(resolve => { release = resolve; }), () => ({...desktop, paused:true, revision:5}));
    assert.match(page.panel.text, /1 步待核实/);
    await page.panel.button('我来接管').click();
    assert.deepEqual(page.calls.at(-1), ['home/desktop/pause', 'POST', {revision:4}]);
    assert.ok(page.panel.button('解除接管'));
    await page.toggle(false);
    release({...sample, summary:'过期的设备详情'});
    await settle();
    assert.doesNotMatch(page.panel.text, /过期/);
});

test('only the two public pairing fields are accepted and no secret is re-sent or retained', async t => {
    const data = {...sample};
    const page = await fixture(t, data, (path, body) => {
        data.devices = body ? [{id, name:body.name}] : [];
    });
    page.fields['设备名称'].value = '书房 Mac';
    const field = page.fields['配对邀请'];
    field.value = JSON.stringify({...invite, token:'fp_private'});
    await page.panel.button('配对书目').click();
    assert.equal(page.calls.length, 2);
    assert.doesNotMatch(page.panel.text, /private/);
    field.value = JSON.stringify(invite);
    await page.panel.button('配对书目').click();
    assert.ok(page.panel.button('撤销配对'));
    assert.deepEqual(page.calls[2], ['resources/peers', 'POST', {name:'书房 Mac', ...invite}]);
    await page.panel.button('撤销配对').click();
    assert.deepEqual(page.calls[4].slice(0,2), ['resources/peers/'+id, 'DELETE']);
    assert.doesNotMatch(page.panel.text, /书房 Mac/);
});

test('download, install and synthetic trial require separate confirmations with the current revision', async t => {
    const item = {id, candidate, scope:'仅本机独立副本', status:'pending', revision:1,
        expires:'2099-01-01T11:12:30Z'};
    const actions = {download:'downloaded', install:'installed', trial:'verified', uninstall:'uninstalled'};
    const page = await fixture(t, {...sample, installations:[item]}, (_, body) => {
        item.status = actions[body.action]; item.revision++; return item;
    });
    for (const [index, label] of ['允许下载','允许安装','试运行两个样例','卸载副本'].entries()) {
        const button = page.panel.button(label);
        assert.ok(button?.message);
        assert.match(page.panel.text, /仅本机独立副本/);
        await button.click();
        assert.deepEqual(page.calls[2 + index * 2], ['resources/installation/'+id, 'POST',
            {revision:index+1, action:Object.keys(actions)[index]}]);
    }
    assert.equal(page.calls.filter(([,m]) => m === 'POST').length, 4);
});

test('research is deliberate and never an installation source', async t => {
    const page = await fixture(t, sample, () => ({results:[
        {title:'未知网址', url:'javascript:alert(1)'},
        {title:'<img onerror=bad>', url:'https://example.org/'}
    ]}));
    assert.equal(page.calls.length, 2);
    await page.panel.button('查询公开资料').click();
    assert.equal(page.calls.length, 3);
    assert.equal(page.calls.at(-1)[0], 'resources/research');
    assert.equal(page.panel.all.filter(n => n.tag === 'a').length, 1);
    assert.ok(page.panel.all.find(n => n.tag === 'a').rel.includes('noreferrer'));
    assert.ok(!page.panel.button('允许下载'));
});
