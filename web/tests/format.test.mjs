import { test } from "node:test";
import assert from "node:assert/strict";
import { formatLine } from "../lib/format.js";
import { parseLine } from "./helpers/parseLine.mjs";

// SPEC §3.5 table.
const TABLE = [
  ["milk", "milk", 1, null],
  ["2 milk", "milk", 2, null],
  ["milk 2", "milk", 2, null],
  ["2% milk", "2% milk", 1, null],
  ["2 2% milk 1 gal", "2% milk", 2, "1 gal"],
  ["7up", "7up", 1, null],
  ["3 7up 2L", "7up", 3, "2 L"],
  ["500g ground beef", "ground beef", 1, "500 g"],
  ["2 lb chicken thighs", "chicken thighs", 1, "2 lb"],
  ["16 fl oz sour cream", "sour cream", 1, "16 fl oz"],
  ["1.5 L coke", "coke", 1, "1.5 L"],
  ["eggs 12 ct", "eggs", 1, "12 ct"],
  ["- Eggs", "Eggs", 1, null],
  ["1. bread", "bread", 1, null],
  ["2024 calendar", "2024 calendar", 1, null],
  ["1 gal", "gal", 1, null],
];

test("reference parser agrees with the §3.5 table", () => {
  for (const [input, name, quantity, size] of TABLE) {
    assert.deepEqual(parseLine(input), { name, quantity, size }, input);
  }
  assert.equal(parseLine("2"), null);
  assert.equal(parseLine("   "), null);
});

test("formatLine matches the spec example", () => {
  assert.equal(formatLine({ name: "milk", quantity: 2, size: "1 gal" }), "2 1 gal milk");
});

test("quantity 1 is omitted only when the name has no digits-only token", () => {
  assert.equal(formatLine({ name: "milk", quantity: 1, size: null }), "milk");
  assert.equal(formatLine({ name: "eggs 3", quantity: 1, size: null }), "1 eggs 3");
  assert.equal(formatLine({ name: "2024 calendar", quantity: 1, size: null }), "1 2024 calendar");
  assert.equal(formatLine({ name: "2% milk", quantity: 1, size: null }), "2% milk");
});

test("size goes before the name", () => {
  assert.equal(formatLine({ name: "beef 2 kg", quantity: 1, size: "500 g" }), "1 500 g beef 2 kg");
  assert.equal(formatLine({ name: "sour cream", quantity: 1, size: "16 fl oz" }), "16 fl oz sour cream");
});

test("accepts full API Item objects (extra fields ignored)", () => {
  const item = {
    id: 42, name: "2% milk", quantity: 2, size: "1 gal", category: "Dairy",
    discord_message_id: "1312345678901234567", added_by: "Sam", created_at: "2026-11-30T17:05:12.345Z",
  };
  assert.equal(formatLine(item), "2 1 gal 2% milk");
});

test("round-trip: parse(format(x)) == x for every §3.5 row", () => {
  for (const [input] of TABLE) {
    const x = parseLine(input);
    assert.deepEqual(parseLine(formatLine(x)), x, `${input} -> ${formatLine(x)}`);
  }
});

test("round-trip holds for generated items", () => {
  const names = ["milk", "2% milk", "7up", "eggs 3", "2024 calendar", "A1 sauce", "V8", "5-hour energy", "beef 2 kg", "gal", "1000 piece puzzle"];
  const sizes = [null, "1 gal", "500 g", "16 fl oz", "1.5 L", "1/2 lb", "12 ct"];
  const quantities = [1, 2, 12, 999];
  for (const n of names) for (const s of sizes) for (const q of quantities) {
    const x = parseLine(`${q} ${s ?? ""} ${n}`);
    if (!x) continue;
    assert.deepEqual(parseLine(formatLine(x)), x, JSON.stringify(x));
  }
});

test("quantity moves into the name when it would read back as a size", () => {
  assert.equal(formatLine({ name: "pack of gum", quantity: 2, size: null }), "pack 2 of gum");
  assert.equal(formatLine({ name: "- eggs", quantity: 1, size: null }), "1 - eggs");
});

test("agrees with the Python format_line on shared cases", () => {
  // Same cases as tests/test_parser.py::test_format_line.
  const cases = [
    [{ name: "milk", quantity: 2, size: "1 gal" }, "2 1 gal milk"],
    [{ name: "milk", quantity: 1, size: null }, "milk"],
    [{ name: "eggs 3", quantity: 1, size: null }, "1 eggs 3"],
    [{ name: "2024 calendar", quantity: 1, size: null }, "1 2024 calendar"],
    [{ name: "2% milk", quantity: 2, size: "1 gal" }, "2 1 gal 2% milk"],
    [{ name: "beef", quantity: 1, size: "2 kg" }, "2 kg beef"],
    [{ name: "- eggs", quantity: 1, size: null }, "1 - eggs"],
    [{ name: "pack of gum", quantity: 2, size: null }, "pack 2 of gum"],
    [{ name: "g 1000", quantity: 1, size: null }, "g 1 1000"],
  ];
  for (const [item, text] of cases) assert.equal(formatLine(item), text, JSON.stringify(item));
});
