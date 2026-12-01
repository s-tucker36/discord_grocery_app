// Runs sw.js in a vm sandbox with fake caches/fetch.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const SRC = readFileSync(new URL("../sw.js", import.meta.url), "utf8");
const ORIGIN = "https://grocery.tailnet.ts.net";

function load({ network = true } = {}) {
  const listeners = {};
  const stores = new Map();
  const fetched = [];
  const key = (r) => (typeof r === "string" ? r : r instanceof URL ? r.href : r.url);
  const makeCache = (name) => {
    if (!stores.has(name)) stores.set(name, new Map());
    const m = stores.get(name);
    return {
      addAll: async (reqs) => { for (const r of reqs) m.set(key(r), new Response(`cached ${key(r)}`)); },
      put: async (r, res) => m.set(key(r), res),
      match: async (r, opts) => {
        let k = key(r);
        if (opts?.ignoreSearch) k = k.split("?")[0];
        return m.get(k);
      },
    };
  };
  const ctx = {
    URL, Request, Response, Promise, console,
    location: new URL(`${ORIGIN}/sw.js`),
    registration: { scope: `${ORIGIN}/` },
    clients: { claim: async () => {} },
    skipWaiting: async () => {},
    caches: {
      open: async (n) => makeCache(n),
      keys: async () => [...stores.keys()],
      delete: async (n) => stores.delete(n),
    },
    fetch: async (req) => {
      fetched.push(key(req));
      if (!network) throw new TypeError("offline");
      return Object.defineProperty(new Response(`net ${key(req)}`), "type", { value: "basic" });
    },
    addEventListener: (t, fn) => (listeners[t] = fn),
  };
  ctx.self = ctx;
  vm.runInNewContext(SRC, ctx);
  async function dispatch(type, extra = {}) {
    let waited, responded;
    const ev = { ...extra, waitUntil: (p) => (waited = p), respondWith: (p) => (responded = p) };
    listeners[type](ev);
    await waited;
    return responded;
  }
  return { ctx, stores, fetched, dispatch, setNetwork: (v) => (network = v) };
}

const req = (path, init = {}) => {
  const r = new Request(`${ORIGIN}${path}`, { method: init.method ?? "GET" });
  if (init.mode) Object.defineProperty(r, "mode", { value: init.mode });
  return r;
};

test("install precaches every shell file, and they all exist on disk", async () => {
  const sw = load();
  await sw.dispatch("install");
  const [name, cache] = [...sw.stores.entries()][0];
  assert.match(name, /^grocery-sync-shell-/);
  const paths = [...cache.keys()].map((u) => new URL(u).pathname.slice(1));
  for (const p of ["", "index.html", "app.js", "styles.css", "manifest.webmanifest", "icons/icon-192.png", "icons/icon-512.png"]) {
    assert.ok(paths.includes(p), `missing ${p}`);
  }
  for (const p of paths.filter(Boolean)) assert.ok(existsSync(ROOT + p), `${p} listed in sw.js but not on disk`);
});

test("every module app.js imports is precached", async () => {
  const sw = load();
  await sw.dispatch("install");
  const cached = new Set([...[...sw.stores.values()][0].keys()].map((u) => new URL(u).pathname.slice(1)));
  const files = ["app.js", ...readdir("lib")];
  for (const f of files) {
    const src = readFileSync(ROOT + f, "utf8");
    for (const [, spec] of src.matchAll(/from\s+["'](\.\.?\/[^"']+)["']/g)) {
      const resolved = new URL(spec, `${ORIGIN}/${f}`).pathname.slice(1);
      assert.ok(cached.has(resolved), `${resolved} (imported by ${f}) is not precached`);
    }
  }
});

function readdir(dir) {
  return readFileSyncList(ROOT + dir).map((f) => `${dir}/${f}`);
}
import { readdirSync } from "node:fs";
function readFileSyncList(d) { return readdirSync(d).filter((f) => f.endsWith(".js")); }

test("activate deletes old shell caches only", async () => {
  const sw = load();
  await sw.ctx.caches.open("grocery-sync-shell-v0");
  await sw.ctx.caches.open("something-else");
  await sw.dispatch("install");
  await sw.dispatch("activate");
  const names = [...sw.stores.keys()];
  assert.ok(!names.includes("grocery-sync-shell-v0"));
  assert.ok(names.includes("something-else"));
  assert.equal(names.filter((n) => n.startsWith("grocery-sync-shell-")).length, 1);
});

test("API requests and non-GETs are not intercepted", async () => {
  const sw = load();
  assert.equal(await sw.dispatch("fetch", { request: req("/api/items") }), undefined);
  assert.equal(await sw.dispatch("fetch", { request: req("/api/me") }), undefined);
  assert.equal(await sw.dispatch("fetch", { request: req("/app.js", { method: "POST" }) }), undefined);
  assert.equal(await sw.dispatch("fetch", { request: new Request("https://cdn.example.com/x.js") }), undefined);
});

test("shell requests go to the network first and refresh the cache", async () => {
  const sw = load();
  await sw.dispatch("install");
  const res = await sw.dispatch("fetch", { request: req("/app.js") });
  assert.equal(await res.text(), `net ${ORIGIN}/app.js`);
  const cache = [...sw.stores.values()][0];
  assert.equal(await cache.get(`${ORIGIN}/app.js`).text(), `net ${ORIGIN}/app.js`);
});

test("offline: shell served from cache, navigations fall back to index.html", async () => {
  const sw = load();
  await sw.dispatch("install");
  sw.setNetwork(false);
  const asset = await sw.dispatch("fetch", { request: req("/styles.css") });
  assert.equal(await asset.text(), `cached ${ORIGIN}/styles.css`);
  const nav = await sw.dispatch("fetch", { request: req("/some/deep/link", { mode: "navigate" }) });
  assert.equal(await nav.text(), `cached ${ORIGIN}/index.html`);
  await assert.rejects(sw.dispatch("fetch", { request: req("/not-cached.png") }));
});
