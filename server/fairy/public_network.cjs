// Chrome owns TLS. The loopback proxy connects only to public IPv4 addresses pinned per run.
'use strict';
const dns = require('node:dns/promises');
const http = require('node:http');
const {BlockList} = require('node:net');

const denied = new BlockList();
for (const cidr of ['0.0.0.0/8','10.0.0.0/8','100.64.0.0/10','127.0.0.0/8','169.254.0.0/16',
  '172.16.0.0/12','192.0.0.0/24','192.0.2.0/24','192.88.99.0/24','192.168.0.0/16',
  '198.18.0.0/15','198.51.100.0/24','203.0.113.0/24','224.0.0.0/3']) {
  const [ip, bits] = cidr.split('/');
  denied.addSubnet(ip, Number(bits));
}
const mutation = /logout|signout|checkout|payment|purchase|delete|register|subscribe|createorder|submitorder|addtocart|mutation|password|credential|authorization|access_token/i;
function permitted(url, home, type, method) {
  if (url.protocol !== 'https:' || url.port || url.username || url.password ||
      !/^[a-z0-9.-]+\.[a-z]{2,}$/i.test(url.hostname) || url.href.length > 4096 ||
      mutation.test(decodeURIComponent(url.href))) return false;
  if (['script','stylesheet','font'].includes(type)) return method === 'GET';
  if (url.origin !== home.origin || !['document','xhr','fetch'].includes(type)) return false;
  // A name such as "query" is not proof that a POST has no side effects.
  return method === 'GET';
}

// Visible, anonymous document load only. Never synthesize a request or submit a form.
function publicRead(url, home, type, method, mime, body) {
  if (!['xhr','fetch'].includes(type) || method!=='POST' || url.origin!==home.origin ||
      !permitted(url,home,type,'GET') || !/^application\/json\b/i.test(mime) ||
      !body || body.length>32768 || !/(?:search|query|availability|list|calendar|price)/i.test(url.pathname)) return false;
  try {
    const payload = JSON.parse(body);
    return !!payload && typeof payload==='object' && !Array.isArray(payload) &&
      !mutation.test(JSON.stringify(payload)) &&
      !/action|operation|mutation|command|order|checkout|update|delete|insert|submit|save|upload|modify|send|login|token|payment|credential|passw|auth|purchase|subscribe/i
        .test(url.href+JSON.stringify(payload));
  } catch { return false; }
}

async function proxy() {
  const hosts = new Map(), sockets = new Set();
  let bytes = 0;
  const server = http.createServer((_,res)=>{res.writeHead(403); res.end();});
  server.on('connect', async (req, client, head) => {
    const name = req.url.split(':')[0];
    client.on('error',()=>client.destroy());
    try {
      if (req.url !== name+':443' || !hosts.has(name) || sockets.size >= 60 || bytes>32e6) throw Error();
      const ips = await hosts.get(name);
      if (!ips.length || ips.some(ip=>denied.check(ip))) throw Error();
      const peer = require('node:net').connect(443,ips[0]);
      sockets.add(peer);
      peer.on('error',()=>peer.destroy());
      peer.on('close',()=>{sockets.delete(peer); client.destroy();});
      client.on('close',()=>peer.destroy());
      peer.setTimeout(10000,()=>peer.destroy());
      peer.on('data',buf=>{bytes+=buf.length; if (bytes>32e6) peer.destroy();});
      peer.on('connect',()=>{
        client.write('HTTP/1.1 200 Connection Established\r\n\r\n');
        if (head.length) peer.write(head);
        client.pipe(peer).pipe(client);
      });
    } catch { client.destroy(); }
  });
  await new Promise((resolve,reject)=>server.once('error',reject).listen(0,'127.0.0.1',resolve));
  return {address:'http://127.0.0.1:'+server.address().port,
    allow(host) {
      if (!hosts.has(host) && hosts.size<20) hosts.set(host,dns.resolve4(host).catch(()=>[]));
    },
    close(){server.close(); for (const socket of sockets) socket.destroy();}};
}

async function install(ctx, page, home, documents, network, visible=false) {
  let count = 0;
  await ctx.routeWebSocket('**/*', ws=>ws.close());
  await ctx.route('**/*', async route => {
    try {
      const req = route.request(), url = new URL(req.url()), type = req.resourceType();
      // During a handoff only the human controls this tab. Do not inspect form
      // values, credentials, or headers. Other origins and frames stay isolated.
      if (network.manual && url.origin===home.origin) {
        const identity = /login|signin|verify|captcha|challenge|oauth|authorize|authentication/i.test(url.pathname);
        if (req.frame()!==page.mainFrame() || url.username || url.password || ++count>300 ||
            /checkout|payment|purchase|delete|submitorder|addtocart/i.test(decodeURIComponent(url.href)) ||
            !(req.method()==='GET' || (identity && req.method()==='POST'))) throw Error();
        await route.continue();
        return;
      }
      if (req.frame() !== page.mainFrame() || (type==='document' && !documents.has(url.href)) ||
          ++count>200) throw Error();
      if (!permitted(url,home,type,req.method())) {
        if (!visible || !publicRead(url,home,type,req.method(),req.headers()['content-type'],req.postData())) throw Error();
      }
      network.allow(url.hostname);
      await route.continue();
    } catch { await route.abort().catch(()=>{}); }
  });
  // Playwright routing alone follows redirects. Block them at the response stage.
  const session = await ctx.newCDPSession(page);
  session.on('Fetch.requestPaused', async event=>{
    const {requestId,responseStatusCode:status,resourceType} = event;
    const block = status>=300 && status<400;
    if (block && resourceType==='Document') network.redirected = true;
    await session.send(block?'Fetch.failRequest':'Fetch.continueResponse',
      block?{requestId,errorReason:'BlockedByClient'}:{requestId}).catch(()=>{});
  });
  await session.send('Fetch.enable',{patterns:[{urlPattern:'*',requestStage:'Response'}]});
}
module.exports = {proxy,install,permitted,denied,publicRead};
