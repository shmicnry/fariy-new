// Randomized unseen documents. Observer receives a query and (warm trials only)
// its own earlier semantic recipe. No expected values are exposed to the reader.
const {randomUUID,randomInt}=require('node:crypto');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const reader=require('../../server/fairy/page_observer.cjs');
const modes=['article','definition','list','table','section'];
function sheet(mode,rows){
 const body=rows.map(([a,b])=>({
   article:'<article><h3>'+a+'</h3><span>'+b+'</span></article>',
   definition:'<dt>'+a+'</dt><dd>'+b+'</dd>',
   list:'<li><strong>'+a+'</strong> '+b+'</li>',
   table:'<tr><th scope="row">'+a+'</th><td>'+b+'</td></tr>',
   section:'<h3>'+a+'</h3><p>'+b+'</p>'
 })[mode]).join('');
 const tag={definition:'dl',list:'ul',table:'table'}[mode]||'div';
 return '<'+tag+'>'+body+'</'+tag+'>';
}
(async()=>{
 const b=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,chromiumSandbox:true});
 try{
 const p=await b.newPage();
 let html;
 await p.route('**/*',r=>r.request().isNavigationRequest()?r.fulfill({contentType:'text/html',body:html}):r.abort());
 const read=async(query,content,hint)=>{
  html='<title>'+query+'</title><main><h1>'+query+'</h1>'+content+'</main>';
  await p.goto('https://'+randomUUID()+'.example/');
  const t=Date.now();
  const res=await reader.discover(p,{query,hints:hint?[hint]:[],price:false},reader.snapshot);
  return {...res,ms:Date.now()-t};
 };
 for(const [text,gate] of [['验证码 人机验证','verification'],['captcha','verification'],['请先登录','login'],
   ['<input type=password>','login'],['sign in to continue','login'],['需授权后查看','permission'],
   ['permission required','permission'],['verify you are human','verification']]){
   const r=await read(randomUUID(),text+sheet(modes[randomInt(modes.length)],[[randomUUID(),'20'],[randomUUID(),'30']]));
   console.log(JSON.stringify({gate,correct:!!r.blocked&&!r.rows&&r.gate===gate}));
 }
 const start=randomInt(5);
 for(let i=0;i<10;i++){
  const shape=modes[(start+i)%5], variant=modes[(start+i+randomInt(1,5))%5], q=randomUUID();
  const rows=Array.from({length:randomInt(3,9)},()=>[randomUUID(),String(randomInt(1000,9999))]);
  const summary='<p>Total '+rows.length+'</p>';
  const fixture=summary+sheet(shape,rows);
  const example=await read(randomUUID(),summary+sheet(shape,rows.map(()=>[randomUUID(),String(randomInt(1000,9999))])));
  let cold,warm;
  for(const arm of (i%2?['cold','warm']:['warm','cold'])){
   if(arm==='cold')cold=await read(q,fixture);
   else warm=await read(q,fixture,example.recipe);
  }
  const repair=await read(q,summary+sheet(variant,rows),example.recipe);
  const verified=r=>r.complete&&r.rows.length===rows.length&&r.rows.every((x,j)=>x.label===rows[j][0]&&x.detail===rows[j][1]);
  console.log(JSON.stringify({shape,variant,cold:cold.probes,warm:warm.probes,ms:[cold.ms,warm.ms],
     correct:!!(example.complete&&verified(cold)&&verified(warm)&&warm.reused&&verified(repair)&&repair.repaired)}));
 }
 }finally{await b.close()}
})()
