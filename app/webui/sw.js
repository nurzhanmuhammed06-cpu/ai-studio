// KARA service worker: makes the web app installable as an app (Android, Windows, macOS).
// It caches only the app's own shell (page, styles, script, icon); all data always comes from the server live.
const SHELL = "bruce-shell-v3";
const FILES = ["/", "/static/app.css", "/static/app.js", "/static/icon.svg", "/static/icon-192.png", "/static/manifest.webmanifest"];
self.addEventListener("install", (e) => { e.waitUntil(caches.open(SHELL).then((c) => c.addAll(FILES)).then(() => self.skipWaiting())); });
self.addEventListener("activate", (e) => { e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== SHELL).map((k) => caches.delete(k)))).then(() => self.clients.claim())); });
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/") || url.pathname.startsWith("/desk/")) return;
  // network first (always the newest version), the cached shell only when the server cannot be reached
  e.respondWith(fetch(e.request).then((r) => { if (r.ok && FILES.includes(url.pathname)) { const copy = r.clone(); caches.open(SHELL).then((c) => c.put(e.request, copy)); } return r; })
    .catch(() => caches.match(e.request, { ignoreSearch: true }).then((r) => r || caches.match("/"))));
});
