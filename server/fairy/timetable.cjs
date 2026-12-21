// Provider profile for a public timetable form. Only the displayed controls and
// accessible table are read. Only the matching official result URL is allowed.
'use strict';
const {install} = require('./public_network.cjs');
const profile = {
  results:'https://kyfw.12306.cn/otn/leftTicket/init',
  parameters:['fs','ts']
};
function matches(address, names, day) {
  const u=new URL(address), params=u.searchParams;
  return u.origin+u.pathname===profile.results && !u.username && !u.password && !u.hash &&
    [...params.keys()].sort().join(',')==='date,flag,fs,linktypeid,ts' &&
    params.get('date')===day && params.get('linktypeid')==='dc' && params.get('flag')==='N,N,Y' &&
    profile.parameters.every((key,i)=>params.get(key).split(',')[0]===names[i] && /,([A-Z]{3})$/.test(params.get(key)) &&
      params.get(key).split(',').length===2);
}
async function read(browser,network,{stations,day},snapshot,hints=[]) {
  if (!Array.isArray(stations)||stations.length!==2 || stations.some(n=>!/^[\u4e00-\u9fff]{1,12}$/.test(n)) ||
      !/^\d{4}-\d\d-\d\d$/.test(day)) return {};
  const ctx=await browser.newContext({serviceWorkers:'block',acceptDownloads:false,permissions:[],locale:'zh-CN'});
  const result=await ctx.newPage();
  result.setDefaultTimeout(2500);
  result.on('dialog',d=>d.dismiss().catch(()=>{}));
  const documents=new Set([profile.results]);
  await install(ctx,result,new URL(profile.results),documents,network);
  const options={waitUntil:'domcontentloaded',timeout:8000};
  // Resolve exact names from the page's own public station directory, never guess codes.
  const catalog=result.waitForResponse(r=>r.ok() && r.request().resourceType()==='script' &&
     r.url().split('?')[0]==='https://kyfw.12306.cn/otn/resources/js/framework/station_name.js',
     {timeout:8500}).catch(()=>null);
  const first=await result.goto(profile.results,options);
  if (!first?.ok() || result.url()!==profile.results || (await result.evaluate(snapshot)).blocked) return {};
  const catalogue=await require('./web_lesson.cjs').discover(result,{
    query:stations.join(' '),origin:stations[0],destination:stations[1],day,price:false,raw:true,hints
  },snapshot,documents);
  if(!catalogue.complete || catalogue.url!==profile.results ||
     catalogue.used.join(',')!=='origin,destination,day')return {};
  // The supplier adapter only enriches a generic result with a replay link.
  const directory=await catalog;
  if (!directory) return {};
  const names=[...(await directory.text()).matchAll(/@[^|@]+\|([^|]+)\|([A-Z]{3})\|/g)];
  const params=stations.map((name,i)=>{
    const hits=names.filter(match=>match[1]===name);
    if (hits.length!==1) throw Error('ambiguous station');
    return profile.parameters[i]+'='+encodeURIComponent(name)+','+hits[0][2];
  });
  const address=profile.results+'?linktypeid=dc&'+params.join('&')+'&date='+day+'&flag=N,N,Y';
  if (!matches(address,stations,day)) return {};
  return {address,summary:catalogue.scope,rows:catalogue.rows.map(r=>r.cells),
    recipe:catalogue.recipe,attempted:catalogue.attempted,reused:catalogue.reused,repaired:catalogue.repaired};
}
module.exports={read,matches};
