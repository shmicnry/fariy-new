const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = file => fs.readFileSync(path.join(__dirname, '../apps/web', file), 'utf8');
const html = read('index.html');
const sheets = Array.from(html.matchAll(/href="\/assets\/([\w.-]+\.css)"/g), match => match[1]);
const tokens = block => Object.fromEntries(Array.from(block.matchAll(/--([\w-]+):\s*(#[\da-f]{6})\s*;/gi),
    ([, name, value]) => [name, value]));
const css = read('style.css');
const light = tokens(css.match(/:root\s*\{([^{}]*)\}/)[1]);
const dark = tokens(css.match(/@media\s*\(prefers-color-scheme:\s*dark\)\s*\{\s*:root\s*\{([^{}]*)\}/)[1]);

function luminance(color) {
    assert.match(color, /^#[a-f\d]{6}$/i);
    return color.slice(1).match(/../g).map(x => Number.parseInt(x,16) / 255)
        .map(v => v <= .04045 ? v / 12.92 : ((v+.055)/1.055)**2.4)
        .reduce((y, v, i) => y + v * [.2126,.7152,.0722][i], 0);
}

test('shared text, actions and selected controls stay legible on both palettes', () => {
    for (const theme of [light, dark]) {
        const check = (fg,bg) => {
            const [a,b] = [luminance(theme[fg]),luminance(theme[bg])].sort((a,b)=>a-b);
            assert.ok((b+.05)/(a+.05) >= 4.5, fg + ' on ' + bg);
        };
        for (const label of ['ink','ink-secondary','muted','accent','success','warning','danger','violet']) {
            for (const paper of ['canvas','surface','surface-muted']) check(label, paper);
        }
        check('accent','accent-soft');
        check('violet','violet-soft');
        check('on-accent','action');
        check('on-accent','action-hover');
        check('danger','danger-soft');
        check('ink','bubble');
    }
});

test('section and card styles inherit the primary palette instead of replacing the app theme', () => {
    assert.ok(sheets.includes('console.css') && sheets.includes('companion-pages.css'));
    for (const file of sheets.filter(name => name !== 'style.css')) {
        assert.doesNotMatch(read(file), /--(?:accent|accent-soft|action|canvas|sidebar|ink|success)\s*:/, file);
    }
    for (const theme of [light,dark]) {
        const [r,g,b] = theme.accent.slice(1).match(/../g).map(x => Number.parseInt(x,16));
        assert.ok(b > r && b > g, 'indigo accent');
    }
});

test('browser chrome and the installed web app share the workbench palette', () => {
    const manifest = JSON.parse(read('manifest.webmanifest'));
    assert.equal(manifest.background_color, light.canvas);
    assert.equal(manifest.theme_color, light.action);
    const bar = Array.from(html.matchAll(/<meta name="theme-color"[^>]+content="(#[a-f\d]+)"/gi), m => m[1]);
    assert.deepEqual(bar,[manifest.theme_color,dark.canvas]);
});
