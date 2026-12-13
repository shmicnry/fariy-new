const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// Exercise the console shell with a delayed panel and no browser or network.
const source = fs.readFileSync(path.join(__dirname, '../apps/web/app.js'), 'utf8')
    .replace(/^import [^;]+;/gm, '');

class Element extends EventTarget {
    dataset = {};
    classList = {add() {}, remove() {}, toggle() {}};
    children = [];
    isConnected = true;
    open = false;
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) {
        for (const child of this.children) child.isConnected = false;
        this.children = items;
    }
    showModal() { this.open = true; }
    close() { this.open = false; }
    setAttribute() {}
    querySelector() { return null; }
    querySelectorAll() { return []; }
    focus() {}
    reset() {}
    remove() {}
}

async function consolePage() {
    const nodes = new Map();
    const element = name => {
        if (!nodes.has(name)) nodes.set(name, new Element());
        return nodes.get(name);
    };
    const document = Object.assign(new Element(), {
        body: new Element(), documentElement: {style: {setProperty() {}}},
        getElementById: element, querySelector: element,
        createElement: () => new Element(), createElementNS: () => new Element()
    });
    const panels = [];
    const window = new EventTarget();
    const location = {hash: '#mac'};
    const fetch = async url => Response.json(url === '/auth/session' ? {authenticated: true}
        : url === '/v2/cards' ? [] : {});
    vm.runInNewContext(source, {
        fetch, AbortController, AbortSignal, Blob, document, window, location, navigator: {},
        setTimeout: () => 1, clearTimeout() {}, requestAnimationFrame() {},
        takeMindDestination() {}, clearConversationDraft() {}, watchEvents() {},
        resumeEventCursor: () => 0, renderMac: ui => panels.push(ui),
        explain: message => message,
    });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(panels.length, 1, element('accessError').textContent);
    return {element, panels, window};
}

test('logout removes private drawer content even if the drawer was already closed', async () => {
    const {element, panels: [ui]} = await consolePage();
    ui.openDialog('私人专题', new Element());
    assert.equal(element('detailDialog').open, true);
    ui.closeDialog();
    await element('logout').onclick();
    assert.equal(element('dialogTitle').textContent, '');
    assert.equal(element('dialogBody').children.length, 0);
});

test('an old panel cannot reopen the drawer or display a receipt after logout and re-login', async () => {
    const {element, panels} = await consolePage();
    const [old] = panels;
    await element('logout').onclick();
    old.openDialog('旧批注', new Element());
    assert.equal(element('detailDialog').open, false);
    await element('login').onsubmit(new Event('submit'));
    assert.equal(panels.length, 2);
    panels[1].openDialog('新专题', new Element());
    old.openDialog('迟到的旧批注', new Element());
    old.showToast('旧回执');
    old.closeDialog();
    await old.refresh();
    assert.equal(panels.length, 2);
    assert.equal(element('dialogTitle').textContent, '新专题');
    assert.equal(element('detailDialog').open, true);
    assert.equal(element('toastRegion').children.length, 0);
});

test('refresh and logout both end the lifetime of the previous view', async () => {
    const {element, panels} = await consolePage();
    await panels[0].refresh();
    assert.equal(panels[0].viewSignal?.aborted, true);
    assert.equal(panels[1].viewSignal?.aborted, false);
    await element('logout').onclick();
    assert.equal(panels[1].viewSignal?.aborted, true);
});

test('an older view cannot replace the active drawer after refreshing the same route', async () => {
    const {element, panels} = await consolePage();
    await panels[0].refresh();
    panels[1].openDialog('当前专题', new Element());
    panels[0].openDialog('旧专题', new Element());
    assert.equal(element('dialogTitle').textContent, '当前专题');
});
