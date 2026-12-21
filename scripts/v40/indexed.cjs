'use strict';
// The reader gets no reference rows, offsets, IDs or selectors.
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const {randomUUID, randomInt}=require('node:crypto');
const assert=require('node:assert/strict');
const {discover,snapshot}=require('../../server/fairy/page_observer.cjs');
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,chromiumSandbox:true});
 const failed=[];
 try{
  let prior=[];
  for(const mode of ['middle','transfer','leap','late','drift','gap','conflict','hidden','gated','duplicate','swapped','count','two','lateTwin','unsafe']){
   const p=await browser.newPage(), title=randomUUID().slice(0,10), url='https://'+randomUUID()+'.example/view';
   const expected=Array.from({length:randomInt(15,23)},(_,i)=>['row '+i%3,randomUUID().slice(0,6)]);
   const origin=mode==='middle'?180:0;
   const html='<title>'+title+'</title><main><h1>'+title+'</h1><div role="grid" aria-label="'+title+'" aria-colcount="2" aria-rowcount="'+(expected.length+1)+'" style="height:120px;overflow:auto"><div role="row" aria-rowindex="1"><span role="columnheader">Key</span><span role="columnheader">Value</span></div><div id="area" style="height:1300px"></div></div></main><script>'+
    'const grid=document.querySelector("[role=grid]"), data='+JSON.stringify(expected)+',mode="'+mode+'";'+
    'let peak=0;function render(){let start=Math.min(data.length-5,Math.floor(grid.scrollTop/(mode==="leap"?10:30)));const reverse=start<peak;peak=Math.max(peak,start);'+
    'area.replaceChildren();area.style.paddingTop=start*30+"px";area.style.boxSizing="border-box";'+
    'for(let i=start;i<start+5;i++){if(mode==="gap" && i===7)continue;const row=document.createElement("div");row.setAttribute("role","row");row.setAttribute("aria-rowindex",i+2-(mode==="duplicate" && i===7?1:0));'+
    'for(let c=0;c<2;c++){let cell=document.createElement("span");cell.setAttribute("role","gridcell");cell.setAttribute("aria-colindex",mode==="swapped"?2-c:c+1);cell.textContent=data[i][c];if(mode==="drift"&&reverse&&i===2||mode==="conflict"&&start>0&&i===4)cell.textContent="different";if(mode==="hidden"&&i===6)cell.hidden=true;if(mode==="unsafe"&&i===6)cell.textContent="https://bad.example";row.append(cell);}area.append(row)}'+
    'if(mode==="lateTwin"&&start>0&&document.querySelectorAll("[role=grid]").length===1)grid.after(grid.cloneNode(true));'+
    'if(mode==="gated"&&start>0)document.body.insertAdjacentHTML("beforeend","<input type=password>");if(mode==="count"&&start>0)grid.setAttribute("aria-rowcount","30");}'+
    'grid.scrollTop='+origin+';render();if(mode==="two")grid.after(grid.cloneNode(true));grid.onscroll=()=>mode==="late"?setTimeout(render,140):render();window.clicks=0;document.onclick=()=>window.clicks++;</script>';
   await p.route('**/*',r=>r.fulfill({body:html,contentType:'text/html'}));
   await p.goto(url);
   try{
    const r=await discover(p,{query:title,price:false,hints:mode==='transfer'?[prior]:[]},snapshot,new Set([url]));
    assert.equal(await p.evaluate(()=>window.clicks),0);
    if(['middle','transfer','leap','late'].includes(mode)){
     assert.deepEqual(r.recipe,['table','index']);
     assert.deepEqual(r.rows?.map(x=>[x.label,x.detail]),expected);
     assert.deepEqual(r.indexProof?.cells,expected);
     assert(!r.complete);
     if(mode==='middle'||mode==='leap')assert.equal(r.reconciled,true);
     if(mode==='transfer')assert.equal(r.reused,true);
     assert.equal(await p.locator('[role=grid]').evaluate(el=>el.scrollTop),origin);
     prior=r.recipe;
    }else{
     assert(!r.rows && !r.complete && !r.indexProof);
     if(mode==='gated')assert(r.blocked);
     if(mode==='two'||mode==='lateTwin')assert.equal(r.diagnosis,'ambiguous_region');
    }
    console.log(mode,'ok');
   }catch(error){failed.push([mode,error.message.slice(0,110)])}finally{await p.close()}
  }
  assert.deepEqual(failed,[]);
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
