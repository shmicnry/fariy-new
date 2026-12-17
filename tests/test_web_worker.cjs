const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const origin = 'https://fairy.test';
const code = fs.readFileSync(path.join(__dirname, '../apps/web/service-worker.js'), 'utf8');

function worker({caches = {}, fetch = () => Promise.resolve(new Response('ok'))} = {}) {
    const handlers = {};
    const self = {
        location: new URL(origin), clients: {claim: async () => {}},
        addEventListener: (type, handler) => { handlers[type] = handler; },
    };
    vm.runInNewContext(code, {self, URL, Response, caches, fetch});
    return handlers;
}

test('only public shell requests enter the offline handler', () => {
    const handlers = worker({fetch: () => new Promise(() => {})});
    const handled = pathname => {
        let claimed = false;
        handlers.fetch({
            request: {method: 'GET', url: origin + pathname},
            respondWith: () => { claimed = true; },
        });
        return claimed;
    };
    for (const path of ['/api/v1/health', '/auth/session', '/v2/cards', '/v2/cognition/snapshot',
        '/v2/cognition/language', '/v2/cognition/capabilities',
        '/v2/files/organization/hash?version=a', '/v2/files/organization/hash/content?version=a',
        '/v2/files/organization?offset=0&limit=20', '/custom-page', '/?preview=1']) {
        assert.equal(handled(path), false, path);
    }
    for (const path of ['/', '/assets/app.js', '/assets/todo-group.js', '/assets/todo-sky.js',
        '/assets/mind-atlas.js', '/assets/mind-awareness.js', '/assets/mind-resources.js',
        '/assets/mind-files.js', '/assets/mind-language.js', '/assets/cognition-pages.css']) {
        assert.equal(handled(path), true, path);
    }
});

test('activation removes only previous Fairy shell caches', async () => {
    const deleted = [];
    const handlers = worker({caches: {
        keys: async () => ['fairy-shell-v1', 'other-app-v1'],
        delete: async key => { deleted.push(key); },
    }});
    let done;
    handlers.activate({waitUntil: result => { done = result; }});
    await done;
    assert.deepEqual(deleted, ['fairy-shell-v1']);
});

test('a failed cache write does not lose the online document', async () => {
    const handlers = worker({caches: {
        open: async () => ({put: async () => { throw Error('storage unavailable'); }}),
    }});
    let result;
    handlers.fetch({
        request: {method: 'GET', url: origin + '/'},
        respondWith: response => { result = response; },
    });
    assert.equal(await (await result).text(), 'ok');
});

test('an offline request reads its preinstalled public asset', async () => {
    const handlers = worker({
        fetch: async () => { throw Error('offline'); },
        caches: {open: async () => ({
            match: async request => request.url === origin + '/assets/app.js' ? new Response('cached asset') : undefined,
        })},
    });
    let result;
    handlers.fetch({
        request: {method: 'GET', url: origin + '/assets/app.js'},
        respondWith: response => { result = response; },
    });
    assert.equal(await (await result).text(), 'cached asset');
});
