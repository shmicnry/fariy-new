// Run against a fresh, disposable loopback test server, with no worker or Mac bridge.
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

const {FAIRY_TEST_URL, FAIRY_PASSWORD, FAIRY_UI_AUDIT_DIR} = process.env;
assert.ok(FAIRY_TEST_URL && FAIRY_PASSWORD, 'Set FAIRY_TEST_URL and FAIRY_PASSWORD for a test installation.');
const {origin, hostname} = new URL(FAIRY_TEST_URL);
assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(hostname), 'Loopback test server required');

async function accept(page) {
    const errors = [];
    page.setDefaultTimeout(10000);
    page.on('pageerror', error => errors.push(error.message));
    page.on('response', response => {
        if (!response.ok() && response.status() >= 400)
            errors.push(response.status() + ' ' + new URL(response.url()).pathname);
    });
    // Exercise only the embedded game. Never start a desktop task, even if the UI regresses.
    await page.route('**/*', route => {
        const request = route.request();
        const url = new URL(request.url());
        if (url.origin !== origin) {
            errors.push('Off-host request rejected');
            return route.abort();
        }
        if (url.pathname === '/v2/home/actions') {
            const body = request.postDataJSON();
            if (body.activity !== 'game' || (body.action || 'start') !== 'start') {
                errors.push('Unexpected desktop action rejected');
                return route.abort();
            }
        }
        return route.continue();
    });
    const button = name => page.getByRole('button', {name, exact: true});
    const field = name => page.getByLabel(name, {exact: true});
    const status = async () => {
        const response = await page.request.get(origin + '/v2/home/status');
        assert.ok(response.ok(), 'Unable to read home status');
        return response.json();
    };
    async function submit(name, endpoint, method = 'POST') {
        const [response] = await Promise.all([
            page.waitForResponse(r => r.url() === origin + '/v2/home/' + endpoint &&
                r.request().method() === method),
            button(name).click(),
        ]);
        const payload = await response.json();
        assert.ok(response.ok(), name + ' failed with HTTP ' + response.status() + ' ' + payload.detail);
        return payload;
    }
    async function layout(width) {
        await field('启用居家活动').waitFor();
        assert.equal(await page.locator('#error').innerText(), '');
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
        for (const name of ['保存居家设置', '玩一局', '立即停止', '收录笔记', '查知识库']) {
            const control = button(name);
            await control.waitFor();
            const bounds = await control.boundingBox();
            assert.ok(bounds.x >= -1 && bounds.x + bounds.width <= width + 1, name + ' overflows at ' + width);
        }
        if (FAIRY_UI_AUDIT_DIR) {
            await page.locator('#toastRegion .toast').last().waitFor({state: 'hidden'});
            await page.evaluate(() => window.scrollTo({top: 0, behavior: 'instant'}));
            await page.screenshot({path: path.join(FAIRY_UI_AUDIT_DIR, 'home-' + width + '.png'), fullPage: true});
        }
    }

    await page.goto(origin + '/#mac');
    await field('密码').waitFor();
    await field('密码').fill(FAIRY_PASSWORD);
    await button('登录').click();
    await page.getByText('已连接本机服务', {exact: true}).waitFor();
    const original = await status();
    assert.equal(original.preferences.revision, 0, 'Use a fresh test schema.');
    assert.equal(original.preferences.enabled, false);
    await page.locator('#nav a[href="#mac"][aria-current="page"]').waitFor();
    const tab = button('Fairy 的家');
    await tab.click();
    assert.equal(await tab.getAttribute('aria-controls'), 'mac-section-3');
    assert.equal(await tab.getAttribute('aria-pressed'), 'true');
    await field('启用居家活动').check();
    await field('允许自主活动').check();
    await field('看书').uncheck();
    await field('玩游戏兴趣').fill('4');
    await field('表达习惯').selectOption('playful');
    assert.equal(await field('允许操作这台 Mac 的桌面').isChecked(), false);
    const saved = await submit('保存居家设置', 'preferences', 'PUT');
    assert.ok(saved.enabled && saved.autonomous && !saved.desktop_enabled);
    assert.deepEqual(saved.activities, ['game']);
    assert.equal(saved.interests.game, 4);
    assert.equal(saved.temperament, 'playful');
    await page.getByRole('heading', {name: '可自主活动', exact: true}).waitFor();
    const game = await submit('玩一局', 'actions');
    assert.equal(game.verification, 'game_finished');
    assert.ok(game.game.moves > 0 && game.game.score > 0);
    await page.getByText(/得分/).first().waitFor();

    const title = '观测笔记';
    const text = '山顶观测站的夜间值班在周五交接。';
    await field('笔记标题').fill(title);
    await field('笔记正文').fill(text);
    const note = await submit('收录笔记', 'knowledge');
    assert.equal(note.title, title);
    await page.getByText('最近收录 · 1 条', {exact: true}).click();
    await page.getByText(title + ' · 第 1 版', {exact: true}).waitFor();
    await page.getByText('我的日常与性格', {exact: true}).click();
    assert.equal(await field('玩游戏兴趣').inputValue(), '4');
    assert.equal(await field('表达习惯').inputValue(), 'playful');
    await layout(1440);
    await page.setViewportSize({width: 390, height: 844});
    await field('检索词').fill('山顶观测站');
    const {results} = await submit('查知识库', 'search');
    assert.ok(results.some(row => row.id === note.id && row.quote.includes(text)));
    await page.getByText(text, {exact: false}).first().waitFor();
    await layout(390);
    await page.getByText('书房与影音 · 0 份', {exact: true}).click();
    await field('本地文件').setInputFiles({name: 'shelf.txt', mimeType: 'text/plain', buffer: Buffer.from('木桥尽头有一座灯塔')});
    const upload = await submit('上传到家中', 'shelf/read?filename=shelf.txt');
    assert.equal(upload.title, 'shelf');
    await page.getByText('书房与影音 · 1 份', {exact: true}).click();
    const [source] = (await status()).sources;
    const imported = await submit('收录到知识库', 'knowledge/import/' + source.id);
    assert.equal(imported.title, 'shelf');
    await page.getByText('最近收录 · 2 条', {exact: true}).waitFor();
    await field('检索词').fill('木桥');
    const uploaded = await submit('查知识库', 'search');
    assert.ok(uploaded.results.some(item => item.id === imported.id && item.quote.includes('灯塔')));
    await page.getByText('专题草稿与批注', {exact: true}).click();
    await button('记忆与遗忘').click();
    await field('手写批注').fill('只记录已确认的决定');
    const savedNotes = await submit('保存批注', 'topics/memory/notes', 'PUT');
    assert.equal(savedNotes.notes, '只记录已确认的决定');
    const exported = await page.request.get(origin + '/v2/home/topics/memory/export');
    assert.ok((await exported.text()).includes('只记录已确认的决定'));
    await page.keyboard.press('Escape');
    await field('知识空间').selectOption('work');
    await page.getByText('最近收录 · 0 条', {exact: true}).waitFor();
    await field('笔记标题').fill('白鹭交接');
    await field('笔记正文').fill('白鹭下班前要签字。');
    const work = await submit('收录笔记', 'knowledge');
    assert.equal(work.space, 'work');
    await page.getByText('最近收录 · 1 条', {exact: true}).waitFor();
    await field('检索词').fill('白鹭');
    await field('研读方式').selectOption('wiki');
    const wiki = await submit('智能研读', 'research');
    assert.equal(wiki.wiki.sections[0].source_id, work.id);
    await page.getByText('任务与续办', {exact: true}).click();
    const queued = await submit('学习这份资料', 'tasks');
    assert.equal(queued.knowledge_id, work.id);
    const showTasks = async label => {
        const control = button(label);
        await control.waitFor({state: 'attached'});
        if (!await control.isVisible()) await page.getByText('任务与续办', {exact: true}).click();
    };
    await showTasks('暂停任务');
    assert.equal((await submit('暂停任务', 'tasks/' + queued.id + '/pause')).status, 'paused');
    await showTasks('继续任务');
    assert.equal((await submit('继续任务', 'tasks/' + queued.id + '/resume')).status, 'queued');
    await showTasks('取消任务');
    assert.equal((await submit('取消任务', 'tasks/' + queued.id + '/cancel')).status, 'cancelled');
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    await page.getByText('关注的专题 Wiki', {exact: true}).click();
    await field('专题名称').fill('白鹭');
    const sub = await submit('关注专题', 'wiki/work');
    await page.getByText('白鹭 · 第 1 版', {exact: true}).waitFor({state: 'attached'});
    await page.getByText('关注的专题 Wiki', {exact: true}).click();
    await button('阅读专题').click();
    await page.getByText('白鹭下班前要签字。', {exact: true}).waitFor();
    await page.getByText('最近收录 · 1 条', {exact: true}).click();
    await submit('共享给研究空间', 'spaces/work/grants/' + work.id, 'PUT');
    await page.getByText('取消共享给研究空间', {exact: true}).waitFor({state: 'attached'});
    await field('知识空间').selectOption('research');
    await page.getByText('其他空间共享的资料 · 1 条', {exact: true}).click();
    await field('检索词').fill('白鹭');
    assert.equal((await submit('智能研读', 'research')).hits.length, 0);
    await field('本次研读使用 · 白鹭交接').check();
    assert.equal((await submit('智能研读', 'research')).hits[0].id, work.id);
    assert.equal(await field('本次研读使用 · 白鹭交接').isChecked(), false);
    assert.equal((await submit('智能研读', 'research')).hits.length, 0);
    const success = page.locator('#toastRegion .toast-success');
    assert.ok(await success.count() <= 1, 'Rapid actions must not obscure the mobile page with old success messages.');
    if (FAIRY_UI_AUDIT_DIR) {
        await success.last().waitFor({state: 'hidden'});
        await page.screenshot({path: path.join(FAIRY_UI_AUDIT_DIR, 'research-390.png'), fullPage: true});
    }
    await field('知识空间').selectOption('work');
    await page.getByText('最近收录 · 1 条', {exact: true}).click();
    await submit('取消共享给研究空间', 'spaces/work/grants/' + work.id, 'PUT');
    await page.getByText('共享给研究空间', {exact: true}).waitFor({state: 'attached'});
    await field('知识空间').selectOption('life');
    await page.getByText('最近收录 · 2 条', {exact: true}).waitFor();
    const stopped = await submit('立即停止', 'stop');
    assert.equal(stopped.enabled, false);
    await page.locator('.home-panel').getByRole('heading', {name: '未启用', exact: true}).waitFor();
    assert.equal(await field('启用居家活动').isChecked(), false);
    assert.equal(await field('允许自主活动').isChecked(), false);
    const final = await status();
    assert.ok(!final.preferences.enabled && !final.preferences.autonomous && !final.preferences.desktop_enabled);
    assert.deepEqual(final.recent.map(item => item.id), [game.id]);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({status: 'passed', viewports: [1440, 390], game: game.verification,
        indexed: note.title, searchResults: results.length, stopped: true, followedWiki: sub.topic,
        taskTransitions: ['queued', 'paused', 'queued', 'cancelled'], oneUseShare: true}));
}

(async () => {
    const browser = await chromium.launch({headless: true, executablePath: process.env.CHROME_EXECUTABLE});
    try {
        const page = await browser.newPage({
            viewport: {width: 1440, height: 1000}, reducedMotion: 'reduce', serviceWorkers: 'block',
        });
        await accept(page);
    } finally {
        await browser.close();
    }
})().catch(error => {
    console.error(error.message.replaceAll(FAIRY_PASSWORD, '[redacted]'));
    process.exitCode = 1;
});
