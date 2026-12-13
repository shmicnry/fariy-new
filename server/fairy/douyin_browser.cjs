'use strict';
// Single public post, disposable browser profile, no access to the owner's tabs.
const path = require('node:path');

function validPage(url) {
  return /^https:\/\/www\.douyin\.com\/(video|note)\/[0-9]{1,32}$/.test(url);
}

function allowed(raw, target, type, method) {
  if (method !== 'GET' || !validPage(target)) return false;
  if (type === 'document') return raw === target;
  let url;
  try { url = new URL(raw); } catch { return false; }
  if (url.protocol !== 'https:' || url.port || url.username || url.password) return false;
  if (type === 'script' && /^(lf-security(-backup)?\.bytegoofy\.com|lf-cdn-tos\.bytescm\.com|lf-(ucenter-web|rc[12])\.yhgfb-cn-static\.com)$/.test(url.hostname)) return true;
  if (!/(^|\.)(douyin\.com|douyinvod\.com|douyinpic\.com|douyinstatic\.com|byteimg\.com|bytednsdoc\.com|bytetos\.com|douyincdn\.com)$/.test(url.hostname)) return false;
  if (['xhr','fetch'].includes(type)) {
    return /^\/aweme\/v1\/web\/aweme\/detail\/?$/.test(url.pathname)
      ? url.searchParams.get('aweme_id') === target.split('/').at(-1)
      : /(^|\.)(douyinvod\.com|douyinpic\.com)$/.test(url.hostname);
  }
  return ['script','stylesheet','image','font','media'].includes(type);
}

function classify(text, ready) {
  if (/请完成验证|安全验证|验证码|拖动滑块|访问受限|操作频繁|验证后继续|captcha/i.test(text)) return 'verification';
  if (/扫码登录|登录后|请先登录|登录以|登录查看更多|sign in to|log in to/i.test(text)) return 'login';
  if (/作品已删除|页面不存在|内容暂不可见/.test(text)) return 'unavailable';
  return ready ? 'frame' : 'no_visual';
}

async function inspect(page, target) {
  const id = target.split('/').at(-1);
  for (let i = 0; i < 14; i++) {
    if (page.url() !== target) return {status:'mismatch'};
    const body = (await page.locator('body').innerText({timeout:1500})).slice(0, 8000);
    const gate = classify(body, false);
    if (gate !== 'no_visual') return {status:gate};
    const video = page.locator('video:visible');
    if (await video.count() === 1) {
      const check = el => {
        const r = el.getBoundingClientRect();
        const parent = el.closest('[data-aweme-id]');
        const center = document.elementFromPoint(r.left + r.width/2, r.top + r.height/2);
        const publicWork = parent?.dataset.awemeId ||
          (document.querySelector('link[rel="canonical"]')?.href === location.href ? location.pathname.split('/').pop() : null);
        return {ready:el.readyState >= 2 && el.videoWidth > 0 && el.videoHeight > 0,
                large:r.width >= 140 && r.height >= 140 && r.width <= 1600 && r.height <= 1200,
                visible:!!center && (center === el || el.parentElement.contains(center)), id:publicWork};
      };
      const state = await video.evaluate(check);
      if (state.id && state.id !== id) return {status:'mismatch'};
      if (state.id === id && state.ready && state.large && state.visible) {
        const image = await video.screenshot({type:'jpeg',quality:78,timeout:2000});
        const again = await video.evaluate(check);
        if (page.url() !== target || !again.ready || !again.visible || again.id !== id) return {status:'mismatch'};
        const status = classify(await page.locator('body').innerText({timeout:1500}), true);
        if (status !== 'frame') return {status};
        if (image.length > 2048 && image.length < 750000) return {status, image:image.toString('base64')};
      }
    }
    // A cover must be a visible, labelled image on the exact work, never an avatar or suggestion.
    if (i >= 10) {
      const cover = page.locator(`[data-aweme-id="${id}"] img[alt*="封面"]:visible`);
      if (await cover.count() === 1 && await cover.evaluate(el =>
        el.complete && el.naturalWidth >= 180 && el.width >= 160 && el.height >= 160 &&
        el.width <= 1600 && el.height <= 1200 && !el.closest('a'))) {
        const image = await cover.screenshot({type:'jpeg',quality:78,timeout:1800});
        if (page.url() !== target || await cover.count() !== 1) return {status:'mismatch'};
        const status = classify(await page.locator('body').innerText({timeout:1500}), true);
        if (status !== 'frame') return {status};
        if (image.length > 2048 && image.length < 750000) return {status:'cover',image:image.toString('base64')};
      }
    }
    await page.waitForTimeout(420);
  }
  return {status:'no_visual'};
}

async function read(target, dependency) {
  if (!validPage(target)) return {status:'mismatch'};
  const {chromium} = require(path.join(dependency,'node_modules','playwright-core'));
  const browser = await chromium.launch({
    executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    chromiumSandbox:true, headless:true, timeout:7000, args:['--mute-audio','--disable-background-networking'],
  });
  try {
    const context = await browser.newContext({
      serviceWorkers:'block',acceptDownloads:false,permissions:[],locale:'zh-CN',viewport:{width:1024,height:768},
    });
    const page = await context.newPage();
    await context.routeWebSocket('**/*', ws => ws.close());
    await context.route('**/*', route => {
      const r = route.request();
      return r.frame() === page.mainFrame() && allowed(r.url(),target,r.resourceType(),r.method())
        ? route.continue() : route.abort();
    });
    context.on('page', p => { if (p !== page) p.close().catch(()=>{}); });
    // A Playwright route alone only sees the start of a redirect chain.
    const session = await context.newCDPSession(page);
    const main = (await session.send('Page.getFrameTree')).frameTree.frame.id;
    session.on('Fetch.requestPaused', event => {
      const {requestId,request,frameId,resourceType} = event;
      const permit = frameId === main && allowed(request.url,target,resourceType.toLowerCase(),request.method);
      const action = permit ? session.send('Fetch.continueRequest',{requestId})
        : session.send('Fetch.failRequest',{requestId,errorReason:'BlockedByClient'});
      action.catch(()=>{});
    });
    await session.send('Fetch.enable',{patterns:[{urlPattern:'http*'}]});
    const response = await page.goto(target,{timeout:7000,waitUntil:'domcontentloaded'});
    if (!response || !response.ok()) return {status:'unavailable'};
    return await inspect(page,target);
  } finally { await browser.close(); }
}

if (require.main === module) {
  read(process.argv[2],process.argv[3]).catch(()=>({status:'unavailable'}))
    .then(result => process.stdout.write(JSON.stringify(result)));
}
module.exports = {validPage, allowed, classify, inspect};
