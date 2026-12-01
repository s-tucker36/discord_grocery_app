import { test } from "node:test";
import assert from "node:assert/strict";
import { normalizeDisplayName } from "../lib/displayName.js";

test("trims and collapses whitespace", () => {
  assert.deepEqual(normalizeDisplayName("  Sam   T  "), { ok: true, name: "Sam T" });
});

test("enforces 1–64 characters", () => {
  assert.equal(normalizeDisplayName("   ").ok, false);
  assert.equal(normalizeDisplayName("a".repeat(64)).ok, true);
  assert.equal(normalizeDisplayName("a".repeat(65)).ok, false);
});

test("allows Latin-1 but rejects characters a header can't carry", () => {
  assert.equal(normalizeDisplayName("José").ok, true);
  assert.equal(normalizeDisplayName("Sam 🍎").ok, false);
  assert.equal(normalizeDisplayName("山田").ok, false);
  assert.equal(normalizeDisplayName("a\u0000b").ok, false);
});
