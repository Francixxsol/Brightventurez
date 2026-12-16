{% load static %}/* BrightVenturez service worker. Served from /sw.js so it controls the whole site. */
const VERSION = "bv-v2";
const STATIC_CACHE = VERSION + "-static";
const PAGE_CACHE = VERSION + "-pages";

const PRECACHE = [
  "{% url 'core:pwa_offline' %}",
  "{% static 'css/style.css' %}",
  "{% static 'js/app.js' %}",
  "{% static 'pwa/icon-192.png' %}",
  "{% static 'pwa/icon-512.png' %}"
];

// Never cached: live data, admin, auth-sensitive endpoints, payment callbacks.
const NEVER_CACHE = [/^\/admin\//, /^\/api\//, /^\/voucher-preview\//, /^\/sw\.js$/, /paystack/i, /webhook/i, /callback/i];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(STATIC_CACHE).then((c) => c.addAll(PRECACHE)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => !k.startsWith(VERSION)).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;                       // never touch purchases, logins, forms
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (NEVER_CACHE.some((re) => re.test(url.pathname))) return;

  // Signing out / landing on login: forget cached private pages on this device.
  if (req.mode === "navigate" && (/^\/logout\//.test(url.pathname) || /^\/login\//.test(url.pathname))) {
    event.waitUntil(caches.delete(PAGE_CACHE));
  }

  if (url.pathname.startsWith("/static/")) {
    event.respondWith(cacheFirst(req));
    return;
  }
  if (req.mode === "navigate") {
    event.respondWith(networkFirstPage(req));
  }
});

async function cacheFirst(req) {
  const cached = await caches.match(req);
  if (cached) return cached;
  const res = await fetch(req);
  if (res && res.ok) {
    const copy = res.clone();
    caches.open(STATIC_CACHE).then((c) => c.put(req, copy));
  }
  return res;
}

async function networkFirstPage(req) {
  try {
    const res = await fetch(req);
    // Only cache clean 200 pages (not redirects such as dashboard -> login).
    if (res && res.ok && res.type === "basic" && !res.redirected) {
      const copy = res.clone();
      caches.open(PAGE_CACHE).then((c) => c.put(req, copy));
    }
    return res;
  } catch (err) {
    const cached = await caches.match(req, { ignoreSearch: true });
    if (cached) return cached;
    return caches.match("{% url 'core:pwa_offline' %}");
  }
}
