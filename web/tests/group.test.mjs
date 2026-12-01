import { test } from "node:test";
import assert from "node:assert/strict";
import { groupByCategory } from "../lib/group.js";

const CATS = ["Produce", "Dairy", "Meat & Seafood", "Bakery", "Pantry", "Frozen", "Beverages", "Snacks", "Household", "Personal Care", "Other"];
const it = (id, category) => ({ id, name: `i${id}`, category });

test("groups follow the category list order and skip empty ones", () => {
  const groups = groupByCategory([it(1, "Other"), it(2, "Dairy"), it(3, "Produce"), it(4, "Dairy")], CATS);
  assert.deepEqual(groups.map((g) => g.category), ["Produce", "Dairy", "Other"]);
  assert.deepEqual(groups[1].items.map((i) => i.id), [2, 4]);
});

test("unknown categories go last; missing category counts as Other", () => {
  const groups = groupByCategory([it(1, "Mystery"), it(2, "Bakery"), { id: 3, name: "x" }], CATS);
  assert.deepEqual(groups.map((g) => g.category), ["Bakery", "Other", "Mystery"]);
});

test("empty list gives no groups", () => {
  assert.deepEqual(groupByCategory([], CATS), []);
});
