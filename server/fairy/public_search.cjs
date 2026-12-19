// A fresh browser can reach only the configured loopback search endpoint.
'use strict';
const path = require('node:path');
const { chromium } = require(path.join(process.argv[2], 'node_modules', 'playwright-core'));
async function lookup() {
  const {endpoint, query} = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
  if (!/^http:\/\/127\.0\.0\.1:\d{1,5}\/search$/.test(endpoint) ||
      typeof query !== 'string' || query.length > 200) throw Error();
  const url = new URL(endpoint);
  url.searchParams.set('q', query);
  url.searchParams.set('format', 'json');
  const browser = await chromium.launch({
    executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    headless: true, chromiumSandbox: true, timeout: 7000,
    args: ['--disable-background-networking', '--no-proxy-server', '--mute-audio']
  });
  try {
    const ctx = await browser.newContext({
      serviceWorkers: 'block', javaScriptEnabled: false, acceptDownloads: false, permissions: []
    });
    const page = await ctx.newPage();
    // Playwright route.continue follows redirects. Fetch exactly once, with redirects off.
    await ctx.route('**/*', async route => {
      const req = route.request();
      if (req.method() !== 'GET' || req.url() !== url.href || req.frame() !== page.mainFrame() ||
          !req.isNavigationRequest()) return route.abort();
      const result = await route.fetch({maxRedirects: 0, timeout: 12000});
      if (result.status() !== 200) return route.abort();
      const body = await result.body();
      if (body.length > 2000000) return route.abort();
      await route.fulfill({status: 200, contentType: 'application/json', body});
    });
    const response = await page.goto(url.href, {waitUntil: 'domcontentloaded', timeout: 14000});
    if (response?.ok()) process.stdout.write(JSON.stringify(await response.json()));
  } finally { await browser.close(); }
}
lookup().catch(() => {process.exitCode = 1;});
