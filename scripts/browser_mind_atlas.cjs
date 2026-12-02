// Isolated real-renderer regression; no running Fairy service or owner data required.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const root = path.resolve(__dirname, '../apps/web');
(async () => {
    const browser = await chromium.launch({executablePath: process.env.CHROME_EXECUTABLE || undefined});
    try {
        const page = await browser.newPage({viewport:{width:390, height:844}});
        const base = 'http://atlas.test';
        await page.route(base + '/**', route => {
            const name = new URL(route.request().url()).pathname;
            if (['/mind-atlas.js','/mind-atlas.css'].includes(name)) {
                return route.fulfill({path:path.join(root, name.slice(1))});
            }
            return route.fulfill({contentType:'text/html', body:'<meta charset="utf-8"><link rel="stylesheet" href="/mind-atlas.css"><main></main>'});
        });
        await page.goto(base);
        await page.evaluate(async () => {
            const {mountMindAtlas} = await import('/mind-atlas.js');
            const data = {sources:[{id:'origin', kind:'evidence', title:'测试原文'}],
                memories:[{id:'m', text:'先看例子', source_ids:['origin'], subject:'owner'}],
                courses:[{id:'course', title:'课程甲', source_ids:[]}]};
            mountMindAtlas(document.querySelector('main'), data, {
                readSource:async id=>{if (id!=='origin') throw Error('unexpected source'); return '核对过的原文';}
            });
        });
        assert.equal(await page.locator('.atlas-star').count(),4);
        for(const width of [1440,390]){
            await page.setViewportSize({width,height:844});
            const expand=page.getByRole('button',{name:'铺满窗口'});
            await expand.click();
            const dialog=page.getByRole('dialog',{name:'识海星图'});
            const bounds=await dialog.boundingBox();
            assert.ok(bounds.width>=width-1 && bounds.height>=843);
            for(let i=0;i<6;i++)await dialog.getByLabel('放大星图').click();
            assert.ok(await dialog.getByLabel('放大星图').isDisabled());
            assert.equal(await dialog.getByLabel('恢复原始比例').innerText(),'250%');
            assert.ok(await dialog.locator('.atlas-viewport').evaluate(v=>
                v.scrollWidth>=v.clientWidth*2.4 && v.scrollHeight>=v.clientHeight*2.4 && v.scrollLeft>0));
            await dialog.getByLabel('缩小星图').click();
            await dialog.getByLabel('恢复原始比例').click();
            assert.ok(await dialog.getByLabel('缩小星图').isDisabled());
            await page.keyboard.press('Escape');
            assert.equal(await dialog.count(),0);
            assert.ok(await expand.evaluate(b=>b===document.activeElement));
        }
        await page.locator('.atlas-star').filter({has:page.getByText('先看例子',{exact:true})}).click();
        await page.getByRole('button',{name:'聚焦这些关联'}).click();
        assert.equal(await page.locator('.atlas-star').count(),3);
        await page.getByRole('button',{name:'查看原文',exact:true}).click();
        assert.equal(await page.locator('.atlas-evidence blockquote').innerText(),'核对过的原文');
        await page.getByRole('button',{name:'返回全图'}).click();
        await page.getByRole('button',{name:'分层目录'}).click();
        assert.equal(await page.locator('.atlas-list-heading').count(),4);
        await page.getByLabel('查找星图节点').fill('不存在');
        await page.getByText('没有匹配的节点').waitFor();
        assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1));
        console.log('Atlas: real nodes, neighbours, source, layers, empty results and mobile bounds passed.');
    } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1});
