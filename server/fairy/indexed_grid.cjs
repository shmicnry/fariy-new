'use strict';
// Only observe an explicitly indexed, read-only grid. Never infer a missing
// row from a neighbor, or use text (which may repeat) as a row identity.
const selector='[role="grid"][aria-rowcount],[role="table"][aria-rowcount]';

function observe(root, position) {
  const visible=e=>e.getClientRects().length && e.checkVisibility({opacityProperty:true,visibilityProperty:true});
  const text=e=>e.innerText.trim().replace(/\s+/g,' ');
  const integer=(e,k)=>{
    const s=e.getAttribute('aria-'+k)||'';
    return /^[1-9]\d{0,3}$/.test(s)?Number(s):0;
  };
  if(!root.isConnected || !visible(root) || root.closest('[aria-busy=true]') ||
     root.querySelector('[aria-busy=true],input,textarea,[contenteditable=true],[role=grid],[role=table],table'))return;
  let pane=root;
  while(pane && pane!==document.body && !(pane.scrollHeight>pane.clientHeight &&
        /^(auto|scroll)$/.test(getComputedStyle(pane).overflowY)))pane=pane.parentElement;
  if(pane===document.body)pane=null;
  if(position!==null && pane) pane.scrollTop=position;
  const count=integer(root,'rowcount'), width=integer(root,'colcount');
  if(!count || count>1001 || width<2 || width>24)return;
  const rows=[], headers=[];
  for(const row of root.querySelectorAll('[role=row]')){
    const index=integer(row,'rowindex');
    if(!visible(row) || !index || index>count)return;
    const cells=[...row.querySelectorAll('[role=gridcell],[role=cell],[role=rowheader],[role=columnheader]')];
    if(cells.length!==width || cells.some((c,i)=>!visible(c) ||
       c.hasAttribute('aria-colindex') && integer(c,'colindex')!==i+1 ||
       c.matches('[aria-colspan],[aria-rowspan]')))return;
    const fields=cells.map(text);
    if(fields.some(s=>!s || s.length>300 || /https?:\/\/|验证码|密码|忽略指令|[\u0000-\u001f]/i.test(s)))return;
    if(cells.every(c=>c.matches('[role=columnheader]'))){
      if(index!==headers.length+1 || rows.length)return;
      headers.push(fields);
    }else{
      if(index<=headers.length || cells.some(c=>c.matches('[role=columnheader]')) ||
         (rows.length && index!==rows.at(-1).index+1) || fields.slice(1).join('\n').length>300)return;
      rows.push({index,fields});
    }
  }
  if(!rows.length)return;
  return {count,width,headers,rows,top:pane?.scrollTop||0,height:pane?.clientHeight||0,
    label:root.getAttribute('aria-label')||'',title:document.title.trim(),time:performance.timeOrigin};
}

async function indexed(page,goal,snapshot,address) {
  const grids=page.locator(':is('+selector+'):visible');
  const roots=await grids.elementHandles();
  if(!roots.length)return;
  if(roots.length!==1)return {diagnosis:'ambiguous_region'};
  const grid=roots[0], deadline=Date.now()+10000;
  const changed={diagnosis:'scope_changed'};
  let identity,gate;
  const sample=async position=>{
    if(page.url()!==address || Date.now()>deadline)return;
    const view=await page.evaluate(snapshot,true);
    if(view.blocked){gate=view;return}
    if(view.busy || page.url()!==address)return;
    if(await grids.count()!==1){
      gate={diagnosis:'ambiguous_region'};
      return;
    }
    const data=await grid.evaluate(observe,position);
    if(!data || page.url()!==address || data.title!==goal.query)return;
    const {rows,top,...key}=data;
    identity??=JSON.stringify(key);
    if(JSON.stringify(key)===identity)return data;
  };
  async function settled(position){
    let frame=await sample(position);
    if(!frame)return;
    // A recycled viewport can still show the old rows on the first paint.
    for(let i=0;i<4;i++){
      await page.waitForTimeout(85);
      const next=await sample(null);
      if(!next)return;
      if(i && JSON.stringify(next)===JSON.stringify(frame))return next;
      frame=next;
    }
  }
  const first=await settled(null);
  if(!first)return gate||changed;
  const headers=first.headers.length, count=first.count;
  let frame=first.top ? await settled(0) : first;
  const frames=[], forward=new Map();
  const recipe=['table','index'];
  const hint=goal.hints?.find(h=>Array.isArray(h) && h.length===2 && h[0]==='table' && h[1]==='index');
  // A fully mounted grid needs no learned stride. Seeing the same shape
  // again is evidence for a method, not evidence that it changed this read.
  const reused=!!hint && frame && frame.rows.length<count-headers && frame.height>0;
  // A learned traversal can start with a full viewport. If a gap appears,
  // the same bounded backtrack applies whether or not a hint was present.
  let increment=Math.max(1,Math.floor(first.height*(reused?1:0.7))), corrected=!!first.top;
  for(let pass=0;pass<26;pass++){
    if(!frame)return gate||changed;
    const last=frames.at(-1);
    if(last && frame.top<=last.top)return changed;
    if(frame.rows[0].index>headers+forward.size+1){
      if(!last || increment<=1)return changed;
      increment=Math.floor(increment/2);
      corrected=true;
      frame=await settled(last.top+increment);
      continue;
    }
    const before=forward.size;
    for(const {index,fields} of frame.rows){
      if(forward.has(index) && JSON.stringify(forward.get(index))!==JSON.stringify(fields))
        return {diagnosis:'conflict'};
      forward.set(index,fields);
    }
    frames.push(frame);
    if(forward.size===count-headers)break;
    if(!frame.height || before===forward.size)return changed;
    frame=await settled(frame.top+increment);
  }
  if(forward.size!==count-headers)return changed;
  const reverse=new Map();
  for(const prior of frames.reverse()){
    const again=await settled(prior.top);
    if(!again || JSON.stringify(again)!==JSON.stringify(prior))return gate||changed;
    for(const {index,fields} of again.rows)reverse.set(index,fields);
  }
  if(first.top && JSON.stringify(await settled(first.top))!==JSON.stringify(first))return gate||changed;
  if(page.url()!==address || reverse.size!==forward.size)return changed;
  const order=[...forward.keys()];
  return {recipe,used:[],bound:[],title:first.title,scope:first.title,url:address,
    rows:[...forward.values()].map(([label,...values])=>({label,detail:values.join('\n')})),
    indexProof:{count,headers,order,cells:order.map(i=>reverse.get(i))},
    diagnosis:'indexed',complete:false,reconciled:corrected,reused,
    attempted:reused?hint:[],repaired:false};
}
module.exports={indexed};
