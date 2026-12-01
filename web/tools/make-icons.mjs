// Generates the PWA icons as PNGs with no dependencies.
//   node tools/make-icons.mjs
// Output: icons/icon-192.png, icons/icon-512.png, icons/icon-maskable-512.png
import { deflateSync } from "node:zlib";
import { writeFileSync, mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const BG = [0x2f, 0x7d, 0x4f];
const FG = [0xff, 0xff, 0xff];

const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});
function crc32(buf) {
  let c = 0xffffffff;
  for (const b of buf) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}
function chunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const td = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(td));
  return Buffer.concat([len, td, crc]);
}
export function encodePng(size, rgba) {
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; ihdr[9] = 6; ihdr[10] = 0; ihdr[11] = 0; ihdr[12] = 0;
  const raw = Buffer.alloc(size * (size * 4 + 1));
  for (let y = 0; y < size; y++) {
    raw[y * (size * 4 + 1)] = 0;
    rgba.copy(raw, y * (size * 4 + 1) + 1, y * size * 4, (y + 1) * size * 4);
  }
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", ihdr),
    chunk("IDAT", deflateSync(raw, { level: 9 })),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

function segDist(px, py, ax, ay, bx, by) {
  const dx = bx - ax, dy = by - ay;
  const t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)));
  return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
}

// Coordinates are in a 0..1 unit square.
function draw(size, { maskable }) {
  const out = Buffer.alloc(size * size * 4);
  const radius = maskable ? 0 : 0.22;          // rounded square for "any"
  const s = maskable ? 0.62 : 0.78;            // glyph scale (maskable safe zone = 80% circle)
  const off = (1 - s) / 2;
  const P = (x, y) => [off + x * s, off + y * s];
  const pts = [P(0.18, 0.52), P(0.42, 0.76), P(0.84, 0.28)]; // checkmark
  const stroke = 0.11 * s;
  const SS = 4;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      let bg = 0, fg = 0;
      for (let sy = 0; sy < SS; sy++) for (let sx = 0; sx < SS; sx++) {
        const u = (x + (sx + 0.5) / SS) / size, v = (y + (sy + 0.5) / SS) / size;
        const cx = Math.max(radius - u, 0, u - (1 - radius));
        const cy = Math.max(radius - v, 0, v - (1 - radius));
        const inBg = radius === 0 || Math.hypot(cx, cy) <= radius;
        if (!inBg) continue;
        bg++;
        const d = Math.min(
          segDist(u, v, ...pts[0], ...pts[1]),
          segDist(u, v, ...pts[1], ...pts[2]),
        );
        if (d <= stroke / 2) fg++;
      }
      const n = SS * SS, i = (y * size + x) * 4;
      const a = bg / n, f = bg ? fg / bg : 0;
      for (let c = 0; c < 3; c++) out[i + c] = Math.round(BG[c] * (1 - f) + FG[c] * f);
      out[i + 3] = Math.round(a * 255);
    }
  }
  return encodePng(size, out);
}

const iconsDir = join(dirname(fileURLToPath(import.meta.url)), "..", "icons");
mkdirSync(iconsDir, { recursive: true });
writeFileSync(join(iconsDir, "icon-192.png"), draw(192, { maskable: false }));
writeFileSync(join(iconsDir, "icon-512.png"), draw(512, { maskable: false }));
writeFileSync(join(iconsDir, "icon-maskable-512.png"), draw(512, { maskable: true }));
console.log("icons written to", iconsDir);
