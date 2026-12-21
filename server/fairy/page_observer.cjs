'use strict';
const path = require('node:path');
const {install,proxy} = require('./public_network.cjs');

function snapshot(guardOnly=false) {
  const text = e => (e.innerText || '').trim().replace(/[ \t]+/g,' ');
  const visible = e => e.checkVisibility({opacityProperty:true,visibilityProperty:true}) && e.getClientRects().length;
  const nodes = q => Array.from(document.querySelectorAll(q)).slice(0,3000).filter(visible);
  const body = text(document.body).slice(0,30000);
  // Mislabelled UTF-8 can hide a gate behind mojibake. Only use this second
  // representation to stop, never to reinterpret content as evidence.
  function gate(pattern) {
    if (pattern.test(body)) return true;
    if (!/^(gbk|gb18030|big5|windows-1252)$/i.test(document.characterSet)) return false;
    const bytes = new TextEncoder(), decoder = new TextDecoder(document.characterSet);
    return (pattern.source.match(/[一-鿿]{4,}/g)||[]).some(word =>
      body.includes(decoder.decode(bytes.encode(word))));
  }
  if (gate(/人机验证|请完成验证|拖动滑块|安全验证|verify you are human|captcha/i) ||
      nodes('iframe[src*=captcha]').length) return {blocked:true,gate:'verification'};
  if (gate(/请先登录|登录(?:后|才|后才|即可|可)(?:可)?查看(?:余票|价格|票价|报价|库存|详情|内容)|登录后查看|sign in to continue/i) ||
      nodes('input[type=password]').length) return {blocked:true,gate:'login'};
  if (gate(/访问受限|access denied/i)) return {blocked:true};
  if (gate(/需授权后查看|请先授权|permission required/i)) return {blocked:true,gate:'permission'};
  const busy=!!nodes('[aria-busy=true],[role=progressbar]').length || /正在加载|正在搜索|查询中[.…]/.test(body);
  // During a table traversal only the gate and loading state are needed.
  // Do not read input values or enumerate price candidates on every pass.
  if(guardOnly===true)return {busy};
  const fields = nodes('input[type=text],input:not([type]),input[type=date],input[type=search],select,[aria-selected=true],[aria-current=date]')
    .filter(e=>!/(?:password|username|tel|email|one-time-code)/i.test(e.autocomplete || ''))
    .map(e => String(e.value || text(e)).trim().slice(0,80)).filter(Boolean).slice(0,20);
  const rows = new Set(), seen = new Set();
  const calendar = /^(?:\d{4}[-年/.])?\d{1,2}[-月/.]\d{1,2}日?\s*(?:(?:周|星期)[一二三四五六日天])?\s*(?:[￥¥]\s*\d+|\d+元)起?$/;
  // The pager may contain an entire year of prices. It is not a result list.
  const candidates = nodes('button,[role=button],tr,li,article,[role=row],[role=listitem],a[href],strong,em,dd');
  const money = document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
  for (let i=0; i<16000 && money.nextNode(); ++i) {
    const el = money.currentNode.parentElement;
    if (/[¥￥]|\d\s*元/.test(money.currentNode.data) && el && visible(el)) candidates.push(el);
  }
  // Start at semantic result controls or list entries and find their nearest priced group.
  for (const node of candidates) {
    for (let e=node, depth=0; e && depth<8; e=e.parentElement,depth++) {
      if (seen.has(e)) break;
      seen.add(e);
      const s = text(e);
      if (calendar.test(s)) break;
      if (s.length>420) break;
      if (s.length>=8 && /[¥￥]\s*\d|\d\s*元/.test(s) &&
          (/\d{1,2}:\d\d/.test(s) || /^(TR|ARTICLE|LI)$/.test(e.tagName) || e.matches('[role=row],[role=listitem]'))) {
        rows.add(s);
        break;
      }
    }
    if (rows.size>=200) break;
  }
  return {title:document.title.slice(0,200), fields, rows:[...rows].sort((a,b)=>Number(/\d:\d\d/.test(b))-Number(/\d:\d\d/.test(a))).slice(0,50),
    body:body.slice(0,9000),
    busy};
}

