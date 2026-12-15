// Intercept every request, including the app shell. No service, account or external site is used.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const output = process.env.FAIRY_SCREENSHOTS || '/private/tmp/fairy16-web';
const web = path.join(__dirname, '../apps/web');
const sample = {
    id:'briefing',status:'completed',hidden_roles:['user'],model_route:{provider:'initiative',trigger:'news_brief'},
    reply:'每日简报\n西部天文台开放新一轮观测申请\n沿海湿地保护区启动候鸟调查',
    dynamic_card:{
        title:'早间简报 · 12 月 15 日',family:'briefing',version:1,revision:0,style:'standard',
        actions:['copy','speak','share','favorite','feedback'],
        blocks:[
            {kind:'text',text:'今天的两条消息，分别关注天文观测和湿地保护。'},
            {kind:'article',title:'西部天文台开放新一轮观测申请',text:'中国新闻网 · 07:20',
                url:'https://www.chinanews.com.cn/gn/2026/12-15/12345678.shtml'},
            {kind:'article',title:'沿海湿地保护区启动候鸟调查',text:'央视网 · 07:45',
                url:'https://news.cctv.com/2026/12/15/ARTI12345678901234567890261215.shtml'},
            {kind:'details',title:'来源说明',text:'按发布时间整理，内容尚未经独立核实。'},
        ],
    },
};
const research = {...sample, id:'research',reply:'原文：本周三项观测任务已完成两项。',hidden_roles:[],model_route:null,
    dynamic_card:{...sample.dynamic_card,title:'研究进度',family:'custom_study',blocks:[
        {kind:'metrics',rows:[['观测任务','3 项'],['采集记录','120 份'],['待复核','4 份']]},
        {kind:'progress',values:[67],title:'本周任务进度'},
        {kind:'trend',values:[11,24,18,23,22,31,35],title:'每日采集量',text:'12 月 9 日至 15 日，单位为份。'},
    ]}};
const complex = {...research, id:'long',dynamic_card:{...research.dynamic_card,style:'expanded',title:'观测行程安排',blocks:[
    {kind:'heading',text:'携带物品'}, {kind:'list',items:['雨具','移动电源']},
    {kind:'timeline',title:'出发时间',items:['09:00 从车站出发','10:10 领取通行证']},
    {kind:'table',title:'行程分工',rows:[['人员','负责区域','所需时间','集合点','备注'],['甲','北区','半小时','门口','<b>测试</b>']]},
    {kind:'quote',text:'遇雨顺延。'},
]}};
const bad = {...research,id:'damaged',reply:'完整文本保留',dynamic_card:{...sample.dynamic_card,
    blocks:[{...sample.dynamic_card.blocks[1],url:'https://www.chinanews.com.cn.invalid/'}]}};

