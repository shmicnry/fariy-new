// Random origins, fresh records, and changing pagination. No outbound HTTP.
const assert=require('node:assert/strict');
const {randomUUID}=require('node:crypto');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const reader=require('../../server/fairy/page_observer.cjs');
(async()=>{
 const b=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,chromiumSandbox:true});
 try {
  for(const mode of ['accessible','valid','skip','filter','collision','gate','title','counter','cross','duplicate']){
   const p=await b.newPage(),query=randomUUID();
   const start='https://'+randomUUID()+'.example/list?q='+query;
   const permitted=new Set([start]),opened=[];
   const ids=Array.from({length:6},()=>randomUUID());
   await p.route('**/*',r=>{
    const url=r.request().url();
    assert(permitted.has(url));
    opened.push(url);
    const n=Number(new URL(url).searchParams.get('page')||1);
    const labels=ids.slice(2*n-2,2*n);
    if(n===2&&mode==='collision')labels[0]=ids[0];
    if(n===2&&mode==='duplicate')labels[0]=ids[1];
    const next=new URL(start);
    next.searchParams.set('page',n+(mode==='skip'?2:1));
    if(mode==='filter')next.searchParams.set('q','new');
    if(mode==='cross')next.hostname='outside.example';
    const html='<title>'+(mode==='title'&&n>1?'Changed':query)+'</title><h1>'+query+'</h1>'+
      '<p>Total '+(mode==='counter'&&n===2?5:6)+'</p><table>'+
      labels.map(id=>'<tr><td>'+id+'</td><td>'+(mode==='duplicate'?5:n)+'</td></tr>').join('')+
      '</table>'+(n<3?'<nav><a rel="next" href="'+next+'" aria-label="Next page">'+(mode==='accessible'?'›':'Next')+'</a></nav>':'')+
      (mode==='gate'&&n===2?'<input type=password>':'');
    return r.fulfill({contentType:'text/html; charset=utf-8',body:html});
   });
   await p.goto(start);
   const data=await reader.discover(p,{query,price:false},reader.snapshot,permitted);
   if(mode==='valid'||mode==='accessible'){
    assert.equal(data.complete,true);
    assert.deepEqual(data.rows.map(r=>r.label),ids);
    assert.equal(data.url,start);
   }else{
    assert(!data.complete,mode);
    if(['skip','filter','cross'].includes(mode))assert.equal(opened.length,1);
    if(mode==='gate')assert(data.blocked&&!data.rows);
   }
   await p.close();
   console.log(mode,'ok');
  }
 }finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
