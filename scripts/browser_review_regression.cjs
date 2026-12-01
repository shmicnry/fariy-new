// Isolated browser clock and transport fixtures, using the real web entry point.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const web = path.join(__dirname, '../apps/web');
const base = 'http://localhost:18879';
const day = 86400000;
const epoch = Date.UTC(2030, 0, 1);

(async () => {
    const browser = await chromium.launch({
        executablePath: process.env.CHROME_EXECUTABLE || undefined,
        args: ['--mute-audio', '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'],
    });
    try {
        const page = await browser.newPage({permissions:['microphone'], serviceWorkers:'block'});
        let loggedIn = true;
        let unavailableTransfers = false;
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        await page.addInitScript(initial => {
            let now = initial;
            Date.now = () => now;
            const realTimer = window.setTimeout.bind(window);
            const realClear = window.clearTimeout.bind(window);
            const timers = new Map();
            let id = -1;
            window.setTimeout = (fn, delay, ...args) => {
                if (delay < 86400000 || !Number.isFinite(delay)) return realTimer(fn, delay, ...args);
                const key = id--;
                timers.set(key, {fn, due:now + delay});
                return key;
            };
            window.clearTimeout = key => timers.delete(key) || realClear(key);
            window.advanceDays = days => {
                now = initial + days * 86400000;
                for (const [key,timer] of [...timers]) {
                    if (timer.due <= now) { timers.delete(key); timer.fn(); }
                }
            };
            window.reminderCount = () => timers.size;
        }, epoch);
        await page.route(base + '/**', async route => {
            const pathname = new URL(route.request().url()).pathname;
            if (pathname === '/' || pathname.startsWith('/assets/')) {
                const name = pathname === '/' ? 'index.html' : path.basename(pathname);
                if (!fs.existsSync(path.join(web, name))) return route.fulfill({status:404});
                return route.fulfill({path:path.join(web, name)});
            }
            if (pathname === '/v2/stream') return route.fulfill({contentType:'text/event-stream', body:': heartbeat\n\n'});
            if (pathname === '/v2/devices' && unavailableTransfers) {
                return route.fulfill({status:503,json:{detail:'service_unavailable'}});
            }
            if (pathname === '/auth/logout') loggedIn = false;
            const stubs = {
                '/auth/session':{authenticated:loggedIn,setup_required:false}, '/auth/logout':{},
                '/v2/capabilities':{}, '/v2/events/head':{seq:0}, '/v2/devices':[],
                '/v2/duplex/status':{}, '/v2/duplex/works':[],
                '/v2/cards':[60,120].map(days=>({id:String(days),title:'Card '+days,remind_at:new Date(epoch + days*day).toISOString()}))
            };
            return route.fulfill({json:stubs[pathname] || []});
        });
        let socket;
        const acks = new Map();
        await page.routeWebSocket('**/v2/duplex/ws', ws => {
            socket = ws;
            ws.onMessage(raw => {
                if (typeof raw !== 'string') return;
                const msg = JSON.parse(raw);
                if (msg.type === 'auth') ws.send(JSON.stringify({type:'ready',state:'idle'}));
                if (msg.type === 'playback_ack') acks.set(msg.playback_id,msg);
            });
        });
        await page.goto(base + '/#duplex');
        await page.getByRole('button',{name:'开始对话',exact:true}).click();
        await page.getByRole('button',{name:'结束对话',exact:true}).waitFor();
        for (const [id,audio,outcome] of [['missing',null,'displayed'],['invalid','%%%','failed'],['decode','YWJj','failed']]) {
            socket.send(JSON.stringify({type:'speech',item_id:id,playback_id:id,kind:'work',seq:0,text:id,audio_base64:audio}));
            for (let i=0; i<100 && !acks.has(id); i++) await new Promise(resolve=>setTimeout(resolve,20));
            assert.equal(acks.get(id)?.played,false,id);
            assert.equal(acks.get(id)?.outcome,outcome,id);
        }
        const notices = () => page.evaluate(()=>JSON.parse(localStorage.getItem('fairy.notifications.v1')));
        await page.waitForFunction(()=>window.reminderCount()===2);
        await page.evaluate(()=>window.advanceDays(25));
        assert.equal((await notices()).length,0);
        await page.evaluate(()=>window.advanceDays(60));
        await page.waitForFunction(()=>JSON.parse(localStorage.getItem('fairy.notifications.v1')).length===1);
        assert.match((await notices())[0].text,/Card 60/);
        await page.getByRole('button',{name:'退出登录',exact:true}).click();
        await page.getByRole('button',{name:'登录',exact:true}).waitFor();
        assert.equal(await page.evaluate(()=>window.reminderCount()),0);
        await page.evaluate(()=>window.advanceDays(121));
        assert.equal((await notices()).length,1);
        loggedIn = true;
        unavailableTransfers = true;
        await page.addInitScript(() => Object.defineProperty(window, 'localStorage', {
            get() { throw new DOMException('Disabled for this test', 'SecurityError'); }
        }));
        await page.goto(base + '/?retry=1#devices');
        await page.getByRole('heading',{name:'页面加载失败'}).waitFor();
        unavailableTransfers = false;
        await page.getByRole('button',{name:'重新加载本页'}).click();
        await page.locator('#pageFinder').click();
        await page.getByRole('button',{name:'本页目录'}).click();
        await page.getByLabel('本页内容').fill('发送文件');
        await page.getByLabel('本页内容').press('Enter');
        assert.ok(await page.getByRole('heading',{name:'发送文件'}).evaluate(e=>e===document.activeElement));
        assert.equal(await page.locator('.page-load-error').count(),0);
        assert.deepEqual(errors,[]);
        console.log('Passed audio acknowledgements, long reminders, logout cleanup, storage denial, page retry and keyboard jump.');
    } finally { await browser.close(); }
})().catch(err=>{console.error(err);process.exitCode=1;});
