const CACHE_NAME = "msv-workspace-shell-v1";
const OFFLINE_URL = "/offline/";

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.add(OFFLINE_URL)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(
      keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)),
    )),
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET" || new URL(request.url).origin !== self.location.origin) return;

  if (request.mode === "navigate") {
    event.respondWith(fetch(request).catch(() => caches.match(OFFLINE_URL)));
    return;
  }

  const url = new URL(request.url);
  if (url.pathname.startsWith("/static/") && (request.destination === "style" || request.destination === "script" || request.destination === "image" || request.destination === "font")) {
    event.respondWith(
      fetch(request).then((response) => {
        if (response.ok) return caches.open(CACHE_NAME).then((cache) => cache.put(request, response.clone()).then(() => response));
        return response;
      }).catch(() => caches.match(request)),
    );
  }
});
