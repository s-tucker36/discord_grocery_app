import { test } from "node:test";
import assert from "node:assert/strict";
import { knownStores, groupByStore, effectiveView, effectiveFilter, restoreFields, ANY_STORE } from "../lib/stores.js";

const CATS = ["Produce", "Dairy", "Other"];
const COSTCO = { id: 3, name: "Costco" };
const ALDI = { id: 7, name: "aldi" };
const item = (id, name, category, store = null) => ({ id, name, category, store, quantity: 1, size: null });

const ITEMS = [
  item(1, "milk", "Dairy", COSTCO),
  item(2, "apples", "Produce", COSTCO),
  item(3, "bread", "Other"),
  item(4, "cheese", "Dairy", ALDI),
  item(5, "pears", "Produce"),
];

test("knownStores merges the list and item stores, alphabetical, case-insensitive", () => {
  assert.deepEqual(knownStores([COSTCO], ITEMS), [ALDI, COSTCO]);
  assert.deepEqual(knownStores([{ ...COSTCO, item_count: 2 }], []), [COSTCO]);
  assert.deepEqual(knownStores(null, null), []);
});

test("groupByStore: stores alphabetical, then Any store; categories inside", () => {
  const sections = groupByStore(ITEMS, [COSTCO, ALDI], CATS);
  assert.deepEqual(sections.map((s) => s.label), ["aldi", "Costco", ANY_STORE]);
  const costco = sections[1];
  assert.deepEqual(costco.groups.map((g) => [g.category, g.items.map((i) => i.name)]),
    [["Produce", ["apples"]], ["Dairy", ["milk"]]]);
  assert.deepEqual(sections[2].groups.map((g) => g.category), ["Produce", "Other"]);
  assert.equal(sections[2].store, null);
});

test("groupByStore omits empty stores", () => {
  const sections = groupByStore([item(1, "milk", "Dairy")], [COSTCO, ALDI], CATS);
  assert.deepEqual(sections.map((s) => s.label), [ANY_STORE]);
});

test("groupByStore with a filter shows that store and Any store only", () => {
  const sections = groupByStore(ITEMS, [COSTCO, ALDI], CATS, { onlyStoreId: 3 });
  assert.deepEqual(sections.map((s) => s.label), ["Costco", ANY_STORE]);
});

test("effectiveView: saved choice wins; otherwise By store once a store exists", () => {
  assert.equal(effectiveView(null, [], []), "aisle");
  assert.equal(effectiveView(null, [COSTCO], []), "store");
  assert.equal(effectiveView(null, [], [item(1, "milk", "Dairy", COSTCO)]), "store");
  assert.equal(effectiveView("aisle", [COSTCO], []), "aisle");
  assert.equal(effectiveView("store", [], []), "store");
  assert.equal(effectiveView("bogus", [], []), "aisle");
});

test("effectiveFilter drops a filter for a store that no longer exists", () => {
  assert.equal(effectiveFilter(3, [COSTCO], []), 3);
  assert.equal(effectiveFilter(3, [ALDI], []), null);
  assert.equal(effectiveFilter(null, [COSTCO], []), null);
});

test("restoreFields: only what differs", () => {
  const removed = item(1, "milk", "Frozen", COSTCO);
  assert.deepEqual(restoreFields(removed, item(9, "milk", "Frozen", COSTCO)), {});
  assert.deepEqual(restoreFields(removed, item(9, "milk", "Dairy", null)), { category: "Frozen", store_id: 3 });
  assert.deepEqual(restoreFields(item(1, "milk", "Dairy"), item(9, "milk", "Dairy", ALDI)), { store_id: null });
});
