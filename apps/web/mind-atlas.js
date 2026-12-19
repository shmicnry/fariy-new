export const capabilityNote = '可在「认知与经验」核实状态、管理授权。组合关系不代表已经获得许可。';

// These are display records, not evidence, new memories or executable actions.
function awarenessRecords(data, active) {
    const rows = key => Array.isArray(data?.[key]) ? data[key] : [];
    const facts = (key, category) => rows(key).map((title, index) => ({
        id:'awareness:' + key + ':' + index, category, title
    }));
    const capabilities = rows('capabilities').map(item => ({
        id:'awareness:capability:' + item.key, category:'能力与限制', kind:'capability', title:item.label,
        state:item.state, detail:item.detail, related:[...new Set(item.related || [])]
    }));
    // A turn has one task and its timestamp stays fixed as newer turns arrive.
    const tasks = rows('tasks').map((task, index) => ({
        id:'awareness:task:' + (task.updated_at || index), category:'心流 · 近期任务', kind:'task', title:task.goal,
        state:task.state, detail:task.next_step, updated_at:task.updated_at,
        detailLabel:['已完成','已取消'].includes(task.state) ? '回执' : '下一步'
    }));
    const methods = active ? rows('methods') : [];
    const review = active && data?.judgment;
    const texts = arr => Array.isArray(arr) && arr.every(s => typeof s === 'string');
    let judgment;
    if (review && texts(review.basis) && texts(review.seed_ids) &&
        texts([review.focus, review.approach, review.uncertainty, review.next_step])) {
        const {focus, approach, basis, seed_ids, uncertainty, next_step} = review;
        judgment = {focus, approach, basis, seed_ids, uncertainty, next_step};
    }
    return {
        judgment,
        decisions:(active ? rows('decisions') : []).filter(item =>
            ['read','compare','search','format','review'].includes(item?.kind)
            && ['verified','partial','blocked','disputed'].includes(item.state)
            && texts(item.steps) && item.steps.length > 0 && item.steps.length <= 8
            && item.steps.every(step => ['check','read','verify','compute','search','format','context','desktop','observe','correct','restricted'].includes(step))
            && [item.fallback,item.learned,item.continued].every(v => typeof v === 'boolean'))
            .slice(0,5).map(({kind,state,steps,fallback,learned,continued}) =>
                ({kind,state,steps:[...steps],fallback,learned,continued})),
        methods:new Set(methods.map(m => m?.id)).size !== methods.length ? [] : methods.filter(m =>
            typeof m?.id === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(m.id)
            && Number.isSafeInteger(m.revision) && m.revision > 0
            && [m.successes, m.failures].every(n => Number.isSafeInteger(n) && n >= 0)
            && [m.goal, m.method, m.state].every(s => typeof s === 'string' && s.trim()) && typeof m.detail === 'string')
            .map(({id,revision,goal,method,successes,failures,state,detail,trials,matches}) =>
                ({id,revision,goal,method,successes,failures,state,detail,
                 ...([trials,matches].every(Number.isSafeInteger) && trials > 0 && matches >= 0 && matches <= trials
                      ? {trials,matches} : {})})),
        overview:rows('overview').filter(item => ['goal','delivery','review'].includes(item?.kind)
            && ['title','state','detail','next_step'].every(key => typeof item[key] === 'string'))
            .map(({kind,title,state,detail,next_step}) => ({kind,title,state,detail,next_step})),
        capabilities, tasks, owner:facts('owner','主人的目标与偏好'),
        environment:facts('environment','环境与执行回执'), experiences:facts('experiences','经验与改进')
    };
}

// Only resolve explicit, unique labels. Combinations do not imply a dependency or permission.
function combinations(capabilities) {
    const labels = new Map();
    for (const item of capabilities) labels.set(item.title, labels.has(item.title) ? null : item.id);
    const pairs = new Map();
    for (const item of capabilities) {
        for (const label of item.related) {
            const target = labels.get(label);
            if (!target || target === item.id) continue;
            const pair = [item.id, target].sort();
            pairs.set(JSON.stringify(pair), pair);
        }
    }
    return [...pairs.values()];
}

