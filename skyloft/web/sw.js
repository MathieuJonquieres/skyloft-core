// Skyloft service worker: caches the shell only (index + hashed assets), never /api.
// Offline, a navigation gets the cached shell, which shows the offline banner; no data
// is ever served stale. A new build is a new worker that waits: the shell offers a
// reload and only then is it activated (never swapped silently).
const BUILD = '__BUILD__';
const SHELL = __PRECACHE__;
const CACHE = `skyloft-shell-${BUILD}`;

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((names) =>
      Promise.all(
        names.filter((n) => n.startsWith('skyloft-shell-') && n !== CACHE).map((n) => caches.delete(n)),
      ),
    ),
  );
  self.clients.claim();
});

self.addEventListener('message', (event) => {
  if (event.data === 'activate') self.skipWaiting();
});

self.addEventListener('fetch', (event) => {
  const { request } = event;
  const url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== location.origin) return;
  if (url.pathname.startsWith('/api/')) return; // live data only
  if (request.mode === 'navigate') {
    // Network first: online, the page is always current; offline, the cached shell.
    event.respondWith(fetch(request).catch(() => caches.match('/', { cacheName: CACHE })));
    return;
  }
  if (url.pathname.startsWith('/assets/')) {
    event.respondWith(caches.match(request, { cacheName: CACHE }).then((hit) => hit ?? fetch(request)));
  }
});
