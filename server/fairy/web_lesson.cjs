// A lesson contains only semantic operations. Resolve elements afresh at every step.
'use strict';
const shapes = ['table','article','list','group'];
const search = /^(?:搜索|查询|查找|检索|search|find|show results)$/i;
const next = /^(?:下页|下一页|查看更多|加载更多|更多结果|next(?: page)?|load more|show more)\s*[>›»→]?$/i;
const risk = /预订|购买|下单|确认|同意|支付|注册|提交|登录|删除|付款|book now|order|buy|checkout|sign in|subscribe|payment|delete/i;

function fieldRole(e) {
  const label = [e.labels?.[0]?.innerText,e.getAttribute('aria-label'),e.placeholder,
    e.parentElement?.innerText,e.parentElement?.parentElement?.innerText].find(s=>s?.trim()&&s.length<40)||'';
  if (e.disabled || /password|email|tel|username|one-time-code/i.test(e.autocomplete) ||
      /账号|密码|手机|邮箱|验证码|返程|return date/i.test(label)) return '';
  if (e.type==='date' || /日期|出发日|date\b/i.test(label)) return 'day';
  if (/出发地|起点|出发站|起始地|\bfrom\b|origin/i.test(label)) return 'origin';
  if (/目的地|终点|到达站|\bto\b|destination/i.test(label)) return 'destination';
  return e.type==='search'||/搜索|查找|关键词|关键字|检索|search|keywords?/i.test(label)?'query':'';
}

async function field(page,role) {
  const matches=[];
  for(const handle of (await page.locator('input:is([type=text],[type=date],[type=search],:not([type])):visible').elementHandles()).slice(0,24)) {
    if (await handle.evaluate(fieldRole)===role) matches.push(handle);
  }
  return matches.length===1?matches[0]:null;
}

async function control(page,pattern) {
  const candidates = page.locator('button:visible,a:visible,[role=button]:visible,[role=link]:visible').filter({hasText:pattern});
  if(await candidates.count()!==1)return;
  const handle=await candidates.elementHandle({timeout:600});
  const info=await handle.evaluate(e=>{
    const b=e.closest('button,a,[role=button],[role=link],input[type=submit]');
    if(!b || b.matches('[disabled],[aria-disabled=true],[download]') || b.target==='_blank' ||
       (b.matches('a[href]') && !/^javascript:/i.test(b.href) && b.origin!==location.origin) ||
       (!b.matches('a') && b.closest('form')?.method==='post') || b.closest('form')?.querySelector('input[type=password]'))return null;
    return [b.innerText.trim(),b.getAttribute('aria-label')||'',b.getAttribute('href')||''];
  });
  if (!info || !pattern.test(info[0]) || risk.test(info.join(' ')) ||
      (info[1] && !pattern.test(info[1])) ||
      (/^javascript:/i.test(info[2]) && !/^javascript:\s*(?:void\s*\(?0\)?)?;?$/i.test(info[2])))return;
  return handle;
}

