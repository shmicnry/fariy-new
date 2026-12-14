// All artwork is local geometry. A unique paint namespace prevents one message
// from losing its gradients when a different card scrolls out of the thread.
let serial = 0;
export function renderTodoSky(ui, header, mood, layout = 'card') {
    const doc = header.ownerDocument;
    if (!doc?.createElementNS) return;
    const layer = ui.el('span', '', 'todo-sky');
    layer.setAttribute('aria-hidden', 'true');
    const add = (parent, tag, attrs = {}) => {
        const shape = doc.createElementNS('http://www.w3.org/2000/svg', tag);
        for (const [name, value] of Object.entries(attrs)) shape.setAttribute(name, value);
        parent.append(shape);
        return shape;
    };
    const path = (root, d, fill, attrs) => add(root, 'path', {d, fill, ...attrs});
    const oval = (root, cx, cy, rx, ry, fill, attrs) =>
        add(root, 'ellipse', {cx, cy, rx, ry, fill, ...attrs});
    const line = (root, d, stroke, width = 1.5) =>
        path(root, d, 'none', {stroke, 'stroke-width':width, 'stroke-linecap':'round'});
    const svg = add(layer, 'svg', {width:'100%',height:'100%',focusable:'false','aria-hidden':'true'});
    const defs = add(svg, 'defs');
    const prefix = 'fairy-todo-' + (++serial) + '-';
    const paint = (name, stops, properties = {}, radial = false) => {
        const id = prefix + name;
        const node = add(defs, radial ? 'radialGradient' : 'linearGradient', {id,...properties});
        for (const [offset, color, opacity = 1] of stops) {
            add(node, 'stop', {offset, 'stop-color':color, 'stop-opacity':opacity});
        }
        return 'url(#' + id + ')';
    };
    const white = '#fff', ink = '#283464', gold = '#ffb842';
    const sky = paint('sky', [[0,'var(--sky-start,#eff4ff)'],[.46,'var(--sky-start,#eff4ff)'],[1,'var(--sky-end,#c1d7ff)']]);
    const haze = paint('haze', [[0,'var(--sky-halo,#fff7e8)',.96],[1,'var(--sky-halo,#fff7e8)',0]], {}, true);
    const feathers = paint('wings', [[0,white],[.5,'#d9f6ff'],[1,'#95b6ff']], {x2:'.25',y2:'1'});
    const pearl = paint('pearl', [[0,white],[.52,'#fafcff'],[.86,'#d5e1ff'],[1,'#b0bff5']], {cx:'.40',cy:'.25',r:'.82'}, true);
    const shine = paint('light', [[0,'#fffbe1'],[.42,'#ffe48a'],[1,gold]], {x2:'.45',y2:'1'});
    const solo = layout === 'portrait';
    if (!solo) add(svg, 'rect', {width:'100%',height:'100%',fill:sky});
    const landscape = add(svg,'svg',{width:'100%',height:'100%',viewBox:'0 0 286 96',preserveAspectRatio:'none'});
    if (solo) landscape.setAttribute('display','none');
    oval(landscape,224,54,84,65,haze);
    path(landscape,'M122 96 Q149 93 173 82 T220 81 Q238 84 252 74 T286 58 V96Z',
        'var(--sky-far,#98b0ed)',{opacity:'.34'});
    path(landscape,'M153 96 Q173 85 197 88 T243 85 T286 71 V96Z','var(--sky-near,#738fdd)',{opacity:'.28'});
    path(landscape,'M145 96 Q175 93 191 87 T230 87 Q253 93 286 79 V96Z',white,{opacity:'.42'});
    if (layout === 'banner') {
        // The long header has room for a second, distant constellation.
        const trail = add(svg,'svg',{class:'sky-trail',x:'39%',width:'58%',height:'100%',viewBox:'0 0 440 96',preserveAspectRatio:'xMidYMid meet'});
        path(trail,'M8 70Q60 11 116 39T215 49Q243 32 218 24Q195 20 196 37Q208 73 300 44',
            'none',{stroke:white,'stroke-width':1.8,'stroke-dasharray':'3 7','stroke-linecap':'round',opacity:.9});
        for (const [x,y,k] of [[30,22,4],[106,62,6],[173,19,4],[270,69,4],[421,39,7],[382,17,3]]) {
            path(trail,'M0 -1 Q.14 -.16 1 0 Q.14 .16 0 1 Q-.14 .16 -1 0 Q-.14 -.16 0 -1Z',
                white,{transform:'translate('+x+' '+y+') scale('+k+')'});
        }
        const letter = add(trail,'g',{transform:'translate(116 29) rotate(-12)'});
        add(letter,'rect',{width:27,height:19,rx:4,fill:white,stroke:'#b0c4fa'});
        line(letter,'M2 3L13.5 12 25 3','#88a4ee');
        oval(letter,13.5,11,2.5,2.5,shine);
    }
    const scene = add(svg,'svg',{x:solo ? 0 : '62%',y:0,width:solo ? '100%' : '38%',height:'100%',viewBox:'0 0 116 96',preserveAspectRatio:'xMidYMid meet'});
    const star = (x,y,r,fill) => path(scene, 'M0 -1 Q.12 -.14 .78 0 Q.12 .14 0 1 Q-.12 .14 -.78 0 Q-.12 -.14 0 -1Z',
        fill, {transform:'translate('+x+' '+y+') scale('+r+')'});
    const done = mood === 'done', rest = mood === 'rest';
    star(14,37,5,white);
    star(88,18,6,white);
    star(98,56,4,shine);
    star(31,16,3.5,shine);
    for (const [x,y,r] of [[9,57,1.4],[27,26,1.3],[72,12,1.2],[103,30,1.7],[82,67,1.4]]) oval(scene,x,y,r,r,white);
    const ground = oval(scene,56,81,done ? 14 : 19,2.8,'#627bc4',{opacity:'.24'});
    ground.setAttribute('transform','rotate(-3 56 81)');
    const pet = add(scene,'g',{transform:rest ? 'translate(0 6)' : done ? 'translate(0 -4)' : 'rotate(-5 55 49)'});
    const rim = {stroke:white,'stroke-width':1.3,'stroke-linejoin':'round'};
    path(pet,'M41 57 C28 58 14 49 17 34 C26 32 38 40 41 57Z',feathers,rim);
    path(pet,'M38 56 Q28 48 20 55 Q24 67 38 61Z',feathers,rim);
    path(pet,'M69 55 C72 39 86 29 98 32 C98 48 85 58 69 55Z',feathers,rim);
    path(pet,'M72 55 Q84 48 94 55 Q89 67 70 60Z',feathers,rim);
    line(pet,'M76 51 Q83 42 92 38 M35 51 Q29 43 22 39',white,1.5);
    oval(pet,47,68,5,6,pearl,rim);
    oval(pet,65,68,5,6,pearl,rim);
    path(pet,'M33 52 C33 40 41 33 51 31 Q58 29 60 23 Q66 26 64 33 C74 37 79 45 78 54 C76 66 67 71 55 71 C42 71 33 64 33 52Z',pearl,rim);
    if (done) {
        line(pet,'M42 60 Q32 60 30 50 M69 60 Q79 60 81 50',white,6);
        for (const [x,y] of [[25,66],[77,22],[93,65]]) star(x,y,4,shine);
    } else {
        oval(pet,37,60,4.8,5.3,white);
        oval(pet,71,60,4.8,5.3,white);
    }
    oval(pet,41,55,4.2,2.4,'#ffb9bd',{opacity:'.81'});
    oval(pet,66,55,4.2,2.4,'#ffb9bd',{opacity:'.81'});
    for (const x of [45,62]) {
        if (done || rest) {
            line(pet, 'M'+(x-3)+' 51 q3 '+(done ? '-5.6' : '4.4')+' 6 0',ink,2.2);
        } else {
            oval(pet,x,50,2.6,3.8,ink);
            oval(pet,x-.7,48.8,.87,1,white);
        }
    }
    if (done) path(pet,'M50 54 Q53 55 57 54 Q54 62 50 54Z',ink);
    else line(pet,'M51 54 Q53.5 57.5 56 54',ink,1.5);
    if (rest) {
        path(scene,'M61 13 A7 7 0 1 0 67 24 Q57 25 61 13Z',shine);
    } else {
        star(56,done ? 14 : 17,9,shine);
        star(55,done ? 13 : 16,3.4,white);
    }
    header.append(layer);
}
