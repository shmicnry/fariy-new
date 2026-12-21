// Public catalogue discovery, with every request answered by in-memory test pages.
const {randomUUID}=require('node:crypto');
const assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const reader=require('../../server/fairy/page_observer.cjs');
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,chromiumSandbox:true});
 try {
  for (const mode of ['generic','exact','document','unsafeDoc','ambiguous','external','risky','download','gate','changed']){
   const page=await browser.newPage();
   const query='Group '+randomUUID().slice(0,8);
   const start='https://'+randomUUID()+'.example/';
   const path='/data/'+randomUUID()+(mode==='document'?'/'+randomUUID()+'.html':mode==='unsafeDoc'?'/logout.html':'/catalog');
   const docs=new Set([start]), visits=[];
   const target=mode==='external'?'https://other.example/catalog':mode==='risky'?'/delete/catalog':path;
   await page.route('**/*',r=>{
    visits.push(r.request().url());
    const home=mode==='generic'?'<a href="/search">Search</a><a href="https://elsewhere.example/search">Search</a>':'<title>Directory</title><a href="/search">Search</a><a '+(mode==='download'?'download':'')+' href="'+target+'">'+query+'</a>'+
      (mode==='ambiguous'?'<a href="/other/catalog">'+query+'</a>':'');
    const results='<title>'+(mode==='changed'?'Different':query)+'</title><table><tr><td>First</td><td>123</td></tr></table>'+(mode==='gate'?'<input type=password>':'');
    const search=mode==='document'||mode==='unsafeDoc'?'<input type="search" placeholder="Search">':'';
    return r.fulfill({contentType:'text/html; charset=utf-8',body:visits.length===1?home+search:results});
   });
   await page.goto(start);
   const data=await reader.discover(page,{query,price:false},reader.snapshot,docs);
   if(mode==='generic')assert.deepEqual(visits,[start,start+'search']);
   else if (mode==='exact'||mode==='document'){
    assert.deepEqual(visits,[start,new URL(path,start).href]);
    assert.equal(data.rows[0].label,'First');
    assert.equal(data.entryLabel,query);
   }else if(mode==='gate')assert(data.blocked && !data.rows);
   else if(mode==='changed')assert(!data.rows);
   else assert.deepEqual(visits,[start],mode);
   await page.close();
   console.log(mode,'ok');
  }
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
