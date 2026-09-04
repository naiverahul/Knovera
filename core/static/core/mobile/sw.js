/* Knovera mobile PWA — cache app shell only. Never cache stock POSTs. */
const CACHE = "knovera-app-v1";
const SHELL = [
  "/app/",
  "/app/manifest.json",
  "/static/core/mobile/app.css",
  "/static/core/mobile/app.js",
  "/static/core/mobile/jsQR.js",
  "/static/core/chart.umd.js",
  "/static/core/icons/icon-192.png",
  "/static/core/icons/knovera.svg",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== "GET") return;
  if (url.pathname.startsWith("/api/")) {
    event.respondWith(
      fetch(req).catch(() => new Response(JSON.stringify({ ok: false, error: "offline" }), {
        status: 503,
        headers: { "Content-Type": "application/json" },
      }))
    );
    return;
  }
  if (url.pathname.startsWith("/app/") || url.pathname.startsWith("/static/core/")) {
    event.respondWith(
      fetch(req).then((res) => {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(req, copy));
        return res;
      }).catch(() => caches.match(req).then((hit) => hit || caches.match("/app/")))
    );
  }
});
