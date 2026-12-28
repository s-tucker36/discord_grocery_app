import { setImmediate } from "node:timers/promises";
import { test } from "node:test";
import assert from "node:assert/strict";

test("the Home-Hub link appears when the app reconnects after an offline launch", async (t) => {
  const elements = new Map();
  const element = (id) => {
    if (!elements.has(id)) {
      elements.set(id, Object.assign(new EventTarget(), {
        hidden: true,
        setAttribute() {},
        querySelectorAll: () => [],
        append() {},
      }));
    }
    return elements.get(id);
  };
  globalThis.window = new EventTarget();
  globalThis.document = Object.assign(new EventTarget(), {
    visibilityState: "visible",
    getElementById: element,
    createDocumentFragment: () => ({}),
  });
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: {} });
  // Drive polling with the app's online event.
  t.mock.method(globalThis, "setTimeout", () => 1);
  const url = "https://home.example.ts.net/";
  const replies = new Map([
    ["/api/items", { items: [] }],
    ["/api/stores", { stores: [] }],
    ["/api/home-hub", { url }],
  ]);
  let online = false;
  let hubRequests = 0;
  t.mock.method(globalThis, "fetch", async (path) => {
    if (path === "/api/home-hub") hubRequests++;
    if (!online) throw new TypeError("Offline");
    assert.ok(replies.has(path), path);
    return Response.json(replies.get(path));
  });

  await import("../app.js");
  await setImmediate();
  assert.equal(element("offline-banner").hidden, false);
  assert.equal(element("home-hub-nav").hidden, true);
  assert.equal(hubRequests, 1);

  online = true;
  window.dispatchEvent(new Event("online"));
  await setImmediate();
  assert.equal(element("offline-banner").hidden, true);
  assert.equal(element("home-hub-nav").hidden, false);
  assert.equal(element("home-hub-link").href, url);

  window.dispatchEvent(new Event("online"));
  await setImmediate();
  assert.equal(hubRequests, 2);
});
