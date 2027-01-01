// Offline shell. Everything tries the network first (so updates show up immediately); the cache answers when the
// network is down or slower than 0.6 s (the late answer is still kept for next time). The API is never cached.
const C = 'fuel-v5';
const ASSETS = ['/style.css', '/app.js', '/icon.svg', '/manifest.json'];
self.addEventListener('install', e => e.waitUntil(caches.open(C).then(c => c.addAll(ASSETS)).catch(() => {}).then(() => self.skipWaiting())));
self.addEventListener('activate', e => e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== C).map(k => caches.delete(k)))).then(() => self.clients.claim())));
const keep = (req, r) => { if (r.ok && !r.redirected) { const cp = r.clone(); caches.open(C).then(c => c.put(req, cp)); } return r; };
self.addEventListener('fetch', e => {
  const q = e.request, u = new URL(q.url);
  if (q.method !== 'GET' || u.origin !== location.origin || u.pathname.startsWith('/api/') || u.pathname === '/login') return;
  e.respondWith(new Promise(res => {
    const t = setTimeout(() => caches.match(q).then(h => h && res(h)), 600);
    fetch(q).then(r => { clearTimeout(t); res(keep(q, r)); }).catch(() => { clearTimeout(t); caches.match(q).then(h => res(h || Response.error())); });
  }));
});
