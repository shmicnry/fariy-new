'use strict';
// All requests terminate in the in-memory fixture. Change one piece of evidence at a time.
const assert=require('node:assert/strict');
const {randomUUID}=require('node:crypto');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const reader=require('../../server/fairy/page_observer.cjs');
(async()=>{
 const b=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,chromiumSandbox:true});
 const failures=[];
 try{
  for(const mode of ['partial','invalidPartial','alias','append','empty','multi','lateChange','long','hidden','cross','missing','query','gated','conflicting']){
   const p=await b.newPage(), title=randomUUID().slice(0,12);
   const start='https://public.example/tables/'+title, alias=start+'-renamed';
   const col=(a,x)=>'<tr><td>'+a+'</td><td>'+x+'</td></tr>';
   const renamed=['alias','cross','missing','query','gated','conflicting'].includes(mode);
   const target=mode==='query'?alias+'?account=1':alias;
   let canon=mode==='cross'?'https://other.example/'+title:target;
   let rows=col('repeat',1)+col('repeat',2);
   if(mode==='partial'||mode==='invalidPartial')rows+=col('skip','https://unsafe.example');
   if(mode==='invalidPartial')rows+='<tr hidden><td>private</td><td>value</td></tr>';
   if(mode==='empty')rows+='<tr hidden></tr>';
   if(mode==='hidden')rows+='<tr hidden><td>private</td><td>value</td></tr>';
   if(mode==='long')rows+=Array.from({length:220},(_,i)=>col('entry'+i,i===86?'x'.repeat(740):i)).join('');
   const more=mode==='multi'?'<table>'+col('A',1)+'</table>':'';
   const extra=['append','multi','lateChange'].includes(mode);
   const html='<title>'+title+'</title>'+(renamed&&mode!=='missing'?'<link rel="canonical" href="'+canon+'">':'')+
    (mode==='conflicting'?'<link rel="canonical" href="'+start+'">':'')+
    '<main><h1>'+title+'</h1><table>'+rows+'</table>'+more+'</main><script>'+
    (renamed?'setTimeout(()=>history.replaceState(null,"","'+target+'"),130);':'')+
    (mode==='gated'?'setTimeout(()=>document.body.insertAdjacentHTML("beforeend","<input type=password>"),230);':'')+'</script>';
   let visits=0;
   await p.route('**/*',r=>{visits++;return r.fulfill({body:html,contentType:'text/html'})});
   await p.goto(start);
   // Change the fixture after two observations. A wall-clock timer can
   // fire before the first observation on a busy CI machine.
   if(extra){
     let observations=0;
     const evaluate=p.evaluate.bind(p);
     p.evaluate=async(...args)=>{
       const data=await evaluate(...args);
       if(data?.tableProof && ++observations===2){
         await evaluate(({mode,html})=>{
           if(mode==='lateChange')document.querySelector('td').innerText='different';
           else document.querySelector('tbody').insertAdjacentHTML('beforeend',html);
         },{mode,html:col('extra',3)});
       }
       return data;
     };
   }
   try{
    const r=await reader.discover(p,{query:title,price:false},reader.snapshot,new Set([start]));
    assert.equal(visits,1);
    if(['alias','append','multi','empty','long'].includes(mode)){
      assert.equal(r.tableProof?.length,mode==='long'?222:extra?3:2);
      assert.equal(r.url,start);
      if(extra)assert.equal(r.rows.at(-1).label,'extra');
      if(renamed||extra)assert.equal(r.reconciled,true);
    }else if(mode==='partial'){
      assert.equal(r.excluded,1);
      assert.equal(r.diagnosis,'incomplete');
      assert.deepEqual(r.tableProof,[['repeat','1'],['repeat','2']]);
      assert.equal(r.rows.length,2);
      assert(!r.complete && !JSON.stringify(r).includes('unsafe.example'));
    }else if(mode==='hidden'||mode==='invalidPartial')assert(!r.tableProof && !r.complete);
    else assert(!r.rows && !r.complete);
   }catch(e){failures.push([mode,e.message])}finally{await p.close()}
  }
  assert.deepEqual(failures,[]);
  console.log('14 reconciliation cases passed');
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