// The web console renders all atlas nodes from one snapshot.
export function mindTopology(snapshot) {
    const memories = snapshot.memories || [], courses = snapshot.courses || [];
    const turns = snapshot.pending_turns || [], goals = snapshot.goals || [], sources = snapshot.sources || [];
    const seeds = (snapshot.seeds || []).map(seed => ({...seed, title:seed.statement}));
    const subjects = [['owner','关于你'],['assistant','关于 Fairy']].flatMap(([subject,title]) => {
        const ids = memories.filter(m => m.subject === subject).map(m => m.id);
        return ids.length ? [{id:'subject:'+subject,kind:'subject_summary',title,memory_ids:ids}] : [];
    });
    const awareness = awarenessRecords(snapshot.awareness, snapshot.embodiment?.state === '运行中');
    const {capabilities, tasks} = awareness;
    // Additional atlas nodes must not change the independent owner and history lists.
    const owner = [...awareness.owner], environment = [...awareness.environment], experiences = [...awareness.experiences];
    const body = snapshot.embodiment;
    if (body) {
        const fact = (id, title, category, detail) => ({id:'body:'+id, title, category, detail});
        owner.push(fact('identity', body.identity+' · '+body.host, '当前身体', body.state+' · '+body.health));
        body.senses.forEach((title,i)=>environment.push(fact('sense'+i,title,'感官状态','按当前共享状态核对')));
        body.tools.forEach((title,i)=>environment.push(fact('tool'+i,title,'可用工具','执行前重新核对范围')));
        body.experiences.filter(x=>x.state==='已确认').forEach(x=>experiences.push(fact(x.id,x.title,'共同经历',x.detail)));
    }
    const checkpoints = (body?.goals || []).map(item=>({...item,id:'checkpoint:'+item.id,category:'待续目标'}));
    const groups = [
        ['前五识 · 感知接入',environment.length?'输入、原文与回执':'输入与原文',[...turns,...sources,...environment]],
        ['意识层 · 工作面',tasks.length?'课程、目标与任务':'课程与目标',[...courses,...goals,...tasks,...checkpoints]],
        ['末那识 · 自我与关系',owner.length || capabilities.length?'主体、偏好与能力':'按已确认主体归集',[...subjects,...owner,...capabilities]],
        ['阿赖耶识 · 藏识与种子',experiences.length?'记忆、种子与经验':'确认记忆与种子线索',[...memories,...seeds,...experiences]]
    ];
    const all = new Map(groups.flatMap(([name,,entries],layer) => entries.map(record => [record.id,{record,name,layer}])));
    const nodeTitle = r => r.title || r.text || (r.kind === 'evidence' ? '对话原文' : r.id);
    const sourceRecords = new Map(sources.map(r=>[r.id,r]));
    const edges = [...all.values()].flatMap(({record}) => [...new Set([
        ...(record.memory_ids || []), ...(record.source_ids || []), ...(record.evidence_id ? [record.evidence_id] : [])
    ])].filter(id => all.has(id) && id !== record.id).map(id=>[id,record.id]));
    edges.push(...combinations(capabilities));
    return {memories,courses,turns,goals,sources,seeds,groups,all,sourceRecords,nodeTitle,edges,awareness};
}

// Settle the visible records once per filter/page. Camera movement only projects these positions.
function layoutNetwork(ids, edges) {
    const points = new Map();
    for (const [index,id] of [...ids].sort().entries()) {
        const angle = index * Math.PI * (3 - Math.sqrt(5));
        const spread = Math.sqrt(index + .5);
        points.set(id,{x:spread*Math.cos(angle), y:spread*Math.sin(angle), z:.55*Math.sin(index*1.9)});
    }
    const nodes = [...points.values()];
    const links = edges.map(([a,b]) => [points.get(a),points.get(b)]);
    // Repulsion leaves room between records. Springs pull only linked pairs together.
    for (let step=0; step<80; step++) {
        for (const p of nodes) { p.dx=-.025*p.x; p.dy=-.025*p.y; }
        for (let i=0; i<nodes.length; i++) {
            for (let j=0; j<i; j++) {
                const a=nodes[i], b=nodes[j], x=a.x-b.x, y=a.y-b.y;
                const distance=Math.max(.1,Math.hypot(x,y));
                const force=.22 / distance**3;
                a.dx+=x*force; a.dy+=y*force;
                b.dx-=x*force; b.dy-=y*force;
            }
        }
        for (const [a,b] of links) {
            const x=b.x-a.x, y=b.y-a.y;
            const spring=.22*(1-1/Math.max(.1,Math.hypot(x,y)));
            a.dx+=x*spring; a.dy+=y*spring;
            b.dx-=x*spring; b.dy-=y*spring;
        }
        for (const p of nodes) {
            const rate=.65 / Math.max(1,Math.hypot(p.dx,p.dy));
            p.x+=rate*p.dx; p.y+=rate*p.dy;
        }
    }
    if (nodes.length) {
        const middle=axis=>(Math.max(...nodes.map(p=>p[axis]))+Math.min(...nodes.map(p=>p[axis])))/2;
        const cx=middle('x'), cy=middle('y'), cz=middle('z');
        const extent=Math.max(1,...nodes.map(p=>Math.hypot(p.x-cx,p.y-cy,p.z-cz)));
        for (const p of nodes) {
            p.x=(p.x-cx)/extent; p.y=(p.y-cy)/extent; p.z=(p.z-cz)/extent;
        }
    }
    return points;
}

