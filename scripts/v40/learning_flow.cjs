// Local-only transport for the owner API test. No credentials or real site requests.
'use strict';
const assert = require('node:assert/strict');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const {explore} = require('../../server/fairy/page_observer.cjs');

(async()=>{
  const {request,markup}=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
  assert(/^https:\/\/[a-z0-9]+\.example\/public$/.test(request.url));
  const browser=await chromium.launch({executablePath:process.env.CHROME_EXECUTABLE,chromiumSandbox:true});
  try {
    const ctx=await browser.newContext({serviceWorkers:'block',permissions:[],acceptDownloads:false});
    await ctx.route('**/*',r=>r.request().url()===request.url ?
      r.fulfill({contentType:'text/html; charset=utf-8',body:markup}):r.abort());
    const page=await ctx.newPage();
    const result=await explore(page,{...request,documents:new Set([request.url])});
    console.log(JSON.stringify({result,moves:await page.evaluate(()=>window.moves)}));
  }finally{await browser.close()}
})().catch(error=>{console.error(error);process.exitCode=1});
