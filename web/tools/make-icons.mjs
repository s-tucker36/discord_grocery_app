// Generates the PWA icons as PNGs with no dependencies.
//   node tools/make-icons.mjs
// Output: icons/basket-favicon.png and the three PWA icons in icons/.
import { deflateSync } from "node:zlib";
import { writeFileSync, mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const BASE = [14, 10, 23];
const GLOW = [77, 42, 129];
const OUTLINE = [225, 205, 255];
const CHECK = [174, 127, 255];

const BASKET = [
  [[.21, .43], [.79, .43]],
  [[.25, .43], [.32, .71], [.68, .71], [.75, .43]],
  [[.34, .43], [.44, .26]],
  [[.66, .43], [.56, .26]],
];
const TICK = [[[.415, .56], [.48, .62], [.585, .52]]];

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

function strokeSegments(paths, scale) {
  const point = (v) => .5 + (v - .5) * scale;
  return paths.flatMap((path) => path.slice(1).map((end, i) =>
    [...path[i], ...end].map(point),
  ));
}

// Coordinates are in a 0..1 unit square.
function draw(size, { maskable }) {
  const out = Buffer.alloc(size * size * 4);
  const radius = maskable ? 0 : .26;
  // Keep the mark within the maskable safe zone (a centered 80% circle).
  const scale = maskable ? .92 : 1;
  const basket = strokeSegments(BASKET, scale);
  const check = strokeSegments(TICK, scale);
  const SS = 3;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      let covered = 0, outline = 0, tick = 0, rim = 0;
      for (let sy = 0; sy < SS; sy++) for (let sx = 0; sx < SS; sx++) {
        const u = (x + (sx + 0.5) / SS) / size, v = (y + (sy + 0.5) / SS) / size;
        const cx = Math.max(radius - u, 0, u - (1 - radius));
        const cy = Math.max(radius - v, 0, v - (1 - radius));
        const edge = Math.min(u, v, 1 - u, 1 - v, radius - Math.hypot(cx, cy));
        if (!maskable && edge < 0) continue;
        covered++;
        if (!maskable && edge < .022) rim++;
        if (basket.some((segment) => segDist(u, v, ...segment) <= .026 * scale)) outline++;
        else if (check.some((segment) => segDist(u, v, ...segment) <= .026 * scale)) tick++;
      }
      if (!covered) continue;
      const i = (y * size + x) * 4;
      const glow = Math.max(0, 1 - Math.hypot(x / size - .25, y / size - .03));
      for (let c = 0; c < 3; c++) {
        const bg = BASE[c] + (GLOW[c] - BASE[c]) * glow + 25 * rim / covered;
        out[i + c] = Math.round((bg * (covered - outline - tick) + OUTLINE[c] * outline + CHECK[c] * tick) / covered);
      }
      out[i + 3] = Math.round(255 * covered / (SS * SS));
    }
  }
  return encodePng(size, out);
}

const iconsDir = join(dirname(fileURLToPath(import.meta.url)), "..", "icons");
mkdirSync(iconsDir, { recursive: true });
writeFileSync(join(iconsDir, "basket-favicon.png"), draw(32, { maskable: false }));
writeFileSync(join(iconsDir, "icon-192.png"), draw(192, { maskable: false }));
writeFileSync(join(iconsDir, "icon-512.png"), draw(512, { maskable: false }));
writeFileSync(join(iconsDir, "icon-maskable-512.png"), draw(512, { maskable: true }));
console.log("icons written to", iconsDir);