export function mountMindAtlas(root, snapshot, {readSource, showLayers=true, onLocate, state={}, topology=mindTopology(snapshot)} = {}) {
    const {groups, all, sources, seeds, nodeTitle, edges} = topology;
    const colors = ['#85c1ff','#ffd28b','#ffafcf','#c5adff'];
    const peers = new Map([...all.keys()].map(id=>[id,[]]));
    for (const [a,b] of edges) { peers.get(a).push(b); peers.get(b).push(a); }
    const sourceIds = new Set(sources.map(r=>r.id));
    const el = (tag, label, cls) => {
        const node = document.createElement(tag);
        if (label !== undefined) node.textContent=label;
        if (cls) node.className=cls;
        return node;
    };
    const control = (label,perform) => {
        const b=el('button',label);b.type='button';b.onclick=perform;return b;
    };
    root.classList.add('mind-atlas');root.replaceChildren();
    const tools=el('div',undefined,'atlas-tools'), term=el('input'), scope=el('select');
    term.type='search';term.placeholder='查找节点';term.setAttribute('aria-label','查找星图节点');
    scope.setAttribute('aria-label','选择识海层');scope.add(new Option('全部层次',''));
    groups.forEach(([name],i)=>scope.add(new Option(name,String(i))));
    tools.append(term,scope);
    const mode=control('分层目录',()=>{listMode=!listMode;mode.textContent=listMode?'返回星图':'分层目录';paint();});
    if(showLayers)tools.append(mode);
    const body=el('div',undefined,'atlas-body'), plot=el('div',undefined,'atlas-plot'), field=el('div',undefined,'atlas-field');
    const paper=el('canvas'), count=el('small',undefined,'atlas-count'), detail=el('aside',undefined,'atlas-detail');
    paper.setAttribute('aria-hidden','true');detail.setAttribute('aria-label','星图节点详情');
    const viewport=el('div',undefined,'atlas-viewport');
    const dialog=el('dialog',undefined,'atlas-expanded');
    dialog.setAttribute('aria-label','识海星图');
    const zoomTools=el('div',undefined,'atlas-zoom');
    const minus=control('−',()=>setZoom(zoom-25)), plus=control('＋',()=>setZoom(zoom+25));
    const reset=control('100%',()=>setZoom(100));
    for(const [button,label] of [[minus,'缩小星图'],[plus,'放大星图'],[reset,'恢复原始比例']]){
        button.setAttribute('aria-label',label);button.title=label;
    }
    let zoom=state.zoom ?? 100, yaw=state.yaw ?? -.24, pitch=state.pitch ?? .23;
    let frame=0;
    function scheduleFrame(){
        if(!frame)frame=requestAnimationFrame(()=>{frame=0;highlight();});
    }
    function setZoom(value){
        zoom=Math.max(50,Math.min(250,Math.round(value)));
        state.zoom=zoom;
        reset.textContent=zoom+'%';
        minus.disabled=zoom===50;plus.disabled=zoom===250;
        scheduleFrame();
    }
    function rotate(dx,dy){
        state.yaw=yaw=(yaw+dx)%(2*Math.PI);
        state.pitch=pitch=Math.max(-Math.PI/2,Math.min(Math.PI/2,pitch+dy));
        scheduleFrame();
    }
    let drag=null, dragged=false;
    field.onpointerdown=event=>{
        if(listMode || event.button!==0 || !event.isPrimary)return;
        dragged=false;
        drag={id:event.pointerId,x:event.clientX,y:event.clientY};
        event.target.setPointerCapture(event.pointerId);
    };
    field.onpointermove=event=>{
        if(!drag || event.pointerId!==drag.id)return;
        const dx=event.clientX-drag.x, dy=event.clientY-drag.y;
        if(!dragged && Math.hypot(dx,dy)<4)return;
        dragged=true;field.classList.add('rotating');
        const speed=3/(Math.max(100,Math.min(field.clientWidth,field.clientHeight))*zoom/100);
        rotate(dx*speed,dy*speed);
        drag.x=event.clientX;drag.y=event.clientY;
    };
    field.onlostpointercapture=field.onpointerup=field.onpointercancel=event=>{
        if(drag?.id===event.pointerId){drag=null;field.classList.remove('rotating');}
    };
    field.addEventListener('click',event=>{
        if(dragged && event.detail){event.stopPropagation();dragged=false;}
    },true);
    field.addEventListener('wheel',event=>{
        if(listMode || !event.deltaY)return;
        event.preventDefault();
        const unit=event.deltaMode===1?16:event.deltaMode===2?field.clientHeight:1;
        const delta=event.deltaY*unit;
        setZoom(zoom-Math.sign(delta)*Math.max(1,Math.min(30,Math.round(Math.abs(delta)*.15))));
    },{passive:false});
    field.setAttribute('aria-label','识海关系图，按方向键旋转');
    field.setAttribute('role','group');
    field.onkeydown=event=>{
        const step={ArrowLeft:[-.12,0],ArrowRight:[.12,0],ArrowUp:[0,-.12],ArrowDown:[0,.12]}[event.key];
        if(listMode || !step)return;
        event.preventDefault();rotate(...step);
    };
    const expand=control('铺满窗口',()=>{
        if(dialog.open){closeExpanded();return;}
        dialog.append(tools,body);
        expand.textContent='退出大图';
        dialog.showModal();
        expand.focus();
    });
    function closeExpanded(){
        if(!dialog.open)return;
        dialog.close();
        root.insertBefore(tools,dialog);root.insertBefore(body,dialog);
        expand.textContent='铺满窗口';
        expand.focus({preventScroll:true});
    }
    dialog.oncancel=event=>{event.preventDefault();closeExpanded();};
    zoomTools.append(minus,reset,plus);tools.append(zoomTools,expand);
    field.append(paper);viewport.append(field);plot.append(viewport,count);body.append(plot,detail);root.append(tools,body,dialog);
    term.value=state.query || '';
    scope.value=state.layer || '';
    let selected=(all.has(state.selected) && state.selected) || snapshot.attention?.focus?.node_id || seeds[0]?.id || all.keys().next().value;
    let anchor=all.has(state.anchor) ? state.anchor : selected, neighbourhood=all.has(state.neighbourhood) ? state.neighbourhood : null, listMode=Boolean(state.listMode), page=state.page || 0, dots=new Map(), selectionButtons=new Map(), visibleEdges=[];
    function select(id, focus=false) {
        selected=id;state.selected=id;
        if(!selectionButtons.has(id)){anchor=id;page=0;paint();}
        else {highlight();inspect();}
        if(focus)selectionButtons.get(id)?.focus({preventScroll:true});
    }
    function locate(id) {
        neighbourhood=all.get(id)?.record.kind==='capability' && peers.get(id)?.length ? id : null;
        term.value='';scope.value='';anchor=id;page=0;selected=id;paint();
        selectionButtons.get(id)?.focus({preventScroll:true});
    }
    function highlight(){
        for(const [id,b] of selectionButtons)b.setAttribute('aria-pressed',String(id===selected));
        const width=field.clientWidth,height=field.clientHeight;
        if(listMode || !width || !height)return;
        const ratio=Math.min(devicePixelRatio||1,2);
        if(paper.width!==Math.round(width*ratio) || paper.height!==Math.round(height*ratio)){
            paper.width=Math.round(width*ratio);paper.height=Math.round(height*ratio);
        }
        const ctx=paper.getContext('2d');
        ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,width,height);
        if(!dots.size)return;
        const radius=Math.min(width,height)*.43*zoom/100;
        const cx=width/2, cy=height/2;
        const cosY=Math.cos(yaw),sinY=Math.sin(yaw),cosP=Math.cos(pitch),sinP=Math.sin(pitch);
        function project(point){
            const x=point.x*cosY+point.z*sinY, z=point.z*cosY-point.x*sinY;
            return {x:cx+radius*x,y:cy-radius*(point.y*cosP-z*sinP),z:point.y*sinP+z*cosP};
        }
        const projected=new Map();
        for(const [id,point] of dots){
            const pos=project(point),button=selectionButtons.get(id);
            projected.set(id,pos);
            button.style.left=pos.x+'px';button.style.top=pos.y+'px';
            const labelMargin=Math.min(width*.15,82);
            const labelX=Math.max(labelMargin,Math.min(width-labelMargin,pos.x));
            button.style.setProperty('--label-offset',(labelX-pos.x)+'px');
            button.style.zIndex=String(Math.round((1+pos.z)*100)+1);
            button.style.setProperty('--depth',String((1+pos.z)/2));
        }
        for(const [a,b] of visibleEdges){
            const first=projected.get(a),last=projected.get(b),active=a===selected||b===selected;
            ctx.strokeStyle=active?'#d7d8ffe0':'#9ab3ed9e';
            ctx.lineWidth=active?1.6:1;ctx.beginPath();ctx.moveTo(first.x,first.y);
            ctx.lineTo(last.x,last.y);ctx.stroke();
        }
    }
    function inspect(){
        detail.replaceChildren();const entry=all.get(selected);
        if(!entry){detail.append(el('p','暂无可查看的节点'));return;}
        const {record,name,layer}=entry;
        const eyebrow=el('small',record.category || name);eyebrow.style.color=colors[layer];
        detail.append(eyebrow,el('h3',nodeTitle(record)));
        if(record.category && record.state)detail.append(el('strong',record.state));
        if(record.category && record.detail)detail.append(el('p',(record.detailLabel?record.detailLabel+' · ':'')+record.detail));
        if(record.kind==='capability')detail.append(el('p',capabilityNote));
        if(record.kind==='tendency_seed')detail.append(el('p',record.memory_count+' 条确认记忆 · '+record.source_count+' 个来源簇'));
        const attention=snapshot.attention, point=[attention?.focus,...(attention?.alternatives||[])].find(x=>x?.node_id===selected);
        if(point)detail.append(el('p',(point===attention.focus?'心光 · ':'备选 · ')+point.reason));
        if(onLocate)detail.append(control('在四层中定位',()=>{closeExpanded();onLocate(selected);}));
        const linked=peers.get(selected)||[];
        if(linked.length){
            const focus=control(neighbourhood===selected?'返回全图':'聚焦这些关联',()=>{
                neighbourhood=neighbourhood===selected?null:selected;anchor=selected;page=0;paint();
            });detail.append(focus);
            const caption=record.kind==='capability'?'可组合的能力':'关联节点';
            const links=el('details');links.open=true;links.append(el('summary',caption+' · '+linked.length));
            const batch=el('div',undefined,'atlas-links');links.append(batch);
            let shown=0;const add=()=>{
                more.remove();
                for(const id of linked.slice(shown,shown+8)){
                    batch.append(control(nodeTitle(all.get(id).record),()=>locate(id)));
                }
                shown+=8;if(shown<linked.length)batch.append(more);
            };const more=control('查看更多关联',add);add();detail.append(links);
        }
        const refs=sourceIds.has(selected)?[selected]:(record.evidence_ids||record.source_ids||[]).filter(id=>sourceIds.has(id));
        if(readSource && refs.length){
            const box=el('div',undefined,'atlas-evidence');detail.append(box);
            [...new Set(refs)].forEach((id,i)=>{
                const quote=el('blockquote');quote.hidden=true;
                const label=refs.length===1?'查看原文':'查看原文 '+(i+1);
                const b=control(label,async()=>{
                    if(!quote.hidden && quote.dataset.ready){quote.hidden=true;b.textContent=label;}
                    else{
                        quote.hidden=false;b.disabled=true;quote.textContent='正在读取…';
                        try{const value=await readSource(id);quote.textContent=value||'来源无正文';quote.dataset.ready='1';b.textContent='收起原文';}
                        catch{quote.textContent='原文暂时不可用';b.textContent='重试读取';}
                        finally{b.disabled=false;}
                    }
                    b.setAttribute('aria-expanded',String(!quote.hidden));
                });b.setAttribute('aria-expanded','false');box.append(b,quote);
            });
        }
    }
    function paint(){
        selectionButtons.clear();field.replaceChildren(paper);count.replaceChildren();
        const q=term.value.trim().toLocaleLowerCase();
        const area=neighbourhood ? new Set([neighbourhood,...peers.get(neighbourhood)]) : null;
        const ids=[...all].filter(([id,n])=>(!area || area.has(id)) && (!scope.value||String(n.layer)===scope.value) &&
            (!q||(n.name+' '+nodeTitle(n.record)).toLocaleLowerCase().includes(q))).map(([id])=>id);
        const ordered=[...new Set([anchor,...(peers.get(anchor)||[]),...ids])].filter(id=>all.has(id));
        const allowed=new Set(ids), matches=ordered.filter(id=>allowed.has(id));
        if(listMode)matches.sort((a,b)=>all.get(a).layer-all.get(b).layer);
        const limit=listMode?24:(field.clientWidth<540?11:23);
        page=Math.max(0,Math.min(page,Math.ceil(matches.length/limit)-1));
        const visible=matches.slice(page*limit,(page+1)*limit);
        if(!visible.includes(selected))selected=visible[0];
        field.classList.toggle('atlas-list',listMode);paper.hidden=listMode;
        viewport.classList.toggle('is-list',listMode);zoomTools.hidden=listMode;
        if(!visible.length)field.append(el('p',all.size?'没有匹配的节点':'尚无可展示的记录','atlas-empty'));
        field.tabIndex=listMode?-1:0;
        field.classList.toggle('show-labels',visible.length<=8);
        let previousLayer;
        visible.forEach(id=>{
            const n=all.get(id);const b=control(listMode?nodeTitle(n.record):'',()=>select(id));
            if(listMode && previousLayer!==n.layer){
                field.append(el('h4',n.name,'atlas-list-heading'));previousLayer=n.layer;
            }
            b.className=listMode?'atlas-list-node':'atlas-star';
            b.setAttribute('aria-label',n.name+'：'+nodeTitle(n.record));b.title=nodeTitle(n.record);
            b.style.setProperty('--star',colors[n.layer]);selectionButtons.set(id,b);
            if(!listMode){
                const orb=el('span',undefined,'atlas-orb');
                const diameter=Math.min(19,9+(peers.get(id)||[]).length);
                orb.style.width=orb.style.height=diameter+'px';
                b.append(orb,el('span',nodeTitle(n.record),'atlas-star-title'));
            }
            field.append(b);
        });
        visibleEdges=edges.filter(([a,b])=>selectionButtons.has(a)&&selectionButtons.has(b));
        dots=listMode?new Map():layoutNetwork(visible,visibleEdges);
        count.append(el('span',visible.length+' / '+matches.length+' 个节点'));
        if(matches.length>limit){
            const prev=control('上一组',()=>{page--;paint()}),next=control('下一组',()=>{page++;paint()});
            prev.disabled=page===0;next.disabled=(page+1)*limit>=matches.length;count.append(prev,next);
        }
        if(!listMode && visible.length)count.append(el('span','拖动旋转 · 滚轮缩放','atlas-gesture'));
        Object.assign(state,{query:term.value,layer:scope.value,selected,anchor,neighbourhood,listMode,page});
        mode.textContent=listMode?'返回星图':'分层目录';
        highlight();inspect();
    }
    term.oninput=scope.onchange=()=>{neighbourhood=null;page=0;paint()};
    let lastWidth=field.clientWidth;
    const observer=new ResizeObserver(()=>{if(field.clientWidth!==lastWidth){lastWidth=field.clientWidth;paint();}else highlight()});
    observer.observe(field);paint();setZoom(zoom);
    return {dispose(){observer.disconnect();cancelAnimationFrame(frame);closeExpanded()},refresh:paint,locate};
}
