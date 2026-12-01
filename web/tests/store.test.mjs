import { test } from "node:test";
import assert from "node:assert/strict";
import { createStore } from "../lib/store.js";

function memoryStorage() {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k), m };
}

test("round-trips JSON values under a prefix", () => {
  const backing = memoryStorage();
  const s = createStore(backing);
  s.set("items", [{ id: 1 }]);
  assert.deepEqual(s.get("items"), [{ id: 1 }]);
  assert.ok(backing.m.has("grocery-sync:items"));
  s.remove("items");
  assert.equal(s.get("items"), null);
});

test("never throws when storage is broken or missing", () => {
  const broken = { getItem() { throw new Error("denied"); }, setItem() { throw new Error("quota"); }, removeItem() { throw new Error("x"); } };
  const s = createStore(broken);
  assert.equal(s.get("a"), null);
  assert.equal(s.set("a", 1), false);
  assert.doesNotThrow(() => s.remove("a"));
  const none = createStore(null);
  assert.equal(none.get("a"), null);
});

test("corrupt JSON reads as null", () => {
  const backing = memoryStorage();
  backing.setItem("grocery-sync:x", "{not json");
  assert.equal(createStore(backing).get("x"), null);
});
