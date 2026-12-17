const {test} = require('node:test');
const assert = require('node:assert/strict');
const settle = () => new Promise(resolve => setImmediate(resolve));

const Element = require('./support/web-element.cjs');

const candidate = {url:'https://example.org/ffmpeg', sha256:'b'.repeat(64)};
const id = '5c46a008-d191-4550-9860-688c79b42314';
const invite = {catalog:'b'.repeat(32), token_hash:'c'.repeat(64)};
const sample = {devices:[], installations:[], tools:['可查询公开资料'], skills:[], summary:'已配对 0 台'};
const desktop = {revision:4, paused:false, summary:'正在核对', attention:{
    source:'mac_window', completed:1, remaining:2, uncertain:1, summary:'已核对 1 步，1 步待核实，2 步尚未执行。',
    observed_at:'2026-12-16T00:00:00Z'}};

async function fixture(t, data, reply, files = false, apiResponse) {
    const {renderResources, renderFileOrganization} = await import('../apps/web/mind-resources.js');
    const life = new AbortController(), calls = [], doc = new EventTarget(), fields = {};
    const el = (tag, text) => new Element(tag, text, doc);
    const root = el('section');
    doc.defaultView = {setTimeout(){}, clearTimeout(){}, MutationObserver: class { observe(){} disconnect(){} }};
    const ui = {
        el, apiResponse, viewSignal:life.signal, closeDialog(){},
        button:(label, click) => Object.assign(el('button', label), {click}),
        confirmButton:(label, title, message, click) => Object.assign(el('button', label), {click, message}),
        controlLabel(label, node, parent) { fields[label] = node; parent.append(node); },
        async api(path, method='GET', body) {
            calls.push([path, method, body]);
            if (path === 'home/desktop') return desktop;
            if (path === 'resources') return data;
            return reply?.(path, body);
        }
    };
    (files ? renderFileOrganization : renderResources)(ui, root);
    const panel = root.children[0];
    t.after(() => life.abort());
    assert.equal(calls.length, 0);
    const toggle = async value => {
        panel.open = value;
        await panel.ontoggle();
        await settle();
    };
    await toggle(true);
    return {calls, panel, fields, toggle};
}

const filesPage = {
    zones:[{key:'work', title:'工作空间', count:21}], total:21, pending:1, partial:true,
    items:[{id:'receipt', zone:'work', area:'workspace', name:'调研.pdf', path:'results/调研.pdf',
        size:5023, source:'桌面任务', purpose:'任务成果', stage:'已完成', reason:'关联任务仍可追溯',
        references:1, updated_at:'2026-12-17T00:00:00+00:00', privateText:'不要展示原文'}]
};

test('only a server advertising planned file types can choose a destination', async () => {
    const {fileTarget} = await import('../apps/web/p3.js');
    const formats = ['.txt', '.csv'];
    assert.deepEqual(fileTarget(' 报告.txt ', formats), {query:'报告.txt', path:null});
    for (const types of [undefined, [], formats]) {
        assert.deepEqual(fileTarget('/资料/明细.json', types), {query:'', path:'/资料/明细.json'});
        for (const invalid of ['../越界.txt', '归档/明细.csv', '报告.json', '隐藏\\文件.txt', '.记录.txt', '']) {
            assert.equal(fileTarget(invalid, types), undefined);
        }
    }
    assert.equal(fileTarget('报告.txt'), undefined);
});

test('file index is lazy and pages server-side by zone without storing or exposing raw data', async t => {
    const page = await fixture(t, null, () => filesPage, true);
    assert.deepEqual(page.calls, [['files/organization?offset=0&limit=20&view=recent', 'GET', undefined]]);
    assert.match(page.panel.text, /工作空间/);
    assert.match(page.panel.text, /桌面任务/);
    assert.match(page.panel.text, /任务成果/);
    assert.match(page.panel.text, /关联任务仍可追溯/);
    assert.match(page.panel.text, /部分目录/);
    assert.match(page.panel.text, /results\/调研.pdf/);
    assert.doesNotMatch(page.panel.text, /不要展示原文/);
    const zones = page.panel.querySelector('select');
    zones.value = 'work';
    await zones.onchange();
    assert.equal(page.calls.at(-1)[0], 'files/organization?offset=0&limit=20&zone=work');
    await page.panel.button('下一页').click();
    assert.equal(page.calls.at(-1)[0], 'files/organization?offset=20&limit=20&zone=work');
    await page.panel.button('上一页').click();
    assert.ok(page.calls.every(([,method]) => method === 'GET'));
    await page.toggle(false);
    assert.doesNotMatch(page.panel.text, /调研/);
});