// Runs in the page. Return visible data only, not selectors, HTML or scripts.
function collect({order,price,raw}) {
  const visible=e=>e.getClientRects().length && e.checkVisibility({opacityProperty:true,visibilityProperty:true});
  const text=e=>(e?.innerText||'').trim().replace(/[ \t]+/g,' ');
  const selectors={table:'table,[role=grid],[role=table]', article:'article,[role=article]',
    list:'li,[role=listitem]', group:'[itemscope],section > div,main > div,[role=group]'};
  const money=/(?:[¥￥£$€]\s*\d|\d\s*(?:元|USD|EUR|CNY))/i;
  const body=document.body.innerText;
  const summaries=body.split('\n').filter(s=>s.length<180&&/共(?:计|有)?\s*\d+\s*(?:个|条|件|项|趟|款|场|班)|\b(?:total[: ]+|of )\d+\b/i.test(s));
  const counts=[...new Set(summaries.map(s=>Number(s.match(/(?:共(?:计|有)?\s*|total[: ]+|of )(\d+)/i)[1])))];
  let probes=0;
  for (const shape of order) {
    probes++;
    const groups=new Map();
    const pool=new Set([...document.querySelectorAll(selectors[shape])].slice(0,600));
    if(shape==='group'){
      // Repeated siblings without list semantics. Infer a local record boundary from
      // heading/link anchors, not class names, ordinal positions or a particular site.
      for(const node of [...document.querySelectorAll('h2,h3,h4,[role=heading],a[href]')].slice(0,400)){
        for(let el=node.parentElement,depth=0;el?.parentElement && depth<4;el=el.parentElement,depth++){
          if(el.childElementCount<2 || el.childElementCount>16 || text(el).length>600)continue;
          const pattern=item=>[...item.children].map(c=>c.tagName).join('/');
          const signature=pattern(el);
          if(el.parentElement.childElementCount>1 && el.parentElement.childElementCount<=200 &&
             [...el.parentElement.children].some(s=>s!==el && s.tagName===el.tagName && pattern(s)===signature)){
            pool.add(el);
            break;
          }
        }
      }
    }
    for(const el of pool){
      if(!visible(el)||el.closest('nav,header,footer,aside,[role=navigation],[role=menu]'))continue;
      const key=shape==='table'?el:el.parentElement;
      if(!groups.has(key))groups.set(key,[]);
      if(shape==='table')groups.set(key,[...el.querySelectorAll('tr,[role=row]')].filter(visible));
      else groups.get(key).push(el);
    }
    const choices=[];
    for(const [root,nodes] of groups) {
      const headers=[...root.querySelectorAll('th,[role=columnheader]')].map(text);
      const rows=[];
      let omitted=nodes.length>200;
      for(const e of nodes.slice(0,201)) {
        const cells=[...e.querySelectorAll('td,[role=cell],[role=gridcell]')].filter(visible);
        if(shape==='table'&&!cells.length)continue;
        const heading=shape==='table'?cells[0]:e.querySelector('h1,h2,h3,h4,[role=heading],[itemprop=name],strong,a[href]');
        const label=text(heading)||text(e).split('\n')[0];
        const values=[];
        for (const [i,c] of cells.entries()) {
          if(!i)continue;
          const v=text(c), aria=(c.getAttribute('aria-label')||'').trim();
          if(/^(?:--?|预订|购买|详情|book|buy)$/i.test(v))continue;
          if(aria&&money.test(aria))values.push(aria);
          else if(v)values.push(headers.length===cells.length?headers[i]+' '+v:v);
        }
        let detail=cells.length?values.join('\n'):text(e).replace(label,'').trim();
        const url=heading?.closest('a[href]')||heading?.querySelector('a[href]');
        if(!label||!detail||label.length>300||detail.length>300||/广告|赞助|sponsored/i.test(text(e))||
          (price&&!money.test(detail))){omitted=true;continue}
        const record={label,detail,href:url?.href&&text(url)&&label.includes(text(url))?url.href:''};
        if(shape==='group' && !price && !record.href && !e.querySelector('h2,h3,h4,[role=heading]')){
          omitted=true;
          continue;
        }
        if(raw)record.cells=cells.slice(0,24).map(c=>[text(c).slice(0,150),(c.getAttribute('aria-label')||'').slice(0,120)]);
        rows.push(record);
      }
      if(rows.length && (rows.length>=2 || counts.length || shape==='table'))choices.push({rows,omitted});
    }
    if(choices.length>1){
      const ranked=choices.sort((a,b)=>b.rows.length-a.rows.length);
      if(ranked[0].rows.length<3*ranked[1].rows.length)continue;
      choices.length=1;
      choices[0].omitted=true;
    }
    if(choices.length===1)return {...choices[0],shape,probes,total:counts.length===1?counts[0]:null,
      scope:summaries.join(' ').slice(0,380),title:document.title.slice(0,160)};
  }
}

