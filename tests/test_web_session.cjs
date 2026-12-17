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

async function consolePage(cards = []) {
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
    let deliver;
    const requests = [];
    const fetch = async (url, options) => {
        requests.push({url, options});
        return Response.json(url === '/auth/session' ? {authenticated: true} : url === '/v2/cards' ? cards : {});
    };
    const context = vm.createContext({
        fetch, AbortController, AbortSignal, Blob, document, window, location, navigator: {},
        setTimeout: () => 1, clearTimeout() {}, requestAnimationFrame() {},
        scheduledAt: item => item.remind_at, takeMindDestination() {}, clearConversationDraft() {}, watchEvents(callback) { deliver = callback; },
        resumeEventCursor: () => 0, renderMac: ui => panels.push(ui),
        explain: message => message,
    });
    vm.runInContext(source, context);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(panels.length, 1, element('accessError').textContent);
    return {element, panels, window, deliver, requests, timers: vm.runInContext('reminderTimers',context)};
}

test('private language and file data bypass the browser HTTP cache', async () => {
    const {panels:[ui], requests} = await consolePage();
    for (const route of ['cognition/language', 'cognition/capabilities',
        'files/organization/hash?version=a', 'files/organization/hash/content?version=a',
        'files/organization?offset=0&limit=20']) {
        await ui.api(route);
        assert.equal(requests.at(-1).url, '/v2/' + route);
        assert.equal(requests.at(-1).options.cache, 'no-store');
    }
});

test('a due turn, event replay and confirmation yield only one reminder notification', async () => {
    const {element, deliver} = await consolePage();
    const payload = {id:'wake', title:'起床', remind_at:'2026-12-14T07:00:00+08:00'};
    deliver({seq:1, type:'card.created', payload:{id:'wake'}});
    deliver({seq:2, type:'card.updated', payload:{id:'wake', revision:2}});
    assert.equal(Number(element('notificationBadge').textContent || 0), 0);
    deliver({seq:3, type:'card.reminder_due', payload});
    deliver({seq:4, type:'turn.completed', payload:{turn_id:'due'}});
    deliver({seq:5, type:'card.reminder_due', payload});
    deliver({seq:6, type:'card.updated', payload:{id:'wake', action:'complete'}});
    assert.equal(element('notificationBadge').textContent, '1');
    deliver({seq:7, type:'card.reminder_due', payload:{...payload, remind_at:'2026-12-14T07:10:00+08:00'}});
    assert.equal(element('notificationBadge').textContent, '2');
});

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

test('when several tasks share a minute only the server announces them, with separate alarm timers intact', async () => {
    const at = '2099-12-14T07:00:00+08:00';
    const cards = ['a','b','c','alarm'].map(id => ({id,subtype:id==='alarm'?'reminder':'todo',remind_at:at}));
    cards[1].remind_at = '2099-12-13T23:00:05Z';
    cards[2].remind_at = '2099-12-14T07:01:00+08:00';
    const {element,deliver,timers} = await consolePage(cards);
    assert.deepEqual([...timers.keys()], ['c:'+cards[2].remind_at,'alarm:'+at]);
    const payload = {id:'a',ids:['a','b'],title:'两项待办',remind_at:at};
    deliver({seq:1,type:'card.reminder_due',payload});
    deliver({seq:2,type:'card.reminder_due',payload});
    assert.equal(element('notificationBadge').textContent, '1');
});