async function stable(page, limit, before, article=false) {
  let last, repeats = 0, value;
  const end = Date.now()+limit;
  do {
    value = await page.evaluate(snapshot);
    if (value.blocked) return value;
    const signature = JSON.stringify([page.url(),value.fields,article ? value.body : value.rows]);
    if (last === signature && !value.busy && (article ? value.body.length>60 : value.rows.length) && (!before || JSON.stringify(value.rows)!==before)) {
      if (++repeats >= 3) return {...value, stable:true};
    } else repeats = 0;
    last = signature;
    await page.waitForTimeout(350);
  } while (Date.now()<end);
  return {...value,stable:false};
}

async function choose(page, day) {
  const [y,m,d] = day.split('-');
  const pattern = new RegExp('^(?:'+y+'[-/.年])?0?'+Number(m)+'[-/.月]0?'+Number(d)+'日?(?:\\s*(?:周|星期)[一二三四五六日天])?$');
  const target = page.getByText(pattern).filter({visible:true});
  if (await target.count() !== 1) return false;
  const handle = await target.elementHandle({timeout:700});
  if (!await handle.evaluate(e => !e.closest('form,a,input,[disabled],[aria-disabled=true],[contenteditable]') &&
      !/提交|购买|预订|支付|下单|book|buy/i.test(e.closest('button,[role=button]')?.innerText || ''))) return false;
  if (!pattern.test((await handle.innerText()).trim()) || (await page.evaluate(snapshot)).blocked) return false;
  await handle.click({timeout:1100});
  return true;
}

async function explore(page, {url, corrected, day, methods, article, lesson, visible, documents}) {
  let gate;
  const go = async dest => {
    const response = await page.goto(dest,{waitUntil:'domcontentloaded',timeout:lesson && !article ? 13000 : 8500});
    if (response?.status()===401) gate='login';
    return response?.ok();
  };
  const attempts = [];
  const initial = corrected && methods[0]==='parameter' ? corrected : url;
  let loaded, recovered=false;
  try { loaded=await go(initial); }
  catch (error) {
    // One retry only before the first public document commits. Never replay
    // a search, a consent gate, a redirect or an uncertain control action.
    if (!lesson || lesson.price || article || corrected || !visible ||
        !['about:blank','chrome-error://chromewebdata/'].includes(page.url()) ||
        !/net::ERR_(?:CONNECTION_(?:CLOSED|RESET)|TIMED_OUT|NETWORK_CHANGED)\b/.test(error.message))throw error;
    // Chrome commits its local error document asynchronously. A second
    // navigation before that commit is itself cancelled by chrome-error.
    if(page.url()==='about:blank' && page.waitForURL)
      await page.waitForURL('chrome-error://chromewebdata/',{timeout:600,waitUntil:'commit'}).catch(()=>{});
    if(!['about:blank','chrome-error://chromewebdata/'].includes(page.url()))throw error;
    loaded=await go(initial);
    recovered=true;
  }
  if (!loaded) return {blocked:true,gate,attempts};
  if (lesson && visible && !corrected && !article) {
    try {
      const catalogue=await require('./web_lesson.cjs').discover(page,lesson,snapshot,documents);
      if(recovered && catalogue.rows?.length)catalogue.reconciled=true;
      if (catalogue.blocked) return {...catalogue,attempts};
      if (catalogue.rows?.length && (catalogue.url===new URL(url).href || documents?.has(catalogue.url))) return {catalogue,attempts,diagnosis:catalogue.diagnosis};
      if(!lesson.price || catalogue.used?.length || page.url()!==new URL(url).href || catalogue.diagnosis==='conflict' || catalogue.diagnosis==='scope_changed')
        return {attempts,diagnosis:catalogue.diagnosis||'unconfirmed'};
    }catch {return {attempts,diagnosis:'unconfirmed'}}
  }
  let first = await stable(page,initial===url && corrected ? 1900 : 6500, null, article);
  if (first.blocked) return {...first, attempts};
  if (!corrected) return {attempts:[{key:'observe', ...first, url:page.url()}]};
  for (const key of methods) {
    const fresh = await page.evaluate(snapshot);
    if (fresh.blocked) return {...fresh,attempts};
    if (key === 'calendar') {
      if (page.url() !== new URL(url).href) continue;
      try {
        if (!await choose(page,day)) continue;
      } catch {
        // Detached before actionability. Do not click a replacement by position.
        if (page.url() !== new URL(url).href) return {attempts};
        continue;
      }
    } else if (key === 'parameter') {
      if (initial!==corrected && !await go(corrected)) return {blocked:true,gate,attempts};
    } else continue;
    const result = key==='parameter' && initial===corrected ? first :
      await stable(page,6500,key==='calendar' ? JSON.stringify(first.rows) : null);
    if (result.blocked) return {...result, attempts};
    attempts.push({key,...result,url:page.url()});
    if (result.stable && result.fields.some(x => x.includes(day)) && page.url() === new URL(corrected).href) break;
    if (key==='parameter' && methods.at(-1)==='calendar') {
      if (!await go(url)) return {blocked:true,gate,attempts};
      first = await stable(page,1700);
      if (first.blocked) return {...first,attempts};
    }
  }
  return {attempts};
}

