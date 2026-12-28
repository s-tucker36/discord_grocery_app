import { test } from "node:test";
import assert from "node:assert/strict";
import { createApi, ApiError, NetworkError } from "../lib/api.js";

// Fake fetch that records calls and replies from a queue.
function fakeFetch(...replies) {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, ...init });
    const r = replies.shift();
    if (r instanceof Error) throw r;
    const { status = 200, body, headers = {} } = r ?? {};
    return new Response(body === undefined ? null : JSON.stringify(body), { status, headers });
  };
  fn.calls = calls;
  return fn;
}

const ITEM = { id: 42, name: "2% milk", quantity: 2, size: "1 gal", category: "Dairy", discord_message_id: "1312345678901234567", added_by: "Sam", created_at: "2026-11-30T17:05:12.345Z" };

// Only the endpoints in SPEC §5.2/§5.3 and §11.5.
const ALLOWED = [
  ["GET", /^\/api\/me$/], ["GET", /^\/api\/health$/], ["GET", /^\/api\/categories$/],
  ["GET", /^\/api\/home-hub$/],
  ["GET", /^\/api\/items$/], ["GET", /^\/api\/items\/\d+$/], ["POST", /^\/api\/items$/],
  ["PATCH", /^\/api\/items\/\d+$/], ["DELETE", /^\/api\/items\/\d+$/],
  // SPEC §11.5
  ["GET", /^\/api\/stores$/], ["POST", /^\/api\/stores$/],
  ["PATCH", /^\/api\/stores\/\d+$/], ["DELETE", /^\/api\/stores\/\d+$/],
];
const allowed = (c) => ALLOWED.some(([m, re]) => m === c.method && re.test(c.url));

test("me() and categories()", async () => {
  const f = fakeFetch({ body: { name: "Sam", source: "tailscale" } }, { body: { categories: ["Produce", "Other"] } });
  const api = createApi({ fetch: f });
  assert.deepEqual(await api.me(), { name: "Sam", source: "tailscale" });
  assert.deepEqual(await api.categories(), ["Produce", "Other"]);
  assert.deepEqual(f.calls.map((c) => [c.method, c.url]), [["GET", "/api/me"], ["GET", "/api/categories"]]);
});

test("homeHubUrl reads the optional Home-Hub link", async () => {
  const url = "https://home.example.ts.net/";
  const f = fakeFetch({ body: { url } }, { body: { url: null } });
  const api = createApi({ fetch: f });
  assert.equal(await api.homeHubUrl(), url);
  assert.equal(await api.homeHubUrl(), null);
  assert.ok(f.calls.every((call) => call.method === "GET" && call.url === "/api/home-hub"));
});

test("listItems sends If-None-Match after the first load and handles 304", async () => {
  const f = fakeFetch(
    { body: { items: [ITEM] }, headers: { ETag: '"abc"' } },
    { status: 304 },
    { body: { items: [] }, headers: { ETag: '"def"' } },
    { body: { items: [] }, headers: { ETag: '"def"' } },
  );
  const api = createApi({ fetch: f });
  assert.deepEqual(await api.listItems(), { changed: true, items: [ITEM] });
  assert.equal(f.calls[0].headers["If-None-Match"], undefined);
  assert.deepEqual(await api.listItems(), { changed: false });
  assert.equal(f.calls[1].headers["If-None-Match"], '"abc"');
  assert.deepEqual(await api.listItems(), { changed: true, items: [] });
  api.resetEtag();
  await api.listItems();
  assert.equal(f.calls[3].headers["If-None-Match"], undefined);
});

test("snowflake ids stay strings", async () => {
  const f = fakeFetch({ body: { items: [ITEM] }, headers: { ETag: "x" } });
  const { items } = await createApi({ fetch: f }).listItems();
  assert.equal(items[0].discord_message_id, "1312345678901234567");
});

test("POST and PATCH send JSON with Content-Type: application/json", async () => {
  const f = fakeFetch({ status: 201, body: { items: [ITEM], skipped: ["??"] } }, { body: { ...ITEM, category: "Other" } });
  const api = createApi({ fetch: f });
  assert.deepEqual(await api.addItems("2 milk 1 gal\n??"), { items: [ITEM], skipped: ["??"] });
  assert.equal(f.calls[0].method, "POST");
  assert.equal(f.calls[0].headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(f.calls[0].body), { text: "2 milk 1 gal\n??" });

  const patched = await api.setCategory(42, "Other");
  assert.equal(patched.category, "Other");
  assert.equal(f.calls[1].method, "PATCH");
  assert.equal(f.calls[1].url, "/api/items/42");
  assert.equal(f.calls[1].headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(f.calls[1].body), { category: "Other" });
});

test("PATCH only ever sends category", async () => {
  const f = fakeFetch({ body: ITEM });
  await createApi({ fetch: f }).setCategory(42, "Dairy");
  assert.deepEqual(Object.keys(JSON.parse(f.calls[0].body)), ["category"]);
});

