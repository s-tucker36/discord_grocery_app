// Port of grocery_sync.parser.parse_line (SPEC §3.2). The Python parser is
// the real one: the server parses everything the app sends. This copy exists
// only so formatLine (lib/format.js) can check that its output parses back
// to the same item, exactly as the Python format_line does.
const UNITS = new Map([
  ["g", "g"], ["gram", "g"], ["grams", "g"],
  ["kg", "kg"], ["kilo", "kg"], ["kilos", "kg"],
  ["mg", "mg"], ["oz", "oz"],
  ["fl oz", "fl oz"], ["floz", "fl oz"], ["fl.oz", "fl oz"],
  ["lb", "lb"], ["lbs", "lb"], ["pound", "lb"], ["pounds", "lb"],
  ["ml", "ml"],
  ["l", "L"], ["liter", "L"], ["liters", "L"], ["litre", "L"], ["litres", "L"],
  ["gal", "gal"], ["gallon", "gal"], ["gallons", "gal"],
  ["qt", "qt"], ["quart", "qt"], ["quarts", "qt"],
  ["pt", "pt"], ["pint", "pt"], ["pints", "pt"],
  ["ct", "ct"], ["count", "ct"],
  ["pk", "pk"], ["pack", "pk"], ["packs", "pk"],
  ["dozen", "dozen"], ["doz", "dozen"],
]);
const NUM = String.raw`(?:\d+\/\d+|\d+(?:\.\d+)?)`;
const NUM_RE = new RegExp(`^${NUM}$`);
const unitKeys = [...UNITS.keys()].map((k) => k.replace(/[.]/g, "\\.")).sort((a, b) => b.length - a.length);
const GLUED_RE = new RegExp(`^(${NUM})(${unitKeys.join("|")})$`, "i");

function findSize(tokens) {
  for (let i = 0; i < tokens.length; i++) {
    const glued = tokens[i].match(GLUED_RE);
    if (glued) return { start: i, len: 1, size: `${glued[1]} ${UNITS.get(glued[2].toLowerCase())}` };
    if (NUM_RE.test(tokens[i])) {
      const two = tokens.slice(i + 1, i + 3).join(" ").toLowerCase();
      if (i + 2 < tokens.length && UNITS.has(two)) return { start: i, len: 3, size: `${tokens[i]} ${UNITS.get(two)}` };
      const one = tokens[i + 1]?.toLowerCase();
      if (one && UNITS.has(one)) return { start: i, len: 2, size: `${tokens[i]} ${UNITS.get(one)}` };
    }
  }
  return null;
}

function takeQuantity(tokens) {
  const idx = tokens.findIndex((t) => /^\d+$/.test(t) && +t >= 1 && +t <= 999);
  if (idx === -1) return { quantity: 1, rest: tokens };
  return { quantity: +tokens[idx], rest: tokens.filter((_, i) => i !== idx) };
}

export function parseLine(text) {
  let s = text.trim().replace(/\s+/g, " ");
  s = s.replace(/^(?:[-*•]|\[ \]|\[[xX]\]|[0-9]+[.)])(?: |$)/, "").trim();
  if (!s) return null;
  const tokens = s.split(" ");
  const found = findSize(tokens);
  let size = null;
  let rest = tokens;
  if (found) {
    size = found.size;
    rest = tokens.filter((_, i) => i < found.start || i >= found.start + found.len);
  }
  let { quantity, rest: nameTokens } = takeQuantity(rest);
  if (nameTokens.length === 0 && found) {
    size = null;
    ({ quantity, rest: nameTokens } = takeQuantity(tokens));
  }
  if (nameTokens.length === 0) return null;
  return { name: nameTokens.join(" ").slice(0, 100).trimEnd(), quantity, size };
}
