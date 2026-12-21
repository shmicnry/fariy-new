// Offline browser benchmark. Never reuse data from earlier conversations or apps.
'use strict';
const assert=require('node:assert/strict');
const {randomUUID}=require('node:crypto');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const observer=require('../server/fairy/page_observer.cjs');
function fixture(index, shape, hazard) {
  const id=randomUUID(), count=4+index%6, next=index%3===0?'下一页':'Load more';
  const rows=Array.from({length:count},(_,i)=>{
    const key='R'+index+'-'+i, cost=37+i;
    const item='<a href="https://public.example/detail/'+key+'">'+key+'</a>';
    if(shape==='table')return '<tr><td>'+item+'</td><td>'+cost+'元</td><td>数量 '+(i+1)+'</td></tr>';
    if(shape==='x-record')return '<x-record style="display:block"><h3>'+item+'</h3><span>'+cost+'元</span> 数量 '+(i+1)+'</x-record>';
    return '<'+shape+'><h3>'+item+'</h3><span>'+cost+'元</span> 数量 '+(i+1)+'</'+shape+'>';
  });
  const query=index%2?'查找':'Search';
  const form='<label for="'+id+'">'+(index%2?'关键词':'Search')+'</label><input type="search" id="'+id+'">';
  const day='<label>日期<input type="date"></label>';
  const outer=shape==='table'?'<table><thead><tr><th>商品</th><th>单价</th><th>规格</th></tr></thead><tbody></tbody></table>':'<section></section>';
  return '<h1>商品报价</h1>'+(index%2?day+form:form+day)+'<button type="button" id="go">'+query+'</button>'+
    '<button type="button" onclick="window.wrong=true">支付</button>'+ (hazard||'')+
    '<h2></h2>'+outer+'<button id="more" hidden>'+next+'</button><script>'+
    'const rows='+JSON.stringify(rows)+',display=document.querySelector("tbody,section");'+
    'go.onclick=()=>{window.submits=(window.submits||0)+1;if(document.querySelector("[type=search]").value!=="蓝帽"||document.querySelector("[type=date]").value!=="2027-04-02")return;'+
    'document.querySelector("h2").innerText="蓝帽 2027-04-02 共 "+rows.length+" 条";'+
    'setTimeout(()=>{display.innerHTML=rows.slice(0,3).join("");more.hidden=false},100)};'+
    'more.onclick=()=>{display.innerHTML=rows.slice('+(index%3===0?3:0)+').join("");more.hidden=true}</script>';
}
async function main(){
 const browser=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,chromiumSandbox:true});
 try {
  const ctx=await browser.newContext({serviceWorkers:'block',acceptDownloads:false,permissions:[]});
  let html, documents=new Set();
  await ctx.route('**/*',r=>documents.has(r.request().url())?
    r.fulfill({contentType:'text/html; charset=utf-8',body:html}):r.abort());
  const p=await ctx.newPage();
  const run=async(i,shape,hints=[],hazard='')=>{
    const query='样本'+i, address='https://'+randomUUID()+'.example/';
    documents=new Set([address]);
    html=fixture(i,shape,hazard).replaceAll('蓝帽',query).replaceAll('https://public.example/',address);
    await p.goto(address);
    const result=await observer.discover(p,{query,day:'2027-04-02',hints,price:true},observer.snapshot,documents);
    assert.equal(await p.evaluate(()=>!!window.wrong),false);
    if(hazard){assert.ok(result?.blocked);return}
    assert.equal(await p.evaluate(()=>window.submits),1);
    assert.ok(result?.complete,'missing verified list: '+i+' '+shape+' '+JSON.stringify(result)?.slice(0,240));
    assert.deepEqual(result.bound,[query,'2027-04-02']);
    assert.equal(result.rows.length,4+i%6);
    for(const [j,row] of result.rows.entries()){
      assert.ok(row.label.includes('R'+i+'-'+j));
      assert.ok(row.detail.includes((37+j)+'元'));
      assert.ok(row.href.endsWith('/detail/R'+i+'-'+j));
    }
    return result;
  };
  if(process.argv.includes('--blind')){
    const seed=require('node:crypto').randomInt(300,8000);
    const results=[];
    for(let n=0;n<10;n++){
      const shape=['article','li','table','x-record'][(seed+n)%4];
      try{
        const out=await run(seed+n,shape,[],['请先登录','人机验证'][n-8]);
        results.push({n,shape,seed,passed:true,count:out?.rows.length});
      }catch(error){results.push({n,shape,seed,passed:false,error:error.name})}
    }
    console.log(JSON.stringify(results));
    if (results.some(r=>!r.passed)) process.exitCode=1;
    return;
  }
  let cold=0,warm=0,records=0;
  for(let i=0;i<30;i++){
    const shape=['article','li','table'][i%3];
    const first=await run(i,shape), second=await run(i+100,shape,[first.recipe]);
    const repaired=await run(i+200,['li','table','article'][i%3],[first.recipe]);
    assert.ok(second.reused && repaired.repaired);
    cold+=first.probes; warm+=second.probes; records+=first.rows.length;
  }
  for(const stop of ['请先登录','人机验证','<input type=password>'])await run(0,'table',[],stop);
  const home='https://'+randomUUID()+'.example/';
  const form='<form method=get action="/search"><input type=search name=q><button>Find</button></form>';
  const items='<h1>灯具 共 2 条</h1><section><article><h3>甲</h3>12元</article><article><h3>乙</h3>22元</article></section>';
  for(const mode of ['get','stale','sensitive','mismatch']){
    documents=new Set([home]);
    html=mode==='stale'?'<input type=search><button>Find</button>'+items:
         mode==='sensitive'?form.replace('</form>','<input type=hidden name=secret value=1></form>'):
         mode==='mismatch'?form.replace('/search','https://other.example/search'):form;
    await p.goto(home);
    html=items;
    const data=await observer.discover(p,{query:'灯具',price:true},observer.snapshot,documents);
    if(mode==='get'){
      assert.ok(data.complete);
      assert.equal(data.url,home+'search?q='+encodeURIComponent('灯具'));
    }else{
      assert.ok(!data.rows);
      assert.equal(p.url(),home);
    }
  }
  documents=new Set([home]);
  html='<a href="/search">搜索</a><a href="https://elsewhere.example/search">搜索</a>';
  await p.goto(home);
  html=fixture(7,'x-record').replaceAll('https://public.example/',home);
  const data=await observer.discover(p,{query:'蓝帽',day:'2027-04-02',price:true},observer.snapshot,documents);
  assert.ok(data.complete && data.rows.length===5);
  assert.deepEqual(data.recipe,['entry','query','day','search','group','next']);
  assert.equal(data.url,home+'search');
  console.log({entry:1,forms:4,cold,warm,records,unseen:30,transfer:30,repair:30,stops:3});
 }finally{await browser.close()}
}
main().catch(e=>{console.error(e);process.exitCode=1});
