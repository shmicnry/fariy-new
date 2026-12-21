'use strict';
// Domain-free browser checks. No requests leave the in-memory fixture.
const assert=require('node:assert/strict');
const {randomUUID}=require('node:crypto');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const {discover,snapshot}=require('../../server/fairy/page_observer.cjs');
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,chromiumSandbox:true});
 try{
  const p=await browser.newPage();
  await p.route('**/*',r=>r.abort());
  const label=randomUUID().slice(0,8);
  const title='Collection '+label;
  const table=(rows,caption='')=>'<table><caption>'+caption+'</caption><tbody>'+rows+'</tbody></table>';
  const row=(a,b)=>'<tr><td>'+a+'</td><td>'+b+'</td></tr>';
  const read=async(html,query=title,hints=[])=>{
   await p.setContent('<title>'+title+'</title><main><h1>'+title+'</h1>'+html+'</main>');
   return discover(p,{query,price:false,hints},snapshot);
  };
  const sparse=table(row('A','1')+row('B','2'));
  const records=table(row(label,1)+row(label,2)+row(label,3));
  const intro='<h2>'+title+'</h2><p>Description</p><h2>Guide</h2><p>Directions</p>';
  const split=await read(intro+sparse+records);
  assert.deepEqual(split.rows?.map(r=>r.detail),['1','2','3']);
  assert.equal(split.tableProof?.length,3);
  assert.ok(!split.complete);
  const reused=await read(intro+sparse+records,title,[['section']]);
  assert.deepEqual(reused.rows,split.rows);
  const explicit=await read(records+table(row('K','Y'),'Current'),'Current');
  assert.equal(explicit.rows[0].label,'K');
  const notes=table(['alpha','beta','gamma'].map(s=>'<tr><td>'+s+'</td></tr>').join(''));
  const single=await read(notes+sparse);
  assert.deepEqual(single.tableProof,[['alpha'],['beta'],['gamma']]);
  assert.deepEqual(single.rows.map(r=>[r.label,r.detail]),[['#1','alpha'],['#2','beta'],['#3','gamma']]);
  assert.equal(single.multiple,true);
  const merged=table('<tr><th>Key</th><th>Kind</th><th>Value</th></tr>'+
    '<tr><td rowspan="2">'+label+'</td><td>x</td><td rowspan="2">1</td></tr>'+
    '<tr><td>y</td></tr><tr><td>A</td><td>z</td><td>3</td></tr>');
  const grouped=await read(merged);
  assert.deepEqual(grouped.tableProof,[[label,'x','1'],[label,'y','1'],['A','z','3']]);
  assert.deepEqual(grouped.rows.map(r=>r.label),[label,label,'A']);
  assert.match(grouped.rows[1].detail,/Kind y\nValue 1/);
  const bad=await read(table('<tr><td rowspan="6">A</td><td>B</td></tr>'+row('C','D')));
  assert(!bad.tableProof && !bad.complete);
  const changed=await read(merged+'<script>setTimeout(()=>document.querySelector("tr:nth-child(3) td").textContent="new",350)</script>');
  assert(!changed.tableProof);
  const unknown=await read(sparse+table(row('X',9)+row('Z',8)));
  assert.equal(unknown.diagnosis,'ambiguous_region');
  const gated=await read(records+'<input type=password>');
  assert(gated.blocked && !gated.rows);
  console.log('complex tables ok');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
