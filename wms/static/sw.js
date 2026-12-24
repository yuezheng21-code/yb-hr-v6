/* Segen WMS service worker: the pages and their scripts open instantly and still open with a weak
   signal; API calls always go to the server (never answered from a cache: stock and orders must be
   live). Bump VERSION when the static files change shape. */
const VERSION = 'wms-shell-v2';
const SHELL = ['/', '/pda', '/console', '/oms', '/static/v2.css', '/static/viz.css', '/static/v2.js', '/static/flow-desk.js', '/static/launch.js', '/static/scan.js', '/static/icons.js',
  '/static/viz.js', '/static/icons/icon-192.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(VERSION).then(c => c.addAll(SHELL)).catch(() => {}).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== VERSION).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/') || url.pathname.startsWith('/sso')) return;
  // network first, so a deploy shows at once; the cached copy only when the network fails
  e.respondWith(fetch(e.request).then(r => {
    if (r.ok && (url.pathname.startsWith('/static/') || SHELL.includes(url.pathname))) {
      const copy = r.clone();
      caches.open(VERSION).then(c => c.put(e.request, copy));
    }
    return r;
  }).catch(() => caches.match(e.request).then(m => m || caches.match(url.pathname))));
});
