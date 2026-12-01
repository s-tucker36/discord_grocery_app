// Local preview: serves web/ plus an in-memory fake of the SPEC §5 API.
// No Discord, no database. For trying the UI only.
//   node tools/mock-api.mjs [port]     (default 8000; set MOCK_ME_SOURCE=default to test the name prompt)
import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const PORT = Number(process.argv[2] ?? 8000);
const CATEGORIES = ["Produce", "Dairy", "Meat & Seafood", "Bakery", "Pantry", "Frozen", "Beverages", "Snacks", "Household", "Personal Care", "Other"];
const KEYWORDS = { Produce: ["apple", "banana", "lettuce"], Dairy: ["milk", "cheese", "eggs", "sour cream"], "Meat & Seafood": ["beef", "chicken"], Bakery: ["bread"], Beverages: ["coke", "7up"] };
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".webmanifest": "application/manifest+json", ".png": "image/png", ".json": "application/json" };

let nextId = 1;
let snowflake = 1312345678901234500n;
const items = [];
const categorize = (name) => Object.entries(KEYWORDS).find(([, ks]) => ks.some((k) => name.toLowerCase().includes(k)))?.[0] ?? "Other";

function add(line, by) {
  const m = line.trim().match(/^(?:(\d{1,3})\s+)?(?:(\d+(?:\.\d+)?\s?(?:gal|L|lb|g|ct))\s+)?(.+)$/);
  if (!m || /^\d+$/.test(line.trim())) return null;
  const item = {
    id: nextId++, name: m[3], quantity: m[1] ? +m[1] : 1, size: m[2] ?? null,
    category: categorize(m[3]), discord_message_id: String(snowflake++), added_by: by,
    created_at: new Date().toISOString(),
  };
  items.push(item);
  return item;
}
["2 1 gal 2% milk", "bread", "1 500 g ground beef", "3 2 L 7up", "bananas", "paper towels"].forEach((l) => add(l, "Sam"));

const sorted = () => [...items].sort((a, b) => CATEGORIES.indexOf(a.category) - CATEGORIES.indexOf(b.category) || a.created_at.localeCompare(b.created_at));
const err = (code, message) => ({ error: { code, message } });

function who(req) {
  if (process.env.MOCK_ME_SOURCE !== "default" && !req.headers["x-display-name"]) return { name: "Sam", source: "tailscale" };
  const h = req.headers["x-display-name"];
  return h ? { name: h, source: "header" } : { name: "app", source: "default" };
}

async function body(req) {
  let s = "";
  for await (const c of req) s += c;
  return JSON.parse(s || "{}");
}

createServer(async (req, res) => {
  const url = new URL(req.url, "http://x");
  const send = (status, obj, headers = {}) => {
    res.writeHead(status, { "Content-Type": "application/json", ...headers });
    res.end(obj === undefined ? "" : JSON.stringify(obj));
  };
  try {
    if (url.pathname.startsWith("/api/")) {
      const p = url.pathname.slice(4);
      const idMatch = p.match(/^\/items\/(\d+)$/);
      if ((req.method === "POST" || req.method === "PATCH") && req.headers["content-type"] !== "application/json")
        return send(415, err("unsupported_media_type", "Use application/json."));
      if (req.method === "GET" && p === "/me") return send(200, who(req));
      if (req.method === "GET" && p === "/health") return send(200, { status: "ok", db: "ok" });
      if (req.method === "GET" && p === "/categories") return send(200, { categories: CATEGORIES });
      if (req.method === "GET" && p === "/items") {
        const b = JSON.stringify({ items: sorted() });
        const etag = `"${createHash("sha1").update(b).digest("hex")}"`;
        if (req.headers["if-none-match"] === etag) { res.writeHead(304, { ETag: etag }); return res.end(); }
        res.writeHead(200, { "Content-Type": "application/json", ETag: etag });
        return res.end(b);
      }
      if (req.method === "POST" && p === "/items") {
        const { text } = await body(req);
        const lines = String(text ?? "").split("\n").filter((l) => l.trim());
        const created = [], skipped = [];
        for (const l of lines) { const it = add(l, who(req).name); it ? created.push(it) : skipped.push(l); }
        if (!created.length) return send(422, err("nothing_parsed", "No items found in that text."));
        return send(201, { items: created, skipped });
      }
      if (idMatch) {
        const idx = items.findIndex((i) => i.id === +idMatch[1]);
        if (idx === -1) return send(404, err("not_found", `Item ${idMatch[1]} does not exist.`));
        if (req.method === "GET") return send(200, items[idx]);
        if (req.method === "DELETE") { items.splice(idx, 1); return send(204); }
        if (req.method === "PATCH") {
          const { category } = await body(req);
          if (!CATEGORIES.includes(category)) return send(422, err("validation_error", "Unknown category."));
          items[idx].category = category;
          return send(200, items[idx]);
        }
      }
      return send(404, err("not_found", "No such endpoint."));
    }
    const rel = normalize(url.pathname === "/" ? "/index.html" : url.pathname).replace(/^(\.\.[/\\])+/, "");
    const data = await readFile(join(ROOT, rel));
    res.writeHead(200, { "Content-Type": TYPES[extname(rel)] ?? "application/octet-stream" });
    res.end(data);
  } catch (e) {
    if (e.code === "ENOENT") return send(404, err("not_found", "Not found."));
    send(500, err("internal", String(e)));
  }
}).listen(PORT, "127.0.0.1", () => console.log(`mock grocery-sync on http://127.0.0.1:${PORT}`));
