"use strict";
const version = "mixport-static-v1";
const assets = ["/offline.html", "/app.css", "/app.js", "/icon-192.png",
  "/icon-512.png", "/maskable.png", "/apple.png", "/manifest.webmanifest"];
self.addEventListener("install", event => {
  event.waitUntil(caches.open(version).then(cache => cache.addAll(assets)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", event => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key.startsWith("mixport-static-") && key !== version) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});
self.addEventListener("fetch", event => {
  const r = event.request, u = new URL(r.url);
  if (r.method !== "GET" || u.origin !== self.location.origin || u.search) return;
  if (assets.includes(u.pathname)) {
    event.respondWith(fetch(r).catch(() => caches.match(r)));
  } else if (r.mode === "navigate" && u.pathname === "/") {
    event.respondWith(fetch(r).catch(() => caches.match("/offline.html")));
  }
});
