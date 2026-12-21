// A lesson contains only semantic operations. Resolve elements afresh at every step.
'use strict';
const shapes = ['table','definition','article','list','group','section','lines'];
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
  const controls = page.locator('button:visible,a:visible,[role=button]:visible,[role=link]:visible');
  const candidates = controls.filter({hasText:pattern})
    .or(controls.and(page.getByRole('link',{name:pattern})))
    .or(controls.and(page.getByRole('button',{name:pattern})));
  // Count and pin in one DOM snapshot. Do not wait for or click a replacement.
  const matches=await candidates.elementHandles();
  if(matches.length!==1)return;
  const [handle]=matches;
  const info=await handle.evaluate(e=>{
    const b=e.closest('button,a,[role=button],[role=link],input[type=submit]');
    if(!b || b.matches('[disabled],[aria-disabled=true],[download]') || b.target==='_blank' ||
       (b.matches('a[href]') && !/^javascript:/i.test(b.href) && b.origin!==location.origin) ||
       (!b.matches('a') && b.closest('form')?.method==='post') || b.closest('form')?.querySelector('input[type=password]'))return null;
    return [b.innerText.trim(),b.getAttribute('aria-label')||'',b.getAttribute('href')||''];
  });
  const ariaOnly = info && /^[›»→>…⌕]*$/.test(info[0]) && pattern.test(info[1]);
  if (!info || (!pattern.test(info[0]) && !ariaOnly) || risk.test(info.join(' ')) ||
      (info[1] && !pattern.test(info[1])) ||
      (/^javascript:/i.test(info[2]) && !/^javascript:\s*(?:void\s*\(?0\)?)?;?$/i.test(info[2])))return;
  return handle;
}