async function interact(page, args, network, ask) {
  const result = await explore(page,args);
  const expected = new URL(args.corrected || args.url).href;
  if (!result.gate || !ask || !args.visible || page.url()!==expected) return result;
  // Only a confirmed, site-presented gate can suspend this browser. No automation
  // or examination of the page until an explicit, single-use owner reply.
  network.manual = true;
  let resume;
  try { resume = await ask(result.gate, page); }
  finally { network.manual = false; }
  if (!resume || page.isClosed() || page.url()!==expected) return {blocked:true,attempts:[]};
  const view = await stable(page,6500,null,args.article);
  if (view.blocked || page.url()!==expected) return {blocked:true,attempts:[]};
  // Never return the post-handoff page body, cookies, or editable account fields.
  delete view.body;
  if (args.article) {
    // Restrict post-login extraction to a single public article, never account chrome.
    const articles = page.locator('article:visible');
    if (await articles.count()!==1) return {attempts:[]};
    const excerpt = (await articles.innerText({timeout:1000})).trim().slice(0,1200);
    if (page.url()!==expected || /密码|验证码|账户|手机号|@|\d{7,}/.test(excerpt)) return {attempts:[]};
    return {attempts:[{key:'resume',url:expected,stable:view.stable,excerpt}]};
  }
  view.fields = view.fields.filter(f=>!/@|\\d{7,}/.test(f));
  return {attempts:[{key:'resume',...view,url:expected}]};
}

async function run(runtime, args, ask) {
  const {chromium} = require(path.join(runtime,'node_modules','playwright-core'));
  const network = await proxy();
  let browser;
  try {
    browser = await chromium.launch({
      executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
      headless:args.visible!==true,chromiumSandbox:true,timeout:6500,
      args:['--disable-background-networking','--disable-quic','--mute-audio',
      '--force-webrtc-ip-handling-policy=disable_non_proxied_udp','--proxy-server='+network.address,'--proxy-bypass-list=<-loopback>']
    });
    if (args.timetable && args.visible) {
      return await require('./timetable.cjs').read(browser, network, args.timetable,
        snapshot, args.hints);
    }
    const ctx = await browser.newContext({serviceWorkers:'block',acceptDownloads:false,permissions:[],locale:'zh-CN'});
    const page = await ctx.newPage();
    page.on('dialog', d=>d.dismiss().catch(()=>{}));
    args.documents=new Set([args.url,args.corrected].filter(Boolean).map(s=>new URL(s).href));
    await install(ctx,page,new URL(args.url),args.documents, network, args.visible===true);
    try {
      return await interact(page,args,network,ask);
    } catch (error) {
      if (network.redirected) return {redirected:true, attempts:[]};
      throw error;
    }
  } finally { network.close(); await browser?.close(); }
}
module.exports = {run,explore,snapshot,interact,discover:require('./web_lesson.cjs').discover};
if (require.main === module && process.argv[3]==='--interactive') {
  const lines = require('node:readline').createInterface({input:process.stdin});
  const input = lines[Symbol.asyncIterator]();
  const send = result=>process.stdout.write(JSON.stringify(result)+'\n');
  const ask = (gate,page)=>new Promise(resolve=>{
    const timer = setTimeout(()=>resolve(false),180000);
    const finish = ok=>{clearTimeout(timer);resolve(ok);};
    page.once('close',()=>finish(false));
    send({blocked:true,gate,waiting:true,attempts:[]});
    input.next().then(line=>finish(line.value==='resume'),()=>finish(false));
  });
  input.next().then(line=>run(process.argv[2],JSON.parse(line.value),ask))
    .then(send,()=>{process.exitCode=1;}).finally(()=>{lines.close();process.stdin.destroy();});
} else if (require.main === module) {
  run(process.argv[2],JSON.parse(require('node:fs').readFileSync(0,'utf8')))
    .then(data=>process.stdout.write(JSON.stringify(data))).catch(()=>{process.exitCode=1;});
}
