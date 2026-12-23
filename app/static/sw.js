const CACHE_VERSION = "smartstock-shell-v1";
const APP_SHELL_URLS = [
  "/offline",
  "/static/css/style.css",
  "/static/js/main.js",
  "/static/images/logo.svg",
  "/static/images/icon-192.png",
  "/static/images/icon-512.png"
];

const PRIVATE_PATH_PREFIXES = [
  "/login",
  "/register",
  "/logout",
  "/dashboard",
  "/products",
  "/categories",
  "/inventory",
  "/purchases",
  "/sales",
  "/customers",
  "/invoices",
  "/reports",
  "/settings"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_VERSION).then((cache) => cache.addAll(APP_SHELL_URLS))
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_VERSION).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") {
    return;
  }

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) {
    return;
  }

  // Never cache private/authenticated pages, APIs, invoices, PDFs, or exports
  const isPrivatePath =
    url.pathname === "/" ||
    PRIVATE_PATH_PREFIXES.some((prefix) => url.pathname.startsWith(prefix));

  if (request.mode === "navigate" || isPrivatePath) {
    event.respondWith(
      fetch(request).catch(() => caches.match("/offline"))
    );
    return;
  }

  // Cache-first only for safe public static app-shell assets
  if (url.pathname.startsWith("/static/")) {
    event.respondWith(
      caches.match(request).then((cached) => {
        if (cached) {
          return cached;
        }
        return fetch(request).then((networkResp) => {
          if (networkResp && networkResp.ok) {
            const copy = networkResp.clone();
            caches.open(CACHE_VERSION).then((cache) => cache.put(request, copy));
          }
          return networkResp;
        });
      })
    );
  }
});