test('legacy and unauthorized servers show no file data, including late responses', async t => {
    for (const status of [404,403]) {
        let fail = false;
        const page = await fixture(t, null, () => {
            if (fail) throw Error(status + ' secret');
            return filesPage;
        }, true);
        fail = true;
        await page.panel.button('刷新').click();
        assert.match(page.panel.text, status === 404 ? /版本/ : /主人/);
        assert.doesNotMatch(page.panel.text, /调研|secret/);
    }
    let resolve;
    const page = await fixture(t, null, () => new Promise(done => { resolve = done; }), true);
    await page.toggle(false);
    resolve(filesPage);
    await settle();
    assert.doesNotMatch(page.panel.text, /调研/);
});

test('invalid file paths or reference counts do not surface in the file index', async t => {
    for (const bad of [{path:'../secret'}, {path:'/private/secret'}, {references:-1}]) {
        const page = await fixture(t, null, () => ({...filesPage, items:[{...filesPage.items[0],...bad}]}), true);
        assert.doesNotMatch(page.panel.text, /secret|调研/);
        assert.ok(page.panel.button('重新读取'));
    }
});

test('desktop takeover uses the displayed revision without blocking behind tool status', async t => {
    let release;
    const page = await fixture(t, new Promise(resolve => { release = resolve; }), () => ({...desktop, paused:true, revision:5}));
    assert.match(page.panel.text, /1 步待核实/);
    await page.panel.button('我来接管').click();
    assert.deepEqual(page.calls.at(-1), ['home/desktop/pause', 'POST', {revision:4}]);
    assert.ok(page.panel.button('解除接管'));
    await page.toggle(false);
    release({...sample, summary:'过期的设备详情'});
    await settle();
    assert.doesNotMatch(page.panel.text, /过期/);
});

test('only the two public pairing fields are accepted and no secret is re-sent or retained', async t => {
    const data = {...sample};
    const page = await fixture(t, data, (path, body) => {
        data.devices = body ? [{id, name:body.name}] : [];
    });
    page.fields['设备名称'].value = '书房 Mac';
    const field = page.fields['配对邀请'];
    field.value = JSON.stringify({...invite, token:'fp_private'});
    await page.panel.button('配对书目').click();
    assert.equal(page.calls.length, 2);
    assert.doesNotMatch(page.panel.text, /private/);
    field.value = JSON.stringify(invite);
    await page.panel.button('配对书目').click();
    assert.ok(page.panel.button('撤销配对'));
    assert.deepEqual(page.calls[2], ['resources/peers', 'POST', {name:'书房 Mac', ...invite}]);
    await page.panel.button('撤销配对').click();
    assert.deepEqual(page.calls[4].slice(0,2), ['resources/peers/'+id, 'DELETE']);
    assert.doesNotMatch(page.panel.text, /书房 Mac/);
});

test('download, install and synthetic trial require separate confirmations with the current revision', async t => {
    const item = {id, candidate, scope:'仅本机独立副本', status:'pending', revision:1,
        expires:'2099-01-01T11:12:30Z'};
    const actions = {download:'downloaded', install:'installed', trial:'verified', uninstall:'uninstalled'};
    const page = await fixture(t, {...sample, installations:[item]}, (_, body) => {
        item.status = actions[body.action]; item.revision++; return item;
    });
    for (const [index, label] of ['允许下载','允许安装','试运行两个样例','卸载副本'].entries()) {
        const button = page.panel.button(label);
        assert.ok(button?.message);
        assert.match(page.panel.text, /仅本机独立副本/);
        await button.click();
        assert.deepEqual(page.calls[2 + index * 2], ['resources/installation/'+id, 'POST',
            {revision:index+1, action:Object.keys(actions)[index]}]);
    }
    assert.equal(page.calls.filter(([,m]) => m === 'POST').length, 4);
});

test('research is deliberate and never an installation source', async t => {
    const page = await fixture(t, sample, () => ({results:[
        {title:'未知网址', url:'javascript:alert(1)'},
        {title:'<img onerror=bad>', url:'https://example.org/'}
    ]}));
    assert.equal(page.calls.length, 2);
    await page.panel.button('查询公开资料').click();
    assert.equal(page.calls.length, 3);
    assert.equal(page.calls.at(-1)[0], 'resources/research');
    assert.equal(page.panel.all.filter(n => n.tag === 'a').length, 1);
    assert.ok(page.panel.all.find(n => n.tag === 'a').rel.includes('noreferrer'));
    assert.ok(!page.panel.button('允许下载'));
});
const media = {...filesPage.items[0], id:'a'.repeat(64),version:'b'.repeat(64), preview:'audio',
    name:'合成语音.wav', path:'合成语音.wav', source:'语音回复'};
