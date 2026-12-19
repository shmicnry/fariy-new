// A real browser with all network requests fulfilled from this test only.
'use strict';
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const {explore} = require('../server/fairy/page_observer.cjs');
const {randomUUID} = require('node:crypto');

async function run() {
  const browser = await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,
    headless:true, chromiumSandbox:true, args:['--disable-background-networking','--no-proxy-server']});
  try {
    for (const mode of ['calendar','parameter','stale','ambiguous','blocked','article','learned','crowded']) {
      const ctx = await browser.newContext({serviceWorkers:'block',permissions:[],acceptDownloads:false});
      const page = await ctx.newPage();
      const day = '2027-04-02', url = 'https://'+randomUUID()+'.example/events?slot=2027-04-01';
      const corrected = url.replace('04-01','04-02');
      const requests = [], events = [];
      page.on('console',m=>events.push(m.text()));
      await ctx.route('**/*',async route=>{
        const link = route.request().url();
        requests.push(link);
        const isGoal = link===corrected;
        if (![url,corrected].includes(link)) return route.abort();
        const body = '<title>春季展览</title><input value="甲馆"><input value="乙厅">'+
          '<input id="slot" value="'+(isGoal?day:'2027-04-01')+'">'+
          (mode==='blocked' ? '<p>请先登录</p>' : '')+
          (mode==='parameter' ? '' : '<button id="next">04-02 周五</button>')+
          (mode==='ambiguous' ? '<button>04-02 周五</button>' : '')+
          (mode==='crowded'?Array.from({length:120},(_,i)=>'<li>04-02 周五 ¥'+(100+i)+'</li>').join(''):'')+
          '<p>日历 ¥8</p><article id="result">09:00 旧记录 9元</article>'+
          '<button onclick="console.log(\'unsafe\')">立即购买</button>'+
          '<script>function update(){result.setAttribute("aria-busy","true");setTimeout(()=>{'+
          'result.innerText="09:15 甲馆 乙厅 ￥66 起"; result.removeAttribute("aria-busy")},480)};'+
          (isGoal?'update();':'')+
          (mode==='article'?'setTimeout(()=>result.innerText="合成材料".repeat(40),250);':'')+
          'if(document.getElementById("next")) next.onclick=()=>{console.log("selected");'+
          'slot.value="2027-04-02";history.replaceState(null,"","?slot=2027-04-02");'+
          (mode==='stale'?'':'update();')+'};</script>';
        await route.fulfill({status:200,contentType:'text/html; charset=utf-8',body});
      });
      const out = await explore(page,{url,day,corrected:mode==='article'?null:corrected,
        methods:mode==='learned'?['parameter','calendar']:['calendar','parameter'],article:mode==='article'});
      assert(!events.includes('unsafe'));
      assert(requests.every(u=>u===url||u===corrected));
      const last = out.attempts.at(-1);
      if (mode==='blocked') assert(out.blocked && !events.length && !last);
      else if (mode==='article') assert(last.stable && last.body.includes('合成材料'));
      else {
        assert.equal(last.key,['calendar','crowded'].includes(mode)?'calendar':'parameter');
        if (mode==='crowded') {
          assert.deepEqual(events,['selected']);
          assert(!last.rows.some(row=>row.includes('周五')));
        }
        assert(last.stable && last.url===corrected && last.fields.includes(day));
        assert(last.rows.some(r=>r.includes('66')) && !last.rows.some(r=>r.includes('旧记录')));
        if (mode==='stale') assert(!out.attempts[0].stable && events.includes('selected'));
        if (mode==='ambiguous') assert(!events.length);
      }
      if (mode==='learned') assert.deepEqual(requests,[corrected]);
      if (process.argv.includes('--frames')) console.log(JSON.stringify({mode,url,corrected,out}));
      else console.log(mode, out.attempts.map(a=>[a.key,a.stable]),events);
      await ctx.close();
    }
  } finally {await browser.close();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});
