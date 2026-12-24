/*
 * KoshAI service worker — deliberately small.
 *
 * What it does:   lets the installed app open while offline (an offline page) and serves
 *                 fingerprinted static assets from cache.
 * What it never does: cache or replay anything under /api/. Financial data is always fetched
 *                 live with the session cookie, and is never written to Cache Storage.
 * Signing out sends `Clear-Site-Data: "cache", "storage"`, which wipes these caches too.
 */
const VERSION = "koshai-v1";
const STATIC = `${VERSION}-static`;
const SHELL = `${VERSION}-shell`;
const OFFLINE_URL = "/offline";

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL)
      .then((cache) => cache.addAll([OFFLINE_URL, "/icon.svg", "/icon-192.png"]))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => !key.startsWith(VERSION)).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) return; // never intercepted, never cached

  // Fingerprinted build assets are immutable: cache-first.
  if (url.pathname.startsWith("/_next/static/")) {
    event.respondWith(
      caches.open(STATIC).then(async (cache) => {
        const hit = await cache.match(request);
        if (hit) return hit;
        const response = await fetch(request);
        if (response.ok) cache.put(request, response.clone());
        return response;
      }),
    );
    return;
  }

  // Page navigations: always the network (pages are per-user and carry a fresh CSP nonce);
  // when there is no network, show the offline page instead of the browser error.
  if (request.mode === "navigate") {
    event.respondWith(fetch(request).catch(() => caches.match(OFFLINE_URL).then((r) => r ?? Response.error())));
  }
});