// Restrict a native form navigation to the exact observed same-origin public GET.
async function formAddress(button, handles, values){
  return button.evaluate((e,{handles,values})=>{
    if(!e.form || e.type!=='submit')return '';
    const form=e.form, target=new URL(form.action);
    if(form.method!=='get'||form.target||e.hasAttribute('formaction')||e.hasAttribute('formmethod')||
       target.origin!==location.origin||target.search||target.hash||target.username||target.password||
       !/(?:search|query|find|lookup|results?|list|catalog|browse|搜索|查询)/i.test(decodeURIComponent(target.pathname))||
       /logout|payment|purchase|delete|register|subscribe|order|redirect|token|password|checkout/i.test(target.href))return null;
    const inputs=[...form.elements].filter(el=>el.name&&!el.disabled);
    if(inputs.length!==handles.length || !inputs.every(el=>handles.includes(el)) ||
       new Set(inputs.map(el=>el.name)).size!==inputs.length)return null;
    for(const el of inputs){
      if(el.value!==values[handles.indexOf(el)]||!/^[a-zA-Z][\w.-]{0,39}$/.test(el.name))return null;
      target.searchParams.append(el.name,el.value);
    }
    return target.href;
  },{handles,values});
}

// Follow at most one unambiguous public search entry. Never run a site's click handler here.
async function entry(page, documents) {
  const targets=await page.locator('a[href]:visible').evaluateAll(links=>links.slice(0,200)
    .filter(a=>/^(?:搜索|搜索入口|查询|检索|查找|search|find|browse|catalog)$/i.test(a.innerText.trim())
      && a.origin===location.origin && !a.search && !a.hash && !a.username && !a.password &&
      !a.hasAttribute('download') && /^\/(?:[a-z]{2}\/)?(?:search|query|find|lookup|catalog|browse)\/?$/i.test(a.pathname))
    .map(a=>a.href));
  if(new Set(targets).size!==1 || targets[0]===page.url())return;
  documents.add(targets[0]);
  const response=await page.goto(targets[0],{waitUntil:'domcontentloaded',timeout:4500});
  if(!response?.ok()||page.url()!==targets[0])throw Error('entry unavailable');
  return targets[0];
}

