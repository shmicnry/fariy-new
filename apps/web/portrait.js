// V29. Shared with the bundled iPhone renderer. Never execute downloaded rig code.
(() => {
    'use strict';
    const calibrated = new Map([
        // Same original in the desktop PNG and bundled mobile JPEG.
        ['1973465fc906f088a3e2e749f4afa62aa1127ee43ccb046a2be7d51bb9fa81b0','original'],
        ['f1f6dea6a88ef7c39cf024896db5742c1108dc2a2bbf0a617f3127be7727b244','original'],
        ['f3da6631185c34549975e92b8004a98849ee33e2d65de14de1074a8984b3b996','pearl'],
        ['c1dedb9489df3c7c66ff85d164840fd9483c9f85bb34f54a2e44bbcb25a8aa8f','sage'],
        ['1e61f7b2abb1fa62d54425fe392b1aff28ec0dc4296e6975b095031777b77895','lilac']
    ]);
    function decode(track, duration) {
        if (track?.v !== 1 || typeof track.frames !== 'string' || track.frames.length > 1336 ||
            !(duration > 0 && duration < 41)) return null;
        let raw;
        try { raw = atob(track.frames); } catch { return null; }
        if (!raw.length || raw.length > 1000 || Math.abs(raw.length/25-duration) > .16) return null;
        return t => {
            if (!(t >= 0 && t < duration)) return [0,0];
            const n = t*25, i = Math.floor(n), u = n-i;
            const a = raw.charCodeAt(i)|0, b = raw.charCodeAt(i+1)|0;
            return [((a&63)*(1-u)+(b&63)*u)/63, ((a>>6)*(1-u)+(b>>6)*u)/3];
        };
    }

    // Coordinates in thousandths of the original square. Three separate surfaces
    // meet at the lip line. The lower face rotates around the mandibular joint.
    const vertex = `
    attribute vec3 grid;
    uniform vec4 motion; // opening, brightness, yaw, pitch
    uniform vec4 eyes;   // blink, gaze, nod roll, smile
    uniform float lilac;
    varying vec2 tex;
    varying vec3 oral;
    varying vec3 lid;
    float bell(vec2 p) {return exp(-dot(p,p));}
    mat2 rot(float a){return mat2(cos(a),sin(a),-sin(a),cos(a));}
    void main(){
        float x=grid.x;
        float m=(x-575.)/55.;
        float seam=512.+clamp(m,-1.,1.)*7.-3.*min(m*m,1.)-3.5*lilac;
        float y=grid.y<0.?seam*(1.+grid.y):seam+(1000.-seam)*grid.y;
        vec2 uv=vec2(x,y);
        tex=uv*.001;
        vec2 q=uv-vec2(581.,359.);
        float mask=bell(q/vec2(260.,330.));
        float depth=180.*mask+42.*bell((q-vec2(10.,78.))/vec2(34.,54.))
                    +15.*bell((q-vec2(-6.,145.))/vec2(83.,52.));
        vec3 p=vec3(uv,depth);
        float open=motion.x;
        float gap=1.-smoothstep(.18,1.,abs(m));
        float muscle=bell(vec2(m*.67,(y-seam)/65.));
        float lower=grid.z;
        float weight=gap*(1.-smoothstep(0.,50.,y-seam))+
                    .52*bell(vec2(m*.48,(y-578.)/45.))*smoothstep(0.,50.,y-seam);
        vec2 hinge=vec2(423.,-12.);
        vec2 bent=rot(-.113*open)*(p.yz-hinge)+hinge;
        p.yz=mix(p.yz,bent,weight*lower);
        p.y-=3.*open*muscle*gap*(1.-lower);
        p.x+=muscle*m*(motion.y-.35)*11.*open;
        p.z+=muscle*open*(1.-motion.y)*6.;
        p.y-=eyes.w*4.*bell(vec2((abs(m)-.96)*2.6,(y-seam)/19.));
        // Lid geometry follows the inclined eye sockets. The lashes travel
        // with the upper lid, while the pupils move independently.
        vec2 eye=x<600.?vec2(529.,340.):vec2(675.,365.);
        vec2 e=rot(x<600.?-.24:-.11)*(uv-eye);
        float arc=1.-smoothstep(.60,1.,abs(e.x)/41.);
        float close=eyes.x*arc;
        p.y+=close*5.*bell(vec2(0.,(e.y+7.)/16.));
        p.z+=close*2.;
        p.x+=eyes.y*bell(e/vec2(17.,10.));
        lid=vec3(e.y,e.x/36.,close);
        oral=vec3(m,lower,abs(grid.y));
        vec3 pivot=vec3(567.,530.,5.);
        vec3 head=p-pivot;
        head.xz=rot(motion.z)*head.xz;
        head.yz=rot(motion.w)*head.yz;
        head.xy=rot(eyes.z)*head.xy;
        p=mix(p,head+pivot,1.-smoothstep(.66,1.08,length(q/vec2(344.,456.))));
        gl_Position=vec4(p.x*.002-1.,1.-p.y*.002,-p.z/450.,1.);
    }`;
    const fragment = `
    precision highp float;
    varying vec2 tex;
    varying vec3 oral;
    varying vec3 lid;
    uniform sampler2D portrait;
    uniform vec4 motion;
    uniform float inside;
    void main(){
        vec3 c=texture2D(portrait,tex).rgb;
        if(inside>.5){
            float x=oral.x, y=oral.y;
            float rim=1.-smoothstep(.45,1.,abs(x));
            vec3 tongue=vec3(.41,.15,.15)*smoothstep(.55,1.,y);
            vec3 mouth=vec3(.19,.055,.06)+tongue;
            float teeth=(1.-smoothstep(.25,.39,y+x*x*.36))*smoothstep(.22,.65,motion.x);
            vec3 ivory=vec3(.86,.78,.72)*(.73+.22*smoothstep(.0,.22,y));
            c=mix(mouth,ivory,teeth*rim);
        } else if(lid.z>.01){
            float curve=1.-lid.y*lid.y;
            float width=10.+4.*max(curve,0.);
            float mask=1.-smoothstep(width,width+5.,abs(lid.x));
            float line=-7.+6.*curve;
            float d=lid.x-line;
            // Sample above the upper eyelid, never across the iris or lash.
            vec3 skin=texture2D(portrait,tex-vec2(0.,.0195+lid.x*.00082)).rgb;
            skin*=.94-.13*exp(-d*d/25.)+.07*smoothstep(1.,10.,d);
            float lash=(1.-smoothstep(.4,2.5,abs(d)))*smoothstep(-.06,.32,curve);
            c=mix(c,mix(skin,vec3(.18,.105,.09),lash),mask*smoothstep(.02,.49,lid.z));
        }
        gl_FragColor=vec4(c,1.);
    }`;

    function surface(canvas, image, style) {
        const gl=canvas.getContext('webgl',{alpha:false,antialias:true,depth:true});
        if (!gl) throw Error('WebGL unavailable');
        const program=gl.createProgram();
        function attach(type, source) {
            const shader=gl.createShader(type);
            gl.shaderSource(shader,source);
            gl.compileShader(shader);
            if (!gl.getShaderParameter(shader,gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(shader));
            gl.attachShader(program,shader);
            gl.deleteShader(shader);
        }
        attach(gl.VERTEX_SHADER,vertex);
        attach(gl.FRAGMENT_SHADER,fragment);
        gl.linkProgram(program);
        if (!gl.getProgramParameter(program,gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(program));
        gl.useProgram(program);
        const xs=[], ys=[];
        for(let x=0;x<1000;x+=x>=460&&x<730?2:10) xs.push(x);
        xs.push(1000);
        for(let i=-80;i<=80;i++) ys.push(i===0?0:Math.sign(i)*Math.pow(Math.abs(i)/80,1.6));
        ys.splice(81,0,0);
        const positions=[], indices=[], w=xs.length;
        let mouth;
        ys.forEach((y,j)=>{
            xs.forEach((x,i)=>{
                positions.push(x,y,j>80?1:0);
                if(!i||!j)return;
                const a=j*w+i;
                if(j===81&&i===1)mouth=indices.length;
                indices.push(a-w-1,a-w,a,a-w-1,a,a-1);
            });
        });
        const points=gl.createBuffer(), triangles=gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER,points);
        gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(positions),gl.STATIC_DRAW);
        const grid=gl.getAttribLocation(program,'grid');
        gl.enableVertexAttribArray(grid);
        gl.vertexAttribPointer(grid,3,gl.FLOAT,false,0,0);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,triangles);
        gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,new Uint16Array(indices),gl.STATIC_DRAW);
        const texture=gl.createTexture();
        gl.bindTexture(gl.TEXTURE_2D,texture);
        for(const wrap of [gl.TEXTURE_WRAP_S,gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D,wrap,gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);
        gl.texImage2D(gl.TEXTURE_2D,0,gl.RGB,gl.RGB,gl.UNSIGNED_BYTE,image);
        gl.enable(gl.DEPTH_TEST);
        gl.viewport(0,0,canvas.width,canvas.height);
        const loc=k=>gl.getUniformLocation(program,k);
        const motion=loc('motion'), face=loc('eyes'), inside=loc('inside');
        gl.uniform1f(loc('lilac'),style==='lilac'?1:0);
        return {
            paint(a,b,yaw,pitch,blink,gaze,roll,smile) {
                gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
                gl.uniform4f(motion,a,b,yaw,pitch);
                gl.uniform4f(face,blink,gaze,roll,smile);
                const gap=6*(w-1), end=mouth+gap;
                gl.uniform1f(inside,0);
                gl.drawElements(gl.TRIANGLES,mouth,gl.UNSIGNED_SHORT,0);
                gl.drawElements(gl.TRIANGLES,indices.length-end,gl.UNSIGNED_SHORT,end*2);
                gl.uniform1f(inside,1);
                gl.drawElements(gl.TRIANGLES,gap,gl.UNSIGNED_SHORT,mouth*2);
            },
            close(){
                gl.deleteTexture(texture);
                gl.deleteBuffer(points);
                gl.deleteBuffer(triangles);
                gl.deleteProgram(program);
            }
        };
    }


    function mount(canvas,image,digest,read,visible=()=>true) {
        const style=calibrated.get(digest);
        if (!style || !image.naturalWidth || image.naturalWidth!==image.naturalHeight) return null;
        const reduced=matchMedia('(prefers-reduced-motion: reduce)');
        const mesh=surface(canvas,image,style);
        let last=0, handle, done=false, jaw=0, attention=0, thought=0, target=0;
        let blinkAt=performance.now()+2300, lookAt=0, gaze=0;
        const close=()=>{
            if(done) return;
            done=true;
            cancelAnimationFrame(handle);
            canvas.style.visibility='hidden';
            canvas.removeEventListener('webglcontextlost',close);
            mesh.close();
        };
        canvas.addEventListener('webglcontextlost',close);
        function tick(now) {
            if(done)return;
            handle=requestAnimationFrame(tick);
            if(reduced.matches || document.hidden || !visible()){
                canvas.style.visibility='hidden';jaw=0;return;
            }
            const [level,color,phase]=read();
            if(now-last<(phase==='speaking'?31:64) && !(jaw && !level))return;
            last=now;
            const t=now/1000;
            const active=phase==='speaking';
            jaw=active&&level?jaw*.26+level*.74:0;
            attention+=((phase==='listening'?1:0)-attention)*.21;
            thought+=((phase==='thinking'?1:0)-thought)*.18;
            if(now>lookAt){
                target=(Math.random()-.5)*2;
                lookAt=now+1300+Math.random()*2600;
            }
            gaze+=(target-gaze)*.44;
            if(now>blinkAt+220)blinkAt=now+2900+Math.random()*3400;
            const blink=Math.max(0,1-Math.abs(now-blinkAt)/107);
            mesh.paint(.82*jaw,color,.014*Math.sin(.86*t)+.027*thought,
                .008*Math.cos(1.57*t)+attention*.014+.013*jaw,blink,
                gaze+1.9*thought,.009*Math.sin(t*.64)+attention*.014,.52*attention);
            canvas.style.visibility='visible';
        }
        handle=requestAnimationFrame(tick);
        return close;
    }
    globalThis.FairyPortrait=Object.freeze({known:key=>calibrated.has(key),decode,mount,surface});
})();
