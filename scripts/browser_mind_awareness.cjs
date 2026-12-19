// Exercise the complete web app. Every request is fulfilled locally or blocked.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../apps/web');
const origin = 'https://mind.test';
const legacy = {
    sources:[], seeds:[], practice_observations:[], last_decision:{focus:'我想每天早上收到天气简报'},
    goals:[{id:'goal', title:'安排晨间简报', status:'active'}],
    attention:{focus:{node_id:'goal', reason:'这个自主目标当前处于执行中。',
        flow:{next_step:'inspect_goal', source_ids:[], related_memory_ids:[], seed_ids:[]}}}
};
const awareness = {
    decisions:[{kind:'compare',state:'disputed',steps:['check','read','verify'],fallback:true,
                learned:true,continued:true,raw:'hidden-query'}],
    owner:['出门前想知道当天的气温和降雨情况。', '喜欢先看摘要，有需要再展开细节。'],
    capabilities:[
        {key:'location', label:'手机定位', state:'需授权', detail:'本次尚未获得定位授权。', related:['城市天气']},
        {key:'weather', label:'城市天气', state:'有条件', detail:'只需城市，暂时缺少城市信息。', related:['手机定位','每日简报']},
        {key:'brief', label:'每日简报', state:'可用', detail:'投递仍受静默时间和频率限制。', related:['城市天气']},
        {key:'desktop', label:'Mac 桌面', state:'暂不可用', detail:'你已接管 Mac，桌面操作已暂停。', related:[]}
    ],
    environment:['手机返回定位授权被拒绝。', '服务已收到上次提醒的投递回执。'],
    tasks:[
        {goal:'把气温加入每天的简报', state:'待补充', next_step:'告诉 Fairy 要查询的城市。', updated_at:'2026-12-16T00:30:00Z'},
        {goal:'提醒我带雨伞', state:'已完成', next_step:'已核对建卡回执', updated_at:'2026-12-15T23:00:00Z'}
    ],
    experiences:['查天气时先确认城市，避免重复请求精确位置。']
};

