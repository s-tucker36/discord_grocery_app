// Port of grocery_sync.parser.format_line (SPEC §3.1).
// Used by Undo to re-add a deleted item via POST /api/items.
//
//   "[quantity ][size ]name"
//
// The quantity is omitted only when it is 1, the name has no digits-only
// token, and the line still parses back to the same item. A few names can't
// round-trip with the quantity in front ("2 pack of gum" reads back as size
// "2 pk"); for those the quantity goes at the first position inside the name
// that parses back correctly ("pack 2 of gum"). Keep in step with parser.py.

import { parseLine } from "./parse.js";

const DIGITS_ONLY = /^\d+$/;

function same(a, b) {
  return a !== null && a.name === b.name && a.quantity === b.quantity && a.size === b.size;
}

export function formatLine(item) {
  const name = String(item.name);
  const quantity = Number(item.quantity ?? 1);
  const size = item.size == null || item.size === "" ? null : String(item.size);
  const target = { name, quantity, size };
  const nameTokens = name.split(" ");
  const sizePart = size === null ? [] : [size];
  const roundTrips = (text) => same(parseLine(text), target);

  if (quantity === 1 && !nameTokens.some((t) => DIGITS_ONLY.test(t))) {
    const text = [...sizePart, ...nameTokens].join(" ");
    if (roundTrips(text)) return text;
  }
  const template = [String(quantity), ...sizePart, ...nameTokens].join(" ");
  if (roundTrips(template)) return template;
  for (let i = 0; i <= nameTokens.length; i++) {
    const text = [...sizePart, ...nameTokens.slice(0, i), String(quantity), ...nameTokens.slice(i)].join(" ");
    if (roundTrips(text)) return text;
  }
  return template;
}