const recent = {...filesPage, view:'recent', items:[media], partial:false};
const endpoint = 'files/organization/' + media.id;
const clip = {item:media, mime_type:'audio/wav', reason:'可播放', links:[
    {kind:'chat', id:'chat', title:'来自对话', turn_id:'source-turn', text:'转写内容'},
    {kind:'memory', id:'m', title:'整理笔记'}, {kind:'extra', id:'e',title:'secret'}
]};

test('managed audio uses an authenticated versioned media path and follows only verified references', async t => {
    const page = await fixture(t, null, path => path.startsWith(endpoint) ? clip : recent, true);
    assert.equal(page.calls[0][0], 'files/organization?offset=0&limit=20&view=recent');
    assert.equal(page.panel.querySelector('audio'), undefined);
    const row = page.panel.querySelector('div').querySelector('details');
    row.open = true;
    await row.ontoggle();
    const player = page.panel.querySelector('audio');
    assert.equal(page.calls[1][0], endpoint + '?version=' + media.version);
    assert.equal(player.src, '/v2/' + endpoint + '/content?version=' + media.version);
    assert.equal(player.controls, true);
    assert.match(page.panel.text, /转写内容.*整理笔记/);
    assert.doesNotMatch(page.panel.text,/secret/);
    const anchor = page.panel.all.find(n => n.href === '#chat');
    anchor.dispatchEvent(new Event('click'));
    assert.equal((await import('../apps/web/workspace.js')).takeMindDestination('chat'), 'source-turn');
    assert.ok(page.panel.all.some(a => a.href === player.src + '&download=true'));
    let paused = false;
    player.pause = () => { paused = true; };
    row.open = false;
    await row.ontoggle();
    assert.equal(paused, true);
    assert.equal(page.panel.querySelector('audio'),undefined);
    assert.doesNotMatch(page.panel.text, /转写内容/);
});

test('recent, pending, full inventory and explicit zone are independent server filters', async t => {
    const page = await fixture(t, null, () => recent, true);
    const select = async key => {
        const zones = page.panel.querySelector('select');
        zones.value = key;
        await zones.onchange();
        return page.calls.at(-1)[0];
    };
    assert.match(await select('@pending'), /&view=pending$/);
    assert.match(await select(''), /&view=all$/);
    assert.match(await select('work'), /&view=all&zone=work$/);
});

test('changed files, missing permissions and malformed versions do not expose content or links', async t => {
    for (const response of [{...clip, item:{...media, version:'c'.repeat(64)}},
        {...clip, item:{...media, id:'../bad'}}, Error('403 secret'), Error('409 secret')]) {
        const page = await fixture(t, null, path => {
            if (!path.startsWith(endpoint)) return recent;
            if (response instanceof Error) throw response;
            return response;
        }, true);
        const row = page.panel.querySelector('div').querySelector('details');
        row.open = true;
        await row.ontoggle();
        assert.doesNotMatch(page.panel.text, /secret|转写内容/);
        assert.equal(page.panel.querySelector('audio'),undefined);
        assert.equal(page.panel.querySelector('a'),undefined);
        assert.match(page.panel.text,/重新|刷新/);
    }
});

test('leaving the page discards a delayed media response', async t => {
    let finish;
    const page = await fixture(t, null, path => path.startsWith(endpoint) ? new Promise(resolve=>{finish=resolve;}) : recent, true);
    const row = page.panel.querySelector('div').querySelector('details');
    row.open = true;
    const pending = row.ontoggle();
    await page.toggle(false);
    finish(clip);
    await pending;
    assert.equal(row.querySelector('audio'),undefined);
    assert.doesNotMatch(row.text,/转写内容/);
});

test('system records stay descriptive and text previews accept only inert plain text', async t => {
    for (const [preview, mime] of [['none','text/plain'], ['text','text/html'], ['text','text/plain']]) {
        const item = {...media, preview};
        let reads = 0;
        const page = await fixture(t, null, path => path.startsWith(endpoint)
            ? {...clip, item, reason:'文件说明', links:[]} : {...recent,items:[item]}, true, async path => {
                assert.equal(path,endpoint + '/content?version=' + media.version);
                reads++;
                return new Response('<b>原文</b>',{headers:{'Content-Type':mime}});
            });
        const row = page.panel.querySelector('div').querySelector('details');
        row.open = true;
        await row.ontoggle();
        assert.equal(reads, Number(preview === 'text'));
        assert.equal(Boolean(row.querySelector('a')), preview !== 'none');
        assert.equal(Boolean(row.querySelector('pre')), preview === 'text' && mime === 'text/plain');
        assert.equal(row.querySelector('b'),undefined);
    }
});