async function check(browser, width, colorScheme) {
    const page = await browser.newPage({viewport:{width, height:900}, colorScheme, serviceWorkers:'block', timezoneId:'Asia/Shanghai'});
    page.setDefaultTimeout(4500);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    let snapshot = {...legacy, awareness, goals:[...legacy.goals,
        {id:'reading', title:'整理读书笔记', status:'active'}, {id:'closed', title:'过去的目标', status:'completed'}]};
    await page.route('**/*', route => {
        const request = route.request();
        const url = new URL(request.url());
        const name = url.pathname;
        if (request.method() === 'POST' && url.origin === origin && name === '/v2/cognition/continuity/s1') {
            const {title, action, revision} = request.postDataJSON();
            assert.equal(action, 'confirm');
            assert.equal(revision, 1);
            Object.assign(snapshot.embodiment.experiences[0], {title, revision:2, state:'已确认'});
            return route.fulfill({json:{ok:true}});
        }
        if (request.method() === 'GET' && url.origin === origin) {
            if (name === '/v2/cognition/capabilities') {
                const items = snapshot.awareness.capabilities.map(item => ({...item,
                    evidence:['当前系统状态'],next_step:'执行时仍需核实授权'}));
                return route.fulfill({json:{items,checked_at:'2026-12-19T08:05:00Z'}});
            }
            if (name === '/v2/cognition/cameras') return route.fulfill({json:{supported:true, permission:'denied'}});
            if (name === '/v2/resources') return route.fulfill({json:{summary:'已配对书目设备 0 台', devices:[],
                pending:0, tools:['本机视频'], skills:[], installations:[]}});
            if (name === '/v2/home/desktop') return route.fulfill({json:{enabled:false,paused:true,
                summary:'已经接管',revision:3,completed:0,total:0,stage:''}});
            if (name === '/') return route.fulfill({path:path.join(root, 'index.html')});
            if (/^\/assets\/[\w.-]+$/.test(name)) return route.fulfill({path:path.join(root, path.basename(name))});
            if (name === '/auth/session') return route.fulfill({json:{authenticated:true}});
            if (name === '/v2/cards') return route.fulfill({json:[]});
            if (name === '/v2/stream') return route.fulfill({contentType:'text/event-stream', body:''});
            if (['/v2/capabilities','/v2/events/head'].includes(name)) return route.fulfill({json:{}});
            if (name === '/v2/cognition/snapshot') return route.fulfill({json:snapshot});
        }
        errors.push(request.method() + ' ' + request.url());
        return route.abort();
    });
    const button = name => page.getByRole('button', {name, exact:true});
    const fits = async () => assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'overflow at ' + width);
    const screenshot = async section => {
        if (process.env.FAIRY_UI_AUDIT_DIR) await page.screenshot({
            path:path.join(process.env.FAIRY_UI_AUDIT_DIR, 'mind-' + section + '-' + width + '.png'), fullPage:true, animations:'disabled'
        });
    };
    await page.goto(origin + '/#mind');
    await button('星图').waitFor();
    await button('认知与经验').click();
    const panel = page.locator('#mind-section-2');
    await button('在星图中查看手机定位').waitFor();
    const text = await panel.innerText();
    for (const line of ['心光', '心流', '安排晨间简报', '待补充', '已完成', '08:30', '经验与改进', '整理读书笔记',
        '回执 · 已核对建卡回执', '执行时仍需核实授权',
        '需授权', '城市天气', '授权', awareness.tasks[0].next_step, awareness.capabilities[0].detail,
        ...awareness.owner, ...awareness.environment, ...awareness.experiences]) assert.ok(text.includes(line), line);
    assert.ok(!text.includes('过去的目标'));
    assert.ok(!text.includes('最近核实过程'));
    assert.equal(await panel.getByRole('link', {name:'记忆审阅'}).getAttribute('href'), '#memories');
    await fits();
    const expectedColumns = width > 780 ? 2 : 1;
    assert.equal(await panel.evaluate(node => getComputedStyle(node).gridTemplateColumns.split(' ').length), expectedColumns);
    const smallTargets = root => root.locator('button,select,a,summary').evaluateAll(controls => controls
        .filter(c => c.getClientRects().length && (c.offsetWidth < 44 || c.offsetHeight < 44))
        .map(c => [c.className, c.innerText.slice(0,20), c.offsetWidth, c.offsetHeight]));
    if (width <= 780) assert.deepEqual(await smallTargets(panel), []);
    await screenshot('awareness');
    await button('只看待续').click();
    assert.ok((await panel.innerText()).includes('待补充'));
    assert.ok(!(await panel.innerText()).includes('已完成'));
    await page.getByLabel('按能力状态筛选').selectOption('需授权');
    assert.ok(!(await panel.innerText()).includes('Mac 桌面'));
    await panel.locator('.ability-description summary').click();
    assert.ok((await panel.innerText()).includes('城市天气'));
    await button('在星图中查看手机定位').click();
    assert.equal(await page.locator('.atlas-star').count(), 2);
    await button('返回全图').click();
    await page.getByLabel('查找星图节点').fill('手机定位');
    const detail = page.getByLabel('星图节点详情');
    assert.ok((await detail.innerText()).includes('本次尚未获得定位授权。'));
    await detail.getByRole('button', {name:'城市天气', exact:true}).click();
    assert.ok((await detail.innerText()).includes('只需城市'));
    await screenshot('atlas');
    await button('在四层中定位').click();
    const inspector = page.getByLabel('选中记录的详情');
    assert.ok((await inspector.innerText()).includes('只需城市'));
    assert.ok(!(await inspector.innerText()).includes('被引用'));
    await fits();

    snapshot = {...legacy, awareness, embodiment:{
        identity:'Fairy · 测试身份',host:'Darwin · arm64 · 8 核',state:'运行中',health:'可用内存 4096 MiB',
        senses:['iPhone 后置镜头 · 安静陪看'],tools:['视频副本'],
        goals:[{id:'g1',title:'每日新闻与气温简报',state:'待继续',revision:1,detail:'北京时间 09:00 · 还缺城市'}],
        experiences:[{id:'s1',title:'在书店看过《西风》',state:'待确认',detail:'iPhone 后置镜头',revision:1}]
    }};
    await page.reload();
    await button('认知与经验').click();
    const receipt = panel.locator('details').filter({hasText:'数据对比 · 来源不一致'});
    await receipt.locator('summary').click();
    const receiptText = await receipt.innerText();
    for (const label of ['检查条件 → 读取 → 核对来源','近期经验','备用方法','重新核实']) assert.ok(receiptText.includes(label),label);
    assert.ok(!receiptText.includes('hidden-query'));
    if (width <= 780) assert.deepEqual(await smallTargets(receipt), []);
    await fits();
    await button('检查 Mac 外接镜头').click();
    await page.getByText('请在 Mac 系统设置中允许 Fairy 使用摄像头。').waitFor();
    const summary = page.getByLabel('共同经历摘要');
    await summary.fill('书店里的《南风》');
    await button('确认记住').click();
    await button('保存修正').waitFor();
    assert.equal(await summary.inputValue(), '书店里的《南风》');
    await page.getByText('Mac 桌面、工具与协作',{exact:true}).click();
    await button('刷新资源').waitFor();
    await page.getByText('已配对书目设备 0 台',{exact:true}).waitFor();
    await fits();
    assert.ok(!(await panel.locator('.awareness-facts').innerText()).includes('测试身份'));
    await page.locator('.toast').first().waitFor({state:'hidden'});
    await screenshot('v19');
    const payload = '<img src=x onerror=alert(1)>' + 'a'.repeat(256);
    snapshot = {...legacy, awareness:{owner:[payload], environment:[payload], experiences:[payload],
        capabilities:[{key:'x', label:payload, state:'需核实', detail:payload, related:[payload]}],
        tasks:[{goal:payload, state:'受阻', next_step:payload, updated_at:'invalid'}]}};
    await page.reload();
    await button('认知与经验').click();
    assert.ok((await panel.innerText()).includes(payload));
    assert.ok(!(await panel.innerText()).includes('Invalid Date'));
    assert.equal(await page.locator('#content img').count(), 0);
    await fits();
    snapshot = {...legacy, awareness:{}, attention:{focus:null}};
    await page.reload();
    await button('认知与经验').click();
    assert.ok((await panel.innerText()).includes('暂无'));
    assert.equal(await panel.locator('.awareness-focus h3').innerText(), legacy.last_decision.focus);
    await fits();
    snapshot = legacy;
    await page.evaluate(() => window.dispatchEvent(new HashChangeEvent('hashchange')));
    await button('认知与经验').waitFor({state:'detached'});
    assert.equal(await button('星图').getAttribute('aria-pressed'), 'true');
    await button('四层与心流').click();
    await page.getByText('我想每天早上收到天气简报', {exact:true}).waitFor();
    await button('星图').click();
    assert.equal(await page.locator('.atlas-star').count(), 1);
    // Optionally replay a fixture generated by the test server on a disposable schema.
    if (process.env.FAIRY_MIND_TEST_SNAPSHOT) {
        snapshot = JSON.parse(fs.readFileSync(process.env.FAIRY_MIND_TEST_SNAPSHOT, 'utf8'));
        await page.reload();
        await button('认知与经验').click();
        const data = snapshot.awareness;
        await button('在星图中查看手机定位').waitFor();
        for (const proof of await panel.locator('.ability-description details').all()) {
            await proof.locator('summary').click();
        }
        const rendered = await panel.innerText();
        for (const line of [...data.owner, ...data.environment, ...data.experiences,
            ...data.capabilities.flatMap(c => [c.label, c.state, c.detail, ...c.related]),
            ...data.tasks.flatMap(t => [t.goal, t.state, t.next_step])]) assert.ok(rendered.includes(line), line);
        assert.equal(await panel.locator('.awareness-abilities li').count(), data.capabilities.length);
        await fits();
        await screenshot('snapshot');
        await button('在星图中查看手机定位').click();
        await detail.getByRole('button', {name:'城市天气'}).click();
        assert.ok((await detail.innerText()).includes('每日简报'));
        await fits();
        await screenshot('combinations');
    }
    assert.deepEqual(errors, []);
    await page.close();
    console.log('Mind • ' + width + ' ' + colorScheme + ' passed');
}

(async () => {
    const browser = await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE || undefined});
    try {
        await check(browser, 1440, 'light');
        await check(browser, 390, 'dark');
        await check(browser, 320, 'light');
    } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
