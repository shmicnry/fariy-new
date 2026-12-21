const CACHE = 'fairy-shell-v107';
const SHELL = [
  '/',
  '/assets/style.css',
  '/assets/workspace.css',
  '/assets/workspace.js',
  '/assets/display-time.js',
  '/assets/explorers.js',
  '/assets/mind-atlas.js',
  '/assets/mind-awareness.js',
  '/assets/mind-resources.js',
  '/assets/mind-files.js',
  '/assets/mind-language.js',
  '/assets/mind-atlas.css',
  '/assets/cards.js',
  '/assets/dynamic-card.js',
  '/assets/dynamic-card.css',
  '/assets/todo-group.js',
  '/assets/todo-sky.js',
  '/assets/card-art.js',
  '/assets/console.css',
  '/assets/admin-pages.css',
  '/assets/companion-pages.css',
  '/assets/activity-chart.css',
  '/assets/activity-chart.js',
  '/assets/cognition-pages.css',
  '/assets/app.js',
  '/assets/p1.js',
  '/assets/knowledge.js',
  '/assets/web-search.js',
  '/assets/assessments.js',
  '/assets/p3.js',
  '/assets/home.js',
  '/assets/home_desktop.js',
  '/assets/home_requests.js',
  '/assets/home_feed.js',
  '/assets/home_match.js',
  '/assets/home_match.css',
  '/assets/home_media.js',
  '/assets/home_wechat.js',
  '/assets/home_spaces.js',
  '/assets/home_growth.js',
  '/assets/home_study.js',
  '/assets/home_clips.js',
  '/assets/home_gaps.js',
  '/assets/home_compare.js',
  '/assets/home_life.js',
  '/assets/home_continuity.js',
  '/assets/home_wiki.js',
  '/assets/home_task_ui.js',
  '/assets/p5.js',
  '/assets/portrait.js',
  '/assets/duplex.js',
  '/assets/manifest.webmanifest',
  '/assets/fairy-icon.svg',
  '/assets/fairy-icon-192.png',
  '/assets/fairy-icon-512.png',
  '/assets/apple-touch-icon.png',
];

self.addEventListener('install', event => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await cache.addAll(SHELL);
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.filter(key => key.startsWith('fairy-shell-v') && key !== CACHE).map(key => caches.delete(key)));
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin || url.search || !SHELL.includes(url.pathname)) return;
  event.respondWith((async () => {
    let response;
    try {
      response = await fetch(event.request);
    } catch {
      const cache = await caches.open(CACHE);
      return await cache.match(event.request) || Response.error();
    }
    if (response.ok && !response.redirected) {
      try {
        const cache = await caches.open(CACHE);
        await cache.put(event.request, response.clone());
      } catch {
        // Storage may be full. The network response is still usable.
      }
    }
    return response;
  })());
});
