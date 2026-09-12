/* Knovera mobile PWA — cache app shell only. Never cache stock POSTs. */
const CACHE = "knovera-app-v12";
const SHELL = [
  "/app/",
  "/app/manifest.json",
  "/app/app.css",
  "/app/app.js",
  "/static/core/mobile/gate_offline.js",
  "/static/core/inr.js",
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
    if (url.pathname.endsWith("sw.js")) {
      event.respondWith(fetch(req, { cache: "no-store" }));
      return;
    }
    const key = new Request(url.origin + url.pathname, { credentials: "same-origin" });
    event.respondWith(
      caches.match(key).then((hit) => {
        const updating = fetch(req).then((res) => {
          if (res && res.ok) {
            const out = new URL(res.url);
            if (out.pathname.startsWith("/app/") || out.pathname.startsWith("/static/core/")) {
              const copy = res.clone();
              caches.open(CACHE).then((c) => c.put(key, copy));
            }
          }
          return res;
        }).catch(() => hit || caches.match("/app/"));
        if (hit) {
          updating.catch(() => {});
          return hit;
        }
        return updating;
      })
    );
  }
});
