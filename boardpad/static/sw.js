/* boardpad service worker. Browsers only run it on secure pages (HTTPS mode, or localhost).
 * It keeps a copy of the app so the reconnect screen still opens when the computer is
 * off or unreachable. Network first (always fresh when online), cache as fallback. */
'use strict';
const CACHE = 'boardpad-__VERSION__';
const ASSETS = ['/', '/app.js', '/app.css', '/proto.js', '/nacl-fast.min.js', '/jsQR.js',
  '/manifest.webmanifest', '/icon-180.png', '/icon-512.png'];
const NETWORK_TIMEOUT_MS = 3500;

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

function withTimeout(promise, ms) {
  return new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(new Error('timeout')), ms);
    promise.then((v) => { clearTimeout(t); resolve(v); }, (err) => { clearTimeout(t); reject(err); });
  });
}

self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== self.location.origin) return;
  if (url.pathname === '/info' || url.pathname === '/ws' || url.pathname.endsWith('.crt')) return;
  const key = req.mode === 'navigate' ? '/' : url.pathname;
  if (!ASSETS.includes(key)) return;
  e.respondWith(
    withTimeout(fetch(req), NETWORK_TIMEOUT_MS)
      .then((res) => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(key, copy));
        }
        return res;
      })
      .catch(() => caches.match(key).then((hit) => hit || Response.error()))
  );
});