async function discover(page,goal,snapshot,documents){
  let address=page.url();
  const origin=new URL(address).origin;
  const initial=await page.evaluate(snapshot);
  if(initial.blocked)return initial;
  const hints=goal.hints||[], recipe=[],rows=new Map();
  if(documents && !goal.raw && !initial.busy && !initial.rows.length &&
     !await field(page,'query') && !await field(page,'origin')){
    const landing=await entry(page,documents);
    if(landing){
      address=landing;
      recipe.push('entry');
    }
  }
  const route=goal.origin && goal.destination && await field(page,'origin') && await field(page,'destination');
  const wanted=route?['origin','destination']:['query'];
  if(goal.day)wanted.push('day');
  const canSearch=!!(await control(page,search)) && !!(await field(page,wanted[0]));
  const prefix=canSearch?[...recipe,...wanted,'search']:[...recipe];
  const hint=hints.find(h=>Array.isArray(h)&&h.some(k=>shapes.includes(k)) &&
    shapes.includes(h[prefix.length]) && prefix.every((k,i)=>h[i]===k));
  const preferred=hint?.find(k=>shapes.includes(k));
  const order=[...new Set([preferred,...shapes].filter(Boolean))];
  const check=async()=>{
    if(new URL(page.url()).origin!==origin)return {blocked:true};
    const view=await page.evaluate(snapshot);
    if(view.blocked)return view;
  };
  const used=[], bound=[];
  let destination='', previous;
  const read=()=>page.evaluate(collect,{order,price:goal.price,raw:goal.raw===true});
  const closed=await check();
  if(closed)return closed;
  if(canSearch) {
    previous=JSON.stringify((await read())?.rows);
    for(const role of wanted){
      const value=goal[role], target=await field(page,role);
      if(!value||!target||await check())return {blocked:true};
      if(await target.inputValue()!==value){
        if(await target.evaluate(e=>e.readOnly))return {};
        await target.click({timeout:900});
        await target.fill(value,{timeout:900});
        if(role==='origin'||role==='destination'){
          await target.press('End',{timeout:900});
          await page.waitForTimeout(280);
          const option=page.getByText(value,{exact:true}).filter({visible:true});
          const choices=[];
          for(const item of (await option.elementHandles()).slice(0,12)){
            const belongs=await item.evaluate(e=>{
              if(e.closest('a,button,form[action*="order"]'))return false;
              const row=e.parentElement;
              return !!e.closest('[role=option],li') || (row.firstElementChild===e &&
                row.children.length===2 && row.innerText.trim().startsWith(e.innerText.trim()) &&
                /^[a-z ]{1,50}$/i.test(row.lastElementChild.innerText.trim()));
            });
            if(belongs)choices.push(item);
          }
          if(choices.length>1)return {};
          if(choices.length===1&&!await check())await choices[0].click({timeout:1100});
        }
      }
      if(await (await field(page,role))?.inputValue()!==value)return {};
      used.push(role);
    }
    const submit=await control(page,search);
    if(!submit||await check())return {blocked:true};
    const handles=await Promise.all(used.map(role=>field(page,role)));
    if(handles.includes(null))return {};
    for(const h of handles)bound.push(await h.inputValue());
    if(used.some((k,i)=>goal[k]!==bound[i]))return {};
    destination=await formAddress(submit,handles,bound);
    if(destination===null || (destination&&!documents))return {blocked:true};
    if(destination)documents.add(destination);
    await submit.click({timeout:2500});
    recipe.push(...used,'search');
  }
  let prior, frame, total, sampleScope, complete=false, probes=0, ambiguous=false;
  const end=Date.now()+9000;
  for(let batch=0;batch<12&&Date.now()<end;batch++){
    let last,stable=false;
    for(let tick=0;tick<22&&Date.now()<end;tick++){
      await page.waitForTimeout(105);
      const view=await page.evaluate(snapshot);
      if(view.blocked||new URL(page.url()).origin!==origin)return {blocked:true,gate:view.gate};
      if(view.busy){last=null;continue}
      const current=await read();
      if(!current)continue;
      if(!batch && previous && JSON.stringify(current.rows)===previous)continue;
      if(current.shape==='group' && !current.total && !current.rows.some(row=>row.href) && !goal.price)continue;
      const signature=JSON.stringify(current);
      if(signature===last && prior!==signature){frame=current;stable=true;prior=signature;break}
      last=signature;
    }
    if(!stable)break;
    const navigated=destination && destination===page.url();
    if(!navigated && page.url()!==address)return {};
    if(!navigated)for(const key of used)if(await (await field(page,key))?.inputValue()!==goal[key])return {};
    if(batch && frame.scope!==sampleScope && !frame.scope.includes(goal.query))return {};
    if(!batch){sampleScope=frame.scope;total=frame.total;probes=frame.probes;recipe.push(frame.shape)}
    if(frame.total!==total||frame.omitted||frame.shape!==recipe.find(k=>shapes.includes(k)))ambiguous=true;
    const before=rows.size,seen=new Set();
    for(const row of frame.rows){
      if(seen.has(row.label))ambiguous=true;
      seen.add(row.label);
      if(rows.has(row.label)&&JSON.stringify(rows.get(row.label))!==JSON.stringify(row))return {};
      if(rows.size>=200&&!rows.has(row.label)){ambiguous=true;break}
      rows.set(row.label,row);
    }
    if(total && rows.size>total)return {};
    const more=await control(page,next);
    if(total && rows.size===total&&!ambiguous&&!more){complete=true;break}
    if(rows.size===before||rows.size>=200||await check())break;
    if(more){
      if(await more.evaluate(e=>!!e.form && e.type==='submit'))break;
      await more.click({timeout:1200});
      if(!recipe.includes('next'))recipe.push('next');
    }else if(total>rows.size && await page.evaluate(()=>document.documentElement.scrollHeight>innerHeight)){
      await page.mouse.wheel(0,700);
      if(!recipe.includes('scroll'))recipe.push('scroll');
    }else break;
  }
  if(!frame||await check())return {};
  if(!recipe.includes('search') && recipe.includes('entry') && page.url()!==address)return {};
  return {rows:[...rows.values()],total,complete,recipe,probes,scope:frame.scope,title:frame.title,entry:address,
    used,bound,attempted:hint||[],reused:!!hint&&JSON.stringify(hint)===JSON.stringify(recipe),
    repaired:!!hint&&!recipe.includes(preferred),url:page.url()};
}
module.exports={discover};