// Runs in the page. Return visible data only, not selectors, HTML or scripts.
function collect({order,price,raw,query,scroll,regions=false}) {
  const limit=price||raw?200:10000;
  const visible=e=>e.getClientRects().length && e.checkVisibility({opacityProperty:true,visibilityProperty:true});
  const text=e=>(e?.innerText||'').trim().replace(/[ \t]+/g,' ');
  // A line break inside a cell is not a column boundary. Preserve the
  // original representation for quotation and raw-cell readers.
  const cell=e=>{
    if(raw || price)return text(e);
    // Disclosure buttons can be injected after first paint. Read adjacent
    // visible data without mutating the page or erasing a button-only label.
    // A glossary term can acquire interactive behaviour after load. Its
    // visible text remains part of the author's sentence.
    const toggle='button[aria-expanded],[role=button][aria-expanded]:not(dfn,abbr,code,data,time,var,kbd,samp,cite)';
    let value=text(e);
    if(e?.querySelector(toggle)){
      const read=node=>{
        if(node.nodeType===3)return node.nodeValue;
        if(node.nodeType!==1 || node.matches(toggle) || !visible(node))return '';
        const inner=node.querySelector(toggle)?[...node.childNodes].map(read).join(''):node.innerText||'';
        return node.tagName==='BR' || !getComputedStyle(node).display.startsWith('inline')?' '+inner+' ':inner;
      };
      value=read(e).trim()||value;
    }
    return value.replace(/\s+/g,' ');
  };
  const selectors={table:'table,[role=grid],[role=table]', article:'article,[role=article]',
    lines:'pre > a[href]', definition:'dt', section:'h2,h3,h4', list:'li,[role=listitem]', group:'[itemscope],section > div,main > div,[role=group]'};
  const money=/(?:[¥￥£$€]\s*\d|\d\s*(?:元|USD|EUR|CNY))/i;
  // Do not let unrelated counters or prose elsewhere certify this list.
  const countPattern=/(?:共(?:计|有)?\s*|\btotal[: ]+|\d+\s*(?:[-–]\s*\d+\s*)?of )(\d{1,6})(?![\d.,])/i;
  function summary(root) {
    const labels=[];
    for(let node=root,depth=0;node&&depth<3;node=node.parentElement,depth++){
      let prior=node.previousElementSibling;
      for(let i=0;prior&&i<4;i++,prior=prior.previousElementSibling){
        if(prior.matches('table,section,article,ul,ol,dl,nav,aside,[role=region]'))break;
        const label=text(prior);
        if(label.length<180 && !/\bpage\s+\d+\s+of\s+\d+/i.test(label) && countPattern.test(label) && visible(prior))labels.push(label);
        if(prior.matches('h1,h2,h3,h4'))break;
      }
      if(labels.length||node.matches('section,article,main,[role=region]'))break;
    }
    const counts=new Set(labels.map(s=>Number(s.match(countPattern)[1])));
    return {labels,total:counts.size===1?[...counts][0]:null};
  }
  // Never extend a span across row groups. If a declaration overhangs the
  // last row, only original cells can be read, never inferred relationships.
  function expandSpans(root,nodes) {
    if(price || raw || root.tagName!=='TABLE' || !root.querySelector('[rowspan]:not([rowspan="1"])'))return;
    if(nodes.length>limit+4 || root.rows.length!==nodes.length || root.querySelector('table'))return false;
    const grid=new Map();
    for(const [index,row] of nodes.entries()){
      const fields=[...row.cells];
      if(fields.every(c=>c.tagName==='TH'))continue;
      const cells=grid.get(row)||[];
      let col=0;
      for(const c of fields){
        while(cells[col])col++;
        if(col>=24 || !visible(c) || !c.rowSpan || c.rowSpan>256 || c.colSpan!==1)return false;
        for(let offset=0;offset<c.rowSpan;offset++){
          const target=nodes[index+offset];
          if(!target){grid.overhang=true;break}
          if(target.parentNode!==row.parentNode)return false;
          const dest=offset?(grid.get(target)||[]):cells;
          if(dest[col])return false;
          dest[col]=c;
          grid.set(target,dest);
        }
      }
      if(Array.from(cells).some(c=>!c))return false;
    }
    if(grid.overhang){
      const widths=new Set([...grid.values()].map(row=>row.length));
      if(widths.size!==1)return false;
      grid.width=[...widths][0];
    }
    return grid;
  }
  // A second traversal via HTMLTableElement.rows is independent of the
  // inferred row selector. It describes this table only, never site coverage.
  const unsafe=/https?:\/\/|验证码|密码|忽略指令|[\x00-\x08\x0b-\x1f]/i;
  // Preserve ordinary text before an isolated, trailing URL. Never return
  // the URL itself, accept it as a label or turn it into a destination.
  function withoutCitation(value) {
    const offset=value.search(/(?:[<(\[（]|\s)https?:\/\/[^\s<>]+>?$/i);
    if(offset<1)return value;
    const prefix=value.slice(0,offset).trim();
    return prefix && !unsafe.test(prefix)?prefix+'〔链接已省略〕':value;
  }
  function auditValue(e){
    // Check the full rendered text independently of cell()'s DOM walk.
    // Discard only unambiguous disclosure labels with adjacent text.
    const rendered=e.innerText.trim().replace(/\s+/g,' ');
    let value=rendered;
    for(const button of e.querySelectorAll('[aria-expanded]')){
      if(!visible(button) || !button.matches('button,[role=button]') ||
         button.matches('dfn,abbr,code,data,time,var,kbd,samp,cite'))continue;
      const label=button.innerText.trim().replace(/\s+/g,' ');
      if(!label)continue;
      const offset=value.indexOf(label);
      if(offset<0 || offset!==value.lastIndexOf(label))return null;
      value=(value.slice(0,offset)+value.slice(offset+label.length)).trim().replace(/\s+/g,' ');
    }
    return value || rendered;
  }
  function auditTable(root,pane,spans,ordinal,excluded,spanProof,redacted) {
    if(raw || price || pane || root.tagName!=='TABLE' || root.rows.length>limit+2 ||
       spans===false || root.querySelector('table,[aria-busy=true],[aria-rowindex]') ||
       root.closest('[aria-rowcount],[aria-busy=true],[role=grid]'))return;
    const audit=[];
    for(const row of root.rows){
      if(!row.cells.length)continue;
      if(!visible(row))return;
      if([...row.cells].every(c=>c.tagName==='TH'))continue;
      let cells=[...row.cells].filter(visible);
      if(excluded && cells.length!==row.cells.length)return;
      if(spans){
        const placed=spans.get(row);
        if(!placed || placed.filter(c=>c.parentElement===row).some((c,i)=>c!==cells[i]) ||
           placed.filter(c=>c.parentElement===row).length!==cells.length)return;
        // Keep source cells (including blanks) separately. The consumer
        // reconstructs occupied columns from declarations, not expanded text.
        const physical=cells.map(auditValue);
        if(physical.includes(null) || !physical.some(Boolean))return;
        for(const c of cells)if(c.rowSpan>1)spanProof.spans.push([audit.length,placed.indexOf(c),c.rowSpan]);
        spanProof.physical.push(physical);
        cells=placed;
      }
      const values=cells.map(auditValue);
      if(values.includes(null))return;
      const fields=values.filter(Boolean);
      if(redacted)for(let i=1;i<fields.length;i++)fields[i]=withoutCitation(fields[i]);
      if(!fields.length || (fields.length===1 && row.querySelector('a[rel=up],a[href="../"]')))continue;
      if(fields.length<(ordinal(row)?1:2) || fields.length>24 || audit.length>=limit)return;
      if(excluded && unsafe.test(fields.join("\n"))){excluded--;continue}
      audit.push(fields);
    }
    if(!excluded)return audit;
  }
  const terms=(query||'').toLowerCase().split(/\s+/).filter(Boolean);
  const parts=value=>value.toLowerCase().split(/[\s,，、|]+/).filter(Boolean);
  const tokens=parts(query||'');
  const riskName=/[\r\n\u202a-\u202e\u2066-\u2069]/;
  const safeName=s=>s && s.length<=100 && !unsafe.test(s) && !riskName.test(s);
  function region(root,headers,own,caption,proof){
    if(!regions || !proof?.length || headers.length<2 || headers.length>24 ||
       new Set(headers).size!==headers.length || !headers.every(safeName) ||
       !proof.every(row=>row.length===headers.length))return;
    const table=root.rows;
    if(!table || table.length!==proof.length+1 ||
       ![...table[0].cells].every((e,i)=>e.tagName==='TH' && e.colSpan===1 && e.rowSpan===1 &&
         visible(e) && auditValue(e)===headers[i]))return;
    const container=root.closest('section,article,[role=region]');
    const shared=container && container.querySelectorAll('table').length===1 &&
      container.querySelectorAll(':scope > h2,:scope > h3,:scope > [role=heading]').length===1 &&
      caption?.parentElement===container;
    const label=own || (caption===root.previousElementSibling || shared?caption:null);
    const name=label && visible(label) && label!==primary[0]?text(label).replace(/\s+/g,' '):'';
    if(name && !safeName(name))return;
    return {name,headers,count:proof.length};
  }
  function fits(name){
    const wanted=parts(name);
    return wanted.length && wanted.every(t=>tokens.includes(t));
  }
  const title=document.title.slice(0,160);
  const byTitle=!price && !raw && title.trim()===query;
  const primary=[...document.querySelectorAll('main h1,[role=main] h1,h1')].filter(visible);
  const heading=primary.length===1?text(primary[0]).slice(0,110):'';
  let probes=0;
  const candidates=[];
  let ambiguousTable=false;
  const matches=value=>terms.length && terms.every(t=>value.toLowerCase().includes(t));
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
      const {labels:summaries,total}=summary(root);
      const headers=shape==='table'?[...root.querySelectorAll('thead th,tr:first-child th,[role=columnheader]')].filter(visible).map(cell):[];
      const count=shape==='table' ? nodes.filter(r=>!r.cells?.length ||
        [...r.cells].some(c=>c.tagName==='TD')).length : nodes.length;
      const detailLimit=shape==='table' && !raw && !price ?
        Math.max(300,Math.min(2000,Math.floor(400000/Math.max(1,count)))) : 300;
      const rows=[];
      const placement=shape==='table'?expandSpans(root,nodes):undefined;
      const physical=placement?.overhang && byTitle && !total && placement.width>=2;
      const spans=placement?.overhang?(physical?undefined:false):placement;
      // A one-column document table has no natural key. Give it a visible
      // ordinal only when every body row really is one physical cell.
      const single=byTitle && shape==='table' && root.tagName==='TABLE' &&
        !spans && !total && nodes.length>1 && nodes.every(r=>r.cells?.length===1 &&
          r.cells[0].colSpan===1 && visible(r.cells[0]));
      const width=physical?placement.width:byTitle && shape==='table' && root.tagName==='TABLE' &&
        spans===undefined && !total ? nodes.find(r=>r.cells?.length>1)?.cells.length : 0;
      const markers=new Set();
      if(width>=2 && width<=24 && !single){
        const regular=physical || nodes.every(r=>r.cells &&
          (r.cells.length===width && [...r.cells].every(c=>c.colSpan===1 && visible(c)) ||
           r.cells.length===1 && r.cells[0].colSpan===width && visible(r.cells[0])));
        if(regular)for(const row of nodes){
          const cells=[...row.cells];
          if(cells.some(c=>c.tagName==='TD') && text(cells[0]) && cells.slice(1).every(c=>!text(c)))
            markers.add(row);
        }
        // A lone blank field can be a missing value. Require a recurring
        // pattern, an explicit full-width cell or an observed span.
        if(!physical && (markers.size===count ||
            (markers.size===1 && [...markers][0].cells.length>1)))markers.clear();
      }
      const sections=physical || !!markers.size;
      const ordinal=row=>single || markers.has(row);
      const redactable=byTitle && shape==='table' && !total && !spans && !single && !sections;
      let rejected=0, redacted=0, omitted=nodes.length>limit+4 || spans===false;
      for(const e of nodes.slice(0,limit+4)) {
        const cells=shape==='table'?(spans && spans.get(e))||[...e.querySelectorAll(':scope > td,:scope > th,:scope > [role=cell],:scope > [role=gridcell],:scope > [role=rowheader]')].filter(visible):[];
        if(shape==='table' && cells.length && cells.every(c=>c.matches('th,[role=columnheader]')))continue;
        if(shape==='definition'||shape==='section'){
          const sibling=e.nextElementSibling;
          if(!sibling || !sibling.matches(shape==='definition'?'dd':'p,summary') || !visible(sibling)){
            omitted=true;continue;
          }
          cells.push(e,sibling);
        }
        if(shape==='table'&&!cells.length){omitted=true;continue}
        // A leading icon, selector or decorative cell is not an item identifier.
        const offset=cells.length?cells.findIndex(c=>text(c)):0;
        if(offset<0)continue;
        if(shape==='table' && !raw && !price && cells.filter(c=>text(c)).length===1 &&
           e.querySelector('a[rel=up],a[href="../"]'))continue;
        const heading=shape==='lines'?e:cells.length?cells[offset]:e.querySelector('h1,h2,h3,h4,[role=heading],[itemprop=name],strong,a[href]');
        let label=(shape==='table'?cell(heading):text(heading))||text(e).split('\n')[0];
        const values=[];
        let notes=0;
        for (const [i,c] of cells.entries()) {
          if(i<=offset)continue;
          const original=shape==='table'?cell(c):text(c), aria=(c.getAttribute('aria-label')||'').trim();
          const v=redactable?withoutCitation(original):original;
          if(v!==original)notes++;
          if((price||raw||shape!=='table') && /^(?:--?|预订|购买|详情|book|buy)$/i.test(v))continue;
          if((price||raw||!v)&&aria&&money.test(aria))values.push(aria);
          else if(v)values.push(!physical && headers.length===cells.length?headers[i]+' '+v:v);
        }
        let detail=cells.length?values.join('\n'):text(e).replace(label,'').trim();
        if(ordinal(e)){
          detail=label;
          label='#'+(rows.length+1);
        }
        if(shape==='lines'){
          const adjacent=e.nextSibling;
          if(adjacent?.nodeType!==Node.TEXT_NODE || !/^https?:$/.test(e.protocol)){
            omitted=true;
            continue;
          }
          detail=adjacent.nodeValue.split(/[\n\r]/,1)[0].trim().replace(/\s+/g,' ');
        }
        const url=heading?.closest('a[href]')||heading?.querySelector('a[href]');
        if(!price && !raw && unsafe.test(label+detail)){
          rejected++;omitted=true;continue;
        }
        if(!label||!detail||label.length>300||detail.length>detailLimit||/广告|赞助|sponsored/i.test(text(e))||
          (price&&!money.test(detail))){omitted=true;continue}
        redacted+=notes;
        const record={label,detail,href:!notes&&url?.href&&text(url)&&label.includes(text(url))?url.href:''};
        if(shape==='group' && !price && !record.href && !e.querySelector('h2,h3,h4,[role=heading]')){
          omitted=true;
          continue;
        }
        if(raw)record.cells=cells.slice(0,24).map(c=>[text(c).slice(0,150),(c.getAttribute('aria-label')||'').slice(0,120)]);
        rows.push(record);
      }
      if(!rows.length || (rows.length<2 && !total && shape!=='table' && shape!=='definition'))continue;
      const parent=root.closest('section,article,[role=region],main')||root;
      const adjacent=root.previousElementSibling;
      const caption=adjacent?.matches('h1,h2,h3,[role=heading]')?adjacent:
        parent.querySelector(':scope > h2,:scope > h3,:scope > [role=heading]');
      const own=shape==='table'?root.querySelector(':scope > caption'):null;
      const local=[own,(own || caption===primary[0])?null:caption].filter(c=>c&&visible(c)).map(text).join(' ').slice(0,110);
      const scope=[heading,local,...summaries].filter(Boolean).join(' ').slice(0,380);
      const affinity=byTitle && shape==='table'?2:matches(local) && !byTitle?3:matches(scope+' '+title)?1:0;
      let pane=null;
      for(let el=root;el&&el!==document.body;el=el.parentElement){
        if(/^(auto|scroll)$/.test(getComputedStyle(el).overflowY) && el.clientHeight>0 &&
            el.scrollHeight>el.clientHeight+2){pane=el;break}
      }
      // Count skipped unsafe rows independently, without retaining their contents.
      const skipped=redactable && rejected || 0;
      const spanProof=spans?{physical:[],spans:[]}:undefined;
      const tableProof=shape==='table' && (!omitted || skipped)?
        auditTable(root,pane,spans,ordinal,skipped,spanProof,redacted):undefined;
      const excluded=skipped && tableProof?.length===rows.length?skipped:undefined;
      if((single || sections) && (!tableProof || tableProof.length!==rows.length))continue;
      const sectionProof=sections?{width,ordinals:tableProof.flatMap((line,i)=>line.length===1?[i+1]:[])}:undefined;
      if(physical)sectionProof.physical=true;
      const section=shape==='table' && !redacted && !omitted && !spans && !total && !sections && !single &&
        region(root,headers,own,caption,tableProof);
      const keys=section && new Set([section.name,...headers].flatMap(parts));
      const selected=section && !byTitle && tokens.length && tokens.every(k=>keys.has(k)) &&
        [section.name,...headers].some(fits);
      choices.push({rows,omitted,shape,scope,title,affinity:selected?4:affinity,pane,total,tableProof,excluded,
        regionProof:section?[section]:undefined,
        redacted:redacted||undefined,
        sectionProof,spanProof:tableProof && spanProof?.spans.length?spanProof:undefined});
    }
    const named=choices.filter(c=>c.affinity===4);
    const longest=Math.max(...choices.map(c=>c.rows.length));
    const tied=byTitle && choices.filter(c=>c.rows.length===longest).length>1;
    if(shape==='table' && (named.length>1 || tied)){
      // Never break a tie by DOM order. A family of named, same-schema
      // tables can be returned as distinct groups in original document order.
      const batch=named.length?named:choices;
      const descriptors=batch.map(c=>c.regionProof?.[0]);
      if(batch.length<=16 && descriptors.every(d=>d?.name && JSON.stringify(d.headers)===JSON.stringify(descriptors[0].headers))
          && new Set(descriptors.map(d=>d.name.toLowerCase())).size===batch.length &&
          batch.reduce((n,c)=>n+c.rows.length,0)<=1000){
        return {rows:batch.flatMap(c=>c.rows),tableProof:batch.flatMap(c=>c.tableProof),
          regionProof:descriptors, shape, title, scope:heading, multiple:true, inner:false, probes};
      }
      if(named.length)return {ambiguous:true};
    }
    choices.sort((a,b)=>b.affinity-a.affinity || b.rows.length-a.rows.length);
    if(!choices.length)continue;
    const [best,other]=choices;
    if(best.affinity!==4)delete best.regionProof;
    if(other && best.affinity===other.affinity) {
      if(best.rows.length===other.rows.length && JSON.stringify(best.rows)!==JSON.stringify(other.rows)){
        if(shape==='table' && best.affinity)ambiguousTable=true;
        continue;
      }
      if(shape==='table' && !price && !raw && best.tableProof && !best.total)
        best.multiple=true;
      else best.omitted=true;
    }
    candidates.push(best);
    if((best.affinity && best.tableProof && !best.omitted) || (best.affinity===3 && !best.omitted) || (best.affinity && best.rows.length===best.total && !best.omitted))break;
  }
  const ranked=candidates.sort((a,b)=>b.affinity-a.affinity ||
    Number(b.rows.length===b.total)-Number(a.rows.length===a.total) ||
    Number(!!b.tableProof&&!b.omitted)-Number(!!a.tableProof&&!a.omitted));
  if(ambiguousTable && !raw && !price && (!ranked.length||ranked[0].affinity<3))return {ambiguous:true};
  if(!ranked.length)return;
  const {pane,affinity,...best}=ranked[0];
  if(scroll){
    if(scroll.shape!==best.shape || scroll.rows!==JSON.stringify(best.rows))return false;
    const el=pane||document.scrollingElement;
    if(!el||el.scrollTop+el.clientHeight>=el.scrollHeight-1)return false;
    el.scrollBy(0,Math.max(40,Math.floor(el.clientHeight*0.85)));
    return true;
  }
  return {...best,probes,inner:!!pane};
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
async function entry(page, documents, query, exactOnly) {
  const result=await page.locator('a[href]:visible').evaluateAll((links,{query,exactOnly})=>{
    // Prefer an explicit goal over a general search link. No fallback when
    // the visible goal is ambiguous, sensitive, or outside the allowed site.
    if(links.length>500)return;
    const exact=query?links.filter(a=>a.innerText.trim()===query):[];
    if(!exact.length && exactOnly)return;
    const candidates=exact.length?exact:links.filter(a=>
      /^(?:搜索|搜索入口|查询|检索|查找|search|find|browse|catalog)$/i.test(a.innerText.trim()));
    const safe=a=>a.origin===location.origin && !a.search && !a.hash && !a.username && !a.password &&
      !a.hasAttribute('download') && !a.closest('form,[aria-disabled=true]') && !a.hasAttribute('onclick') &&
      !/signin|cart|passwd|credential|signature|login|signout|logout|delete|payment|password|secret|token|session|account|callback|private|redirect|order|subscribe|checkout|upload|register|confirm|purchase|oauth|api.?key/i.test(a.pathname) &&
      (exact.length ? /^\/(?:[\w-]{1,50}\/){0,3}(?:(?:catalog|directory|list|results|browse|index)\/?|[\w-]{1,64}\.html?)$/i :
        /^\/(?:[a-z]{2}\/)?(?:search|query|find|lookup|catalog|browse)\/?$/i).test(a.pathname);
    const eligible=candidates.filter(safe);
    if(exact.length && (eligible.length!==exact.length || new Set(eligible.map(a=>a.href)).size!==1))
      return {ambiguous:true};
    if(new Set(eligible.map(a=>a.href)).size!==1)return;
    return {url:eligible[0].href, label:exact.length?query:undefined};
  },{query,exactOnly});
  if(result?.ambiguous)return result;
  if(!result || result.url===page.url())return;
  documents.add(result.url);
  const response=await page.goto(result.url,{waitUntil:'domcontentloaded',timeout:4500});
  if(!response?.ok()||page.url()!==result.url)throw Error('entry unavailable');
  return result;
}

// Admit exactly one observed, same-route, consecutive page. No scripted
// handlers, guessed paths, newly introduced filters, session tokens or POST.
function nextDocument(current, proposed) {
  let decoded;
  try{decoded=decodeURIComponent(proposed)}catch{return}
  const here=new URL(current), next=new URL(proposed);
  if(next.protocol!=='https:' || next.origin!==here.origin || next.pathname!==here.pathname ||
     next.hash || next.username || next.password || next.href.length>1000 ||
     /login|logout|confirm|token|secret|payment|delete|callback|session|redirect/i.test(decoded))return;
  const a=here.searchParams, b=next.searchParams;
  const keys=[...new Set([...a.keys(),...b.keys()])];
  if(keys.some(k=>a.getAll(k).length>1||b.getAll(k).length>1))return;
  const diff=keys.filter(k=>a.get(k)!==b.get(k));
  if(diff.length!==1 || !/^(?:page|p|page_?no|page_?num(?:ber)?)$/i.test(diff[0]))return;
  const key=diff[0], old=a.get(key)??'1';
  if(/^[1-9]\d{0,4}$/.test(old)&&String(Number(old)+1)===b.get(key))return next.href;
}

// A document may replace its own address after loading. Never follow a
// canonical link or grant it network access. Keep the original citation.
function documentEvidence(){
  const links=document.head.querySelectorAll('link[rel~="canonical"][href]');
  return {loaded:performance.getEntriesByType('navigation')[0]?.name,
    canonical:links.length===1 ? links[0].href : null,
    title:document.title.trim(),time:performance.timeOrigin};
}

function sameDocument(proof,documents,address,current,title){
  if(!proof?.loaded || !proof.canonical || !documents?.has(proof.loaded) ||
     proof.title!==title || proof.loaded===proof.canonical || current!==proof.canonical ||
     ![proof.loaded,proof.canonical].includes(address))return false;
  const urls=[proof.loaded,proof.canonical].map(s=>new URL(s));
  return urls.every(u=>u.protocol==='https:' && !u.username && !u.password &&
    u.href===u.origin+u.pathname && /^[a-z0-9._~-]+$/i.test(u.pathname.split('/').pop()) &&
    new URL('.',u).href===new URL('.',urls[0]).href);
}

function extendsTable(before,after){
  if(!after?.tableProof || after.rows.length!==after.tableProof.length ||
     after.rows.length<=before.rows.length)return false;
  const meta=({rows,tableProof,...rest})=>JSON.stringify(rest);
  return meta(before)===meta(after) && ['rows','tableProof'].every(k=>
    JSON.stringify(before[k])===JSON.stringify(after[k].slice(0,before.rows.length)));
}

async function discover(page,goal,snapshot,documents){
  let address=page.url();
  const origin=new URL(address).origin;
  const byTitle=!goal.price && !goal.day && goal.query===(await page.title()).trim();
  const initial=await page.evaluate(snapshot,byTitle);
  if(initial.blocked)return initial;
  // An explicit section or column set already visible is stronger than a
  // general search widget. Bind it before considering a click or form fill.
  const regions=!goal.price && !goal.day && !goal.raw;
  const existing=regions && !byTitle && !initial.busy && await page.evaluate(collect,{
    query:goal.query,order:['table'],regions:true
  });
  if(existing?.ambiguous)return {diagnosis:'ambiguous_region'};
  const pinned=existing?.regionProof;
  const readingHere=byTitle || !!pinned;
  const hints=goal.hints||[], recipe=[],rows=new Map();
  let entryLabel;
  if(byTitle && !goal.raw && !initial.busy && !await control(page,next)){
    const grid=await require('./indexed_grid.cjs').indexed(page,goal,snapshot,address);
    if(grid)return grid;
  }
  const evidence=byTitle && !goal.raw && documents && address.startsWith('https://')
    ? await page.evaluate(documentEvidence) : null;
  let canonicalized=false, reconciled=false;
  if(documents && !readingHere && !goal.raw && !initial.busy && !initial.rows.length &&
     !await field(page,'origin')){
    const landing=await entry(page,documents,goal.price||goal.day?null:goal.query,!!await field(page,'query'));
    if(landing?.ambiguous)return {diagnosis:'ambiguous_region'};
    if(landing){
      address=landing.url;
      entryLabel=landing.label;
      const after=await page.evaluate(snapshot);
      if(after.blocked)return after;
      if(entryLabel && !after.title.includes(entryLabel))return {diagnosis:'scope_changed'};
      recipe.push('entry');
    }
  }
  const route=goal.origin && goal.destination && await field(page,'origin') && await field(page,'destination');
  const wanted=route?['origin','destination']:['query'];
  if(goal.day)wanted.push('day');
  const canSearch=!entryLabel && !readingHere && !!(await control(page,search)) && !!(await field(page,wanted[0]));
  const prefix=canSearch?[...recipe,...wanted,'search']:[...recipe];
  const hint=hints.find(h=>Array.isArray(h)&&!h.includes('index') &&
    shapes.includes(h[prefix.length]) && prefix.every((k,i)=>h[i]===k));
  const preferred=hint?.find(k=>shapes.includes(k));
  const order=[...new Set([readingHere && !goal.raw && 'table',preferred,...shapes].filter(Boolean))];
  const check=async()=>{
    if(new URL(page.url()).origin!==origin)return {blocked:true};
    const view=await page.evaluate(snapshot,true);
    if(view.blocked)return view;
  };
  const used=[], bound=[];
  let destination='', previous;
  const read=scroll=>page.evaluate(collect,{order,price:goal.price,raw:goal.raw===true,query:goal.query,
    regions:regions && readingHere,scroll});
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
  const start=destination||address;
  let currentPage=start, paged=false;
  let prior, frame, total, sampleScope, sampleTitle, complete=false, probes=0, ambiguous=false;
  const limit=goal.price||goal.raw?200:1000;
  const isolated=new Set();
  let staticRows;
  const end=Date.now()+9000;
  for(let batch=0;batch<12&&Date.now()<end;batch++){
    let last,stable=false;
    for(let tick=0;tick<22&&Date.now()<end;tick++){
      await page.waitForTimeout(105);
      const view=await page.evaluate(snapshot,true);
      if(view.blocked||new URL(page.url()).origin!==origin)return {blocked:true,gate:view.gate};
      if(view.busy){last=null;continue}
      const current=await read();
      if(!current)continue;
      if(pinned && JSON.stringify(current.regionProof)!==JSON.stringify(pinned))return {diagnosis:'scope_changed'};
      if(current.ambiguous){
        if(last==='ambiguous')return {diagnosis:'ambiguous_region'};
        last='ambiguous';continue;
      }
      if(!batch && previous && JSON.stringify(current.rows)===previous)continue;
      if(current.shape==='group' && !current.total && !current.rows.some(row=>row.href) && !goal.price)continue;
      const signature=JSON.stringify(current);
      if(signature===last && prior!==signature){frame=current;stable=true;prior=signature;break}
      last=signature;
    }
    if(!stable){
      if(frame)ambiguous=true;
      break;
    }
    if(page.url()!==currentPage || (evidence?.loaded && address!==evidence.loaded && !batch)){
      if(batch || !frame.tableProof || frame.total || frame.omitted || frame.shape!=='table' ||
         !sameDocument(evidence,documents,address,page.url(),goal.query))return {};
      currentPage=evidence.canonical;
      canonicalized=true;
    }
    const navigated=paged || (destination && destination===page.url());
    if(!navigated && !canonicalized && page.url()!==address)return {};
    if(!navigated)for(const key of used)if(await (await field(page,key))?.inputValue()!==goal[key])return {};
    if(batch && (frame.scope!==sampleScope || frame.title!==sampleTitle))return {diagnosis:'scope_changed'};
    if(!batch){sampleScope=frame.scope;sampleTitle=frame.title;total=frame.total;probes=frame.probes;recipe.push(frame.shape)}
    if(frame.total!==total)return {diagnosis:'scope_changed'};
    if(frame.omitted||frame.shape!==recipe.find(k=>shapes.includes(k)))ambiguous=true;
    // Only a stable, unpaginated native table has an independent ordered
    // traversal. Preserve row position there, even for non-unique labels.
    const more=await control(page,next);
    if(frame.regionProof && more)return {diagnosis:'ambiguous_region'};
    if(frame.redacted && (more || !frame.tableProof || goal.day || batch || recipe.length!==1))
      return {diagnosis:'incomplete'};
    if(frame.redacted)ambiguous=true;
    const partial=(frame.excluded || frame.redacted) && recipe.length===1 && !goal.day;
    if(!batch && !more && (!ambiguous || partial) && !total && frame.tableProof &&
       frame.tableProof.length===frame.rows.length && !goal.price && !goal.raw){
      staticRows=frame.rows;
      break;
    }
    if(canonicalized)return {};
    const before=rows.size,seen=new Set();
    for(const row of frame.rows){
      if(isolated.has(row.label))continue;
      // A collision inside one stable, non-price snapshot invalidates that
      // label, not independent neighbours. Never merge conflicting versions.
      if(paged && rows.has(row.label))return {diagnosis:'conflict'};
      if(seen.has(row.label)){
        ambiguous=true;
        if(!goal.price && !goal.raw){
          isolated.add(row.label);
          rows.delete(row.label);
          continue;
        }
      }
      seen.add(row.label);
      if(rows.has(row.label)&&JSON.stringify(rows.get(row.label))!==JSON.stringify(row))return {diagnosis:'conflict'};
      if(rows.size>=limit&&!rows.has(row.label)){ambiguous=true;break}
      rows.set(row.label,row);
    }
    if(!rows.size && isolated.size)return {diagnosis:'conflict'};
    if(total && rows.size>total)return {diagnosis:'conflict'};
    const link=more && await more.evaluate(e=>e.matches('a[href]')?e.href:'');
    if(link && !/^javascript:/i.test(link)){
      if(!documents || !total || ambiguous || goal.raw || goal.price || rows.size>=limit ||
         rows.size>=total || rows.size===before || batch===11 || await check()) {ambiguous=true;break}
      const nextURL=nextDocument(currentPage,link);
      if(!nextURL || documents.has(nextURL)){ambiguous=true;break}
      documents.add(nextURL);
      if(!(await page.goto(nextURL,{waitUntil:'domcontentloaded',timeout:3000}))?.ok() ||
         page.url()!==nextURL)return {diagnosis:'scope_changed'};
      currentPage=nextURL;
      paged=true;
      if(!recipe.includes('next'))recipe.push('next');
      continue;
    }
    if(more && (paged || await more.evaluate(e=>!!e.closest('nav,header,footer,[role=navigation] a[href]')))){
      ambiguous=true;break;
    }
    if(total && rows.size===total&&!ambiguous&&!more){complete=true;break}
    if(rows.size===before||rows.size>=limit||await check())break;
    if(more){
      if(await more.evaluate(e=>!!e.form && e.type==='submit'))break;
      await more.click({timeout:1200});
      if(!recipe.includes('next'))recipe.push('next');
    }else if((total>rows.size || (!total && frame.inner)) &&
             await read({shape:frame.shape,rows:JSON.stringify(frame.rows)})){
      if(!recipe.includes('scroll'))recipe.push('scroll');
    }else break;
  }
  const gate=await check();
  if(gate)return gate;
  if(!frame)return {diagnosis:'no_stable_region'};
  if(page.url()!==currentPage)return {};
  let tableProof;
  if(staticRows){
    // Reobserve successive appends without replaying any user action.
    let settled=false;
    for(let attempt=0;attempt<6 && Date.now()<end;attempt++){
      await page.waitForTimeout(240);
      const before=await page.evaluate(snapshot,true);
      if(before.blocked)return before;
      if(page.url()!==currentPage)return {diagnosis:'scope_changed'};
      if(before.busy)continue;
      const again=await read();
      const view=await page.evaluate(snapshot,true);
      if(view.blocked)return view;
      if(view.busy || page.url()!==currentPage || await control(page,next) ||
         (canonicalized && JSON.stringify(await page.evaluate(documentEvidence))!==JSON.stringify(evidence)))
        return {diagnosis:'scope_changed'};
      const signature=JSON.stringify(again);
      if(signature===prior){settled=true;break}
      if(frame.excluded || recipe.length!==1 || !extendsTable(frame,again))return {diagnosis:'scope_changed'};
      frame=again;
      staticRows=frame.rows;
      prior=signature;
      reconciled=true;
    }
    if(!settled)return {diagnosis:'no_stable_region'};
    tableProof=frame.tableProof;
  }
  // A stronger table match can end discovery before the suggested probe.
  // Do not penalize a method that was not actually tried.
  const attempted=hint && probes>order.indexOf(preferred) ? hint : undefined;
  const diagnosis=complete?'verified':rows.size>=limit?'display_limit':ambiguous?'incomplete':total?'remaining':'unknown_total';
  return {rows:staticRows||[...rows.values()],tableProof,sectionProof:staticRows?frame.sectionProof:undefined,
    regionProof:staticRows?frame.regionProof:undefined,redacted:staticRows?frame.redacted:undefined,
    spanProof:staticRows?frame.spanProof:undefined,excluded:staticRows?frame.excluded:undefined,multiple:!!frame.multiple,total,complete,diagnosis,recipe,probes,scope:frame.scope,title:frame.title,entry:address,entryLabel,
    used,bound,attempted:attempted||[],reused:!!attempted&&JSON.stringify(attempted)===JSON.stringify(recipe),
    repaired:!!hint&&!recipe.includes(preferred),reconciled:canonicalized||reconciled,
    url:canonicalized?evidence.loaded:start};
}
module.exports={discover};
