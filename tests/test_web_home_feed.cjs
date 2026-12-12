const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

test('keep public post identifiers exact and reject free navigation', async () => {
    const {publicPost} = await import('../apps/web/home_feed.js');
    const id = '7523451234567812345';
    assert.equal(publicPost('  '), '');
    assert.equal(publicPost(id), id);
    assert.equal(publicPost('https://www.douyin.com/video/' + id + '/'), id);
    for (const value of ['12?private', '0'.repeat(33), '１２３', 'javascript:alert(1)',
        'https://user@www.douyin.com/video/1', 'https://v.douyin.com/1/',
        'https://www.douyin.com/video/1?x=1234', 'https://www.douyin.com/video/1#account',
        'https://www.douyin.com.evil.test/video/2']) {
        assert.equal(publicPost(value), null, value);
    }
});

test('every home module and stylesheet is present in the installable shell', () => {
    const web = path.join(__dirname, '../apps/web');
    const shell = fs.readFileSync(path.join(web,'service-worker.js'), 'utf8');
    const page = fs.readFileSync(path.join(web, 'index.html'), 'utf8');
    for (const asset of fs.readdirSync(web).filter(name => /^home.*\.(css|js)$/.test(name))) {
        assert.ok(shell.includes("'/assets/" + asset + "'"), asset);
        if (asset.endsWith('.css')) assert.ok(page.includes('/assets/' + asset));
    }
});
