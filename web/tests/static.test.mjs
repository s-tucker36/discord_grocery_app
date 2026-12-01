// Checks the static files: manifest, icons, and index.html references.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const read = (p) => readFileSync(ROOT + p);

function pngSize(buf) {
  assert.equal(buf.subarray(0, 8).toString("hex"), "89504e470d0a1a0a", "not a PNG");
  return [buf.readUInt32BE(16), buf.readUInt32BE(20)];
}

test("manifest has the fields SPEC §6 requires", () => {
  const m = JSON.parse(read("manifest.webmanifest"));
  assert.ok(m.name);
  assert.equal(m.display, "standalone");
  assert.match(m.theme_color, /^#[0-9a-f]{6}$/i);
  assert.ok(m.start_url);
  const sizes = m.icons.map((i) => i.sizes);
  assert.ok(sizes.includes("192x192"));
  assert.ok(sizes.includes("512x512"));
});

test("manifest icons exist with the declared sizes", () => {
  const m = JSON.parse(read("manifest.webmanifest"));
  for (const icon of m.icons) {
    assert.ok(existsSync(ROOT + icon.src), icon.src);
    const [w, h] = pngSize(read(icon.src));
    assert.equal(`${w}x${h}`, icon.sizes, icon.src);
  }
});

test("index.html links the manifest, styles and app, and every local reference exists", () => {
  const html = read("index.html").toString();
  assert.match(html, /<link rel="manifest" href="manifest.webmanifest">/);
  assert.match(html, /<meta name="viewport"[^>]*width=device-width/);
  assert.match(html, /<script type="module" src="app.js">/);
  for (const [, ref] of html.matchAll(/(?:href|src)="([^"#:]+)"/g)) {
    assert.ok(existsSync(ROOT + ref), `index.html references missing ${ref}`);
  }
});

test("app.js registers the service worker", () => {
  assert.match(read("app.js").toString(), /serviceWorker\.register\("sw\.js"\)/);
});

test("no secrets or env lookups in the web app", () => {
  for (const f of ["app.js", "sw.js", "lib/api.js"]) {
    const src = read(f).toString();
    assert.doesNotMatch(src, /DISCORD_TOKEN|Authorization:\s*Bot|discord\.com\/api/i, f);
  }
});

test("styles support dark mode and 44px tap targets", () => {
  const css = read("styles.css").toString();
  assert.match(css, /prefers-color-scheme:\s*dark/);
  assert.match(css, /--tap:\s*44px/);
});

test("the hidden attribute always wins over component display rules", () => {
  // .filter-bar sets display:flex; without this rule it showed while hidden.
  assert.match(read("styles.css").toString(), /\[hidden\]\s*\{\s*display:\s*none\s*!important;?\s*\}/);
});
