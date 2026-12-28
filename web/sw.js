// Service worker: caches the app shell (SPEC §6). API responses are never
// cached here; the app keeps its own copy of the last list for offline use.
//
// Strategy: network first, fall back to the cache. Every successful shell
// fetch refreshes the cache, so a deploy shows up on the next load without
// bumping CACHE_VERSION. Bump it only to drop old files from the cache.

const CACHE_VERSION = "v1";
const CACHE_NAME = `grocery-sync-shell-${CACHE_VERSION}`;
const SHELL = [
  "./",
  "index.html",
  "styles.css",
  "app.js",
  "lib/api.js",
  "lib/displayName.js",
  "lib/format.js",
  "lib/parse.js",
  "lib/group.js",
  "lib/poller.js",
  "lib/store.js",
  "lib/stores.js",
  "manifest.webmanifest",
  "icons/basket-favicon.png",
  "icons/icon-192.png",
  "icons/icon-512.png",
  "icons/icon-maskable-512.png",
];

const scopeUrl = () => new URL(self.registration.scope);

function isApi(url) {
  return url.pathname.startsWith(new URL("api/", scopeUrl()).pathname);
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL.map((p) => new Request(new URL(p, scopeUrl()), { cache: "reload" }))))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(
        keys.filter((k) => k.startsWith("grocery-sync-shell-") && k !== CACHE_NAME).map((k) => caches.delete(k)),
      ))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (isApi(url)) return; // always straight to the network

  event.respondWith(networkFirst(req));
});

async function networkFirst(req) {
  const cache = await caches.open(CACHE_NAME);
  try {
    const res = await fetch(req);
    if (res.ok && res.type === "basic") {
      cache.put(req, res.clone()).catch(() => {});
    }
    return res;
  } catch (err) {
    const hit = await cache.match(req, { ignoreSearch: true });
    if (hit) return hit;
    if (req.mode === "navigate") {
      const shell = (await cache.match(new URL("index.html", scopeUrl()))) ||
        (await cache.match(new URL("./", scopeUrl())));
      if (shell) return shell;
    }
    throw err;
  }
}
