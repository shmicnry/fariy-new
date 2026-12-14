const test = require('node:test');
const assert = require('node:assert/strict');

test('Fairy artwork is decorative, self-contained, expressive and safe to repeat in a thread', async () => {
    const {renderTodoSky} = await import('../apps/web/todo-sky.js');
    const mock = (tag, text, cls) => ({
        tag, text, cls, attrs: {}, children: [], ownerDocument: {createElementNS: (_, key) => mock(key)},
        setAttribute(k, v) { this.attrs[k] = String(v); },
        append(...kids) { this.children.push(...kids); },
    });
    const flatten = node => [node, ...node.children.flatMap(flatten)];
    const used = new Set(), drawings = new Set();
    for (const mood of ['focus', 'rest', 'done']) {
        const header = mock('div');
        renderTodoSky({el: mock}, header, mood);
        assert.equal(header.children[0].attrs['aria-hidden'], 'true');
        const nodes = flatten(header);
        const ids = nodes.map(node => node.attrs.id).filter(Boolean);
        for (const id of ids) {
            assert(!used.has(id));
            used.add(id);
        }
        for (const node of nodes) {
            const attrs = JSON.stringify(node.attrs);
            assert.doesNotMatch(attrs, /NaN|Infinity|https?:|href|script/);
            for (const [, id] of attrs.matchAll(/url\(#([^)]+)\)/g)) assert(ids.includes(id));
        }
        drawings.add(nodes.map(node => node.attrs.d || '').join(' '));
    }
    assert.equal(drawings.size, 3);
});
