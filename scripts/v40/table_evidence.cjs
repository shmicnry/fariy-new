'use strict';
// No requests leave the fixture. The reader sees no selectors or expected records.
const assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const {randomUUID}=require('node:crypto');
const {discover,snapshot}=require('../../server/fairy/page_observer.cjs');
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,chromiumSandbox:true});
  const failures=[];
  try{
    const p=await browser.newPage();
    await p.route('**/*',r=>r.abort());
    const title=randomUUID(), key=randomUUID(), a=randomUUID(), b=randomUUID();
    const read=async(body)=>{
      await p.setContent('<title>'+title+'</title><main><h1>'+title+'</h1><table><tbody>'+body+'</tbody></table></main>');
      await p.evaluate(()=>{window.clicks=0;document.onclick=()=>window.clicks++});
      const data=await discover(p,{query:title,price:false},snapshot);
      assert.equal(await p.evaluate(()=>window.clicks),0);
      return data;
    };
    const row=(x,y)=>'<tr><td>'+x+'</td><td>'+y+'</td></tr>';
    const data=row(a,1)+row(b,2);
    const toggle='<button aria-expanded="false"><span>OPEN</span></button>';
    const cases={
      sections:async()=>{
        const r=await read('<tr><td colspan="2">'+key+'</td></tr>'+data+'<tr><td colspan="2">Next</td></tr>'+data);
        assert.deepEqual(r.tableProof,[[key],[a,'1'],[b,'2'],['Next'],[a,'1'],[b,'2']]);
        assert.deepEqual(r.rows.map(x=>x.label),['#1',a,b,'#4',a,b]);
        assert.deepEqual(r.sectionProof,{width:2,ordinals:[1,4]});
        assert(!r.complete);
      },
      unmarked:async()=>{const r=await read('<tr><td>'+key+'</td></tr>'+data);assert(!r.tableProof && !r.complete)},
      toggle:async()=>{
        const r=await read(row(toggle+key+'<span hidden>PRIVATE</span>','123')+data);
        assert.deepEqual(r.tableProof[0],[key,'123']);
        assert(!JSON.stringify(r).includes('PRIVATE'));
        assert.equal((await p.locator('button').innerText()),'OPEN');
      },
      punctuation:async()=>{
        const r=await read(row(toggle+key+'<sup>[1]</sup><div>Part</div>',2)+data);
        assert.equal(r.tableProof[0][0],key+'[1] Part');
      },
      interactive:async()=>{
        const r=await read(row('<button aria-expanded="true">'+key+'</button>',1)+data);
        assert.equal(r.tableProof[0][0],key);
      },
      span:async()=>{
        const r=await read('<tr><td rowspan="2">'+key+'</td><td>'+a+'</td><td>1</td></tr><tr><td>'+b+'</td><td>2</td></tr>');
        assert.deepEqual(r.tableProof,[[key,a,'1'],[key,b,'2']]);
        assert.deepEqual(r.spanProof,{physical:[[key,a,'1'],[b,'2']],spans:[[0,0,2]]});
      },
      crossing:async()=>{
        const r=await read('<tr><td rowspan="2">'+key+'</td><td>'+a+'</td></tr></tbody><tbody><tr><td>'+b+'</td></tr>');
        assert(!r.tableProof && !r.spanProof && !r.complete);
      },
      blocked:async()=>{const r=await read(data+'<tr><td><input type="password"></td></tr>');assert(r.blocked && !r.rows)}
    };
    for(const [mode,check] of Object.entries(cases)){
      try{await check();console.log(mode,'ok')}catch(error){failures.push([mode,error.message.slice(0,130)])}
    }
    assert.deepEqual(failures,[]);
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