(async () => {
    fs.mkdirSync(output,{recursive:true});
    const browser = await chromium.launch({headless:true,...(process.env.CHROME_EXECUTABLE ? {executablePath:process.env.CHROME_EXECUTABLE} : {})});
    const errors = [];
    try {
        const page = await browser.newPage({viewport:{width:1440,height:1080}, serviceWorkers:'block', reducedMotion:'reduce'});
        page.setDefaultTimeout(5000);
        page.on('pageerror',error => errors.push(error.message));
        const calls = [];
        let turns = [sample];
        await page.addInitScript(() => {
            Object.defineProperty(navigator,'share',{value:async data => { window.shared = data; }});
            Object.defineProperty(navigator,'clipboard',{value:{writeText:async text => { window.copied = text; }}});
            Object.defineProperty(window,'speechSynthesis',{value:{
                speak(phrase) { window.speech = phrase.text; phrase.onstart(); },
                cancel() { window.speech = null; },
            }});
        });
        await page.route('**/*',async route => {
            const req = route.request();
            const url = new URL(req.url());
            const key = url.pathname;
            if (url.origin !== 'https://fairy.test') return route.abort();
            if (key === '/') return route.fulfill({path:path.join(web,'index.html')});
            if (/^\/assets\/[\w.-]+$/.test(key)) return route.fulfill({path:path.join(web,path.basename(key))});
            if (key === '/v2/stream') return route.fulfill({contentType:'text/event-stream',body:': ok\n\n'});
            const fixtures = {'/auth/session':{authenticated:true},'/v2/events/head':{seq:1},'/v2/capabilities':{},
                '/v2/cards':[], '/v2/voice/status':{},'/v2/models/config':{ollama_model:'本地测试'},'/v2/card-templates':[],
                '/v2/turns':turns};
            if (req.method() === 'GET' && Object.hasOwn(fixtures,key)) return route.fulfill({json:fixtures[key]});
            if (req.method() !== 'GET') {
                const body = req.postDataJSON();
                calls.push({key,body,id:req.headers()['idempotency-key']});
                if (key === '/v2/turns') {
                    const turn = {...research,text:body.text};
                    turns = [...turns,turn];
                    return route.fulfill({json:turn});
                }
                if (key === '/v2/sessions/legacy/messages/briefing-assistant') return route.fulfill({json:body});
                if (key === '/v2/dynamic-cards/briefing/feedback') return body.revision
                    ? route.fulfill({status:409,json:{detail:'stale'}})
                    : route.fulfill({json:{message:'后续简报将采用精简样式。',revision:1}});
            }
            errors.push('Unexpected request ' + key);
            return route.fulfill({status:404,json:{}});
        });
        const open = async () => {
            await page.goto('about:blank');
            await page.goto('https://fairy.test/#chat');
            await page.locator('.conversation').first().waitFor();
            await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        };
        const shot = async name => page.screenshot({path:path.join(output,name + '.png')});
        const button = name => page.getByRole('button',{name,exact:true});
        const fit = async () => assert.deepEqual(await page.evaluate(() =>
            [document.documentElement,...document.querySelectorAll('.conversation-scroll,.dynamic-card')]
                .filter(node => node.scrollWidth > node.clientWidth + 1).map(node => [node.className,node.clientWidth,node.scrollWidth])),[]);
        const titleVisible = async () => assert.ok(await page.locator('.conversation-scroll').evaluate(area =>
            area.querySelector('.dc-header').getBoundingClientRect().top >= area.getBoundingClientRect().top - 1),
            'A new card should start at its heading');
        await open();
        await fit();
        await shot('briefing');
        assert.equal(await page.locator('.dc-article[rel="noopener noreferrer"]').count(),2);
        await button('查看原文').click();
        assert.equal(await page.locator('.dc-original').innerText(),sample.reply);
        assert.ok(!await page.locator('.dc-body').isVisible());
        await button('查看卡片').click();
        await button('复制').click();
        assert.equal(await page.evaluate(() => window.copied),sample.reply);
        await button('分享').click();
        assert.equal(await page.evaluate(() => window.shared.text),sample.reply);
        await button('朗读').click();
        assert.equal(await page.evaluate(() => window.speech),sample.reply);
        await page.locator('.dc-actions').getByText('停止朗读').click();
        assert.equal(await page.evaluate(() => window.speech),null);
        await button('收藏').click();
        await button('取消收藏').click();
        await page.getByText('调整样式').focus();
        await page.keyboard.press('Enter');
        await button('更精简').click();
        await page.getByText('后续简报将采用精简样式。').waitFor();
        await page.getByText('调整样式').click();
        await button('撤销上次调整').click();
        await page.getByText(/样式已更新/).waitFor();
        assert.deepEqual(calls.slice(-2).map(c => c.body),[{action:'compact',revision:0},{action:'undo',revision:1}]);
        assert.ok(calls.every(c => c.id) && new Set(calls.map(c => c.id)).size === calls.length);
        await page.getByPlaceholder('给 Fairy 发消息').fill('本周研究进度如何？');
        await button('发送').click();
        await page.getByText('研究进度',{exact:true}).waitFor();
        assert.equal(await page.locator('.dynamic-card').count(),2);
        await page.locator('.dynamic-card').first().getByText('朗读',{exact:true}).click();
        assert.equal(await page.evaluate(() => window.speech),sample.reply);
        await page.locator('.dynamic-card').last().getByText('朗读',{exact:true}).click();
        assert.equal(await page.evaluate(() => window.speech),research.reply);
        turns = [research];
        await page.emulateMedia({colorScheme:'dark'});
        await open();
        await fit();
        await shot('metrics-dark');
        await page.setViewportSize({width:390,height:844});
        turns = [sample];
        await open();
        await shot('mobile-dark');
        await titleVisible();
        await fit();
        await page.emulateMedia({colorScheme:'light'});
        await page.getByText('调整样式').click();
        await page.waitForFunction(() => {
            const menu = document.querySelector('.dc-feedback[open]');
            return menu && menu.getBoundingClientRect().bottom <= menu.closest('.conversation-scroll').getBoundingClientRect().bottom + 1;
        });
        await fit();
        await shot('mobile-feedback');
        await page.setViewportSize({width:320,height:740});
        turns = [bad,complex];
        await open();
        await page.getByText('完整文本保留').waitFor();
        assert.equal(await page.locator('.dc-article, .dc-table b').count(),0);
        assert.equal(await page.locator('.dc-scroll th').count(),5);
        await titleVisible();
        await page.locator('.dc-scroll').scrollIntoViewIfNeeded();
        await shot('narrow-table');
        await fit();
        const stories = Array.from({length:5}, (_,i) => ({...sample.dynamic_card.blocks[1],
            title:['西部天文台开放新一轮观测申请','沿海湿地保护区启动候鸟调查','长江流域新增水质监测站','科普展览走进社区','城市图书馆延长开放时间'][i],
            url:'https://www.chinanews.com.cn/gn/2026/12-15/' + (12000000+i) + '.shtml'}));
        turns = [{...sample,dynamic_card:{...sample.dynamic_card,title:'每日简报',style:'compact',
            blocks:[{kind:'text',text:'5 条报道标题，尚未独立核实。'},...stories]}}];
        await page.setViewportSize({width:430,height:980});
        await open();
        const more = page.getByText('其余 2 条报道');
        assert.equal(await page.getByRole('link').and(page.locator('.dc-article')).count(),3);
        await page.locator('.dynamic-card').screenshot({path:path.join(output,'compact-briefing.png')});
        await more.focus();
        await page.keyboard.press('Enter');
        assert.equal(await page.getByRole('link').and(page.locator('.dc-article')).count(),5);
        assert.equal(await page.locator('.dc-article').last().getAttribute('href'), stories[4].url);
        await button('查看原文').click();
        await button('查看卡片').click();
        assert.equal(await page.getByRole('link').and(page.locator('.dc-article')).count(),5);
        await fit();
        assert.deepEqual(errors,[]);
        console.log('Dynamic cards verified with synthetic data. Screenshots in ' + output);
    } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