test("DELETE resolves on 204 and has no body or Content-Type", async () => {
  const f = fakeFetch({ status: 204 });
  await createApi({ fetch: f }).deleteItem(42);
  assert.equal(f.calls[0].method, "DELETE");
  assert.equal(f.calls[0].url, "/api/items/42");
  assert.equal(f.calls[0].body, undefined);
  assert.equal(f.calls[0].headers["Content-Type"], undefined);
});

test("X-Display-Name is sent on every request when a name is stored", async () => {
  let name = null;
  const f = fakeFetch({ body: { name: "app", source: "default" } }, { body: { name: "Kitchen", source: "header" } }, { status: 204 });
  const api = createApi({ fetch: f, getDisplayName: () => name });
  await api.me();
  assert.equal(f.calls[0].headers["X-Display-Name"], undefined);
  name = "Kitchen";
  await api.me();
  await api.deleteItem(1);
  assert.equal(f.calls[1].headers["X-Display-Name"], "Kitchen");
  assert.equal(f.calls[2].headers["X-Display-Name"], "Kitchen");
});

test("error envelope becomes ApiError with code and message", async () => {
  const f = fakeFetch({ status: 404, body: { error: { code: "not_found", message: "Item 42 does not exist." } } });
  await assert.rejects(createApi({ fetch: f }).deleteItem(42), (e) =>
    e instanceof ApiError && e.status === 404 && e.code === "not_found" && e.message === "Item 42 does not exist.");
});

test("422 nothing_parsed", async () => {
  const f = fakeFetch({ status: 422, body: { error: { code: "nothing_parsed", message: "No items." } } });
  await assert.rejects(createApi({ fetch: f }).addItems("2"), (e) => e.code === "nothing_parsed");
});

test("502 on POST exposes the items already created", async () => {
  const f = fakeFetch({ status: 502, body: { error: { code: "discord_unavailable", message: "Discord down" }, items: [ITEM] } });
  await assert.rejects(createApi({ fetch: f }).addItems("a\nb"), (e) =>
    e.code === "discord_unavailable" && e.status === 502 && e.body.items.length === 1);
});

test("non-JSON error bodies still produce an ApiError", async () => {
  const f = async () => new Response("<html>Bad gateway</html>", { status: 502 });
  await assert.rejects(createApi({ fetch: f }).me(), (e) => e instanceof ApiError && e.code === "internal" && e.status === 502);
});

test("fetch failure becomes NetworkError", async () => {
  const f = fakeFetch(new TypeError("Failed to fetch"));
  await assert.rejects(createApi({ fetch: f }).listItems(), NetworkError);
});

test("every request targets an endpoint from SPEC §5", async () => {
  const f = fakeFetch(
    { body: { name: "a", source: "default" } }, { body: { url: null } }, { body: { categories: [] } },
    { body: { items: [] }, headers: { ETag: "e" } }, { status: 201, body: { items: [], skipped: [] } },
    { body: ITEM }, { status: 204 },
  );
  const api = createApi({ fetch: f });
  await api.me(); await api.homeHubUrl(); await api.categories(); await api.listItems();
  await api.addItems("milk"); await api.setCategory(7, "Dairy"); await api.deleteItem(7);
  for (const c of f.calls) assert.ok(allowed(c), `${c.method} ${c.url}`);
});

test("store calls and updateItem (SPEC §11.5)", async () => {
  const COSTCO = { id: 3, name: "Costco", item_count: 0 };
  const f = fakeFetch(
    { body: { stores: [COSTCO] } },
    { status: 201, body: COSTCO },
    { body: { ...COSTCO, name: "Aldi" } },
    { status: 204 },
    { body: { ...ITEM, store: { id: 3, name: "Costco" } } },
    { body: ITEM },
  );
  const api = createApi({ fetch: f });
  assert.deepEqual(await api.stores(), [COSTCO]);
  assert.deepEqual(await api.createStore("Costco"), COSTCO);
  assert.equal((await api.renameStore(3, "Aldi")).name, "Aldi");
  await api.deleteStore(3);
  assert.equal((await api.updateItem(42, { store_id: 3 })).store.id, 3);
  await api.setCategory(42, "Dairy");
  assert.deepEqual(f.calls.map((c) => [c.method, c.url, c.body ?? null]), [
    ["GET", "/api/stores", null],
    ["POST", "/api/stores", '{"name":"Costco"}'],
    ["PATCH", "/api/stores/3", '{"name":"Aldi"}'],
    ["DELETE", "/api/stores/3", null],
    ["PATCH", "/api/items/42", '{"store_id":3}'],
    ["PATCH", "/api/items/42", '{"category":"Dairy"}'],
  ]);
  for (const c of f.calls) assert.ok(allowed(c), `${c.method} ${c.url}`);
  for (const c of f.calls.filter((c) => c.body)) assert.equal(c.headers["Content-Type"], "application/json");
});

test("createStore surfaces 409 conflict as an ApiError", async () => {
  const f = fakeFetch({ status: 409, body: { error: { code: "conflict", message: "A store named 'Costco' already exists." } } });
  const api = createApi({ fetch: f });
  await assert.rejects(api.createStore("costco"), (e) => e instanceof ApiError && e.status === 409 && e.code === "conflict");
});
