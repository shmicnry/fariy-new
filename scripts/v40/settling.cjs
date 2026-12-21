'use strict';
// Rotate identifiers and change the table at observation boundaries rather
// than relying on the speed of the browser or a particular site's layout.
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const {randomUUID}=require('node:crypto');
const assert=require('node:assert/strict');
const {snapshot, explore}=require('../../server/fairy/page_observer.cjs');
(async()=>{
 const b=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,chromiumSandbox:true});
 const failed=[];
 try{
  for(const mode of ['waves','busy','gate','drift','endless','restart','guard','transient','forbidden']){
   const p=await b.newPage(), title=randomUUID().slice(0,12), url='https://'+randomUUID()+'.example/';
   const lines=Array.from({length:14},()=>'<tr><td>k</td><td>'+randomUUID()+'</td></tr>');
   let requests=0,observations=0;
   await p.route('**/*',route=>{
     requests++;
     if(mode==='transient' && requests===1)return route.abort('connectionreset');
     return route.fulfill({status:mode==='forbidden'?403:200,contentType:'text/html',
       body:'<title>'+title+'</title><table>'+lines.slice(0,2).join('')+'</table>'});
   });
   const evaluate=p.evaluate.bind(p);
   p.evaluate=async(...args)=>{
    const data=await evaluate(...args);
    if(!data?.tableProof)return data;
    observations++;
    if(observations>=2 && (observations<=4||mode==='endless')){
     await evaluate(({mode,n,line})=>{
      const table=document.querySelector('table');
      if(mode==='waves'||mode==='endless'||mode==='busy'||mode==='drift'||mode==='gate'){
       if(n===3 && mode==='gate')table.insertAdjacentHTML('afterend','<input type=password>');
       else if(n===3 && mode==='drift')table.rows[0].cells[1].innerText='changed';
       else table.tBodies[0].insertAdjacentHTML('beforeend',line);
      }
      if(mode==='busy' && n===2){
        table.setAttribute('aria-busy','true');
        setTimeout(()=>table.removeAttribute('aria-busy'),380);
      }
      if(mode==='restart' && n===2)history.pushState({},'','?page=3');
     },{mode,n:observations,line:lines[observations]});
    }
    return data;
   };
   try{
    const result=await explore(p,{url,visible:true,lesson:{query:title,price:false},documents:new Set([url])});
    assert.equal(requests,mode==='transient'?2:1);
    if(mode==='guard'){
      assert.deepEqual(await evaluate(snapshot,true),{busy:false});
      await evaluate(()=>document.body.insertAdjacentHTML('beforeend','<input type=password>'));
      assert.equal((await evaluate(snapshot,true)).gate,'login');
    }else if(['waves','busy','transient'].includes(mode)){
      assert.equal(result.catalogue?.rows.length,mode==='transient'?2:5);
      assert.equal(result.catalogue.reconciled,true);
      assert(!result.catalogue.complete);
    }else{
      assert(!result.catalogue);
      if(mode==='gate'||mode==='forbidden')assert(result.blocked);
    }
    console.log(mode,'ok');
   }catch(e){failed.push([mode,e.message.slice(0,80)])}finally{await p.close()}
  }
 }finally{await b.close()}
 assert.deepEqual(failed,[]);
})().catch(error=>{console.error(error);process.exitCode=1});
