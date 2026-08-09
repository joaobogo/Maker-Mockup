// Teams wants two PNGs: a 192×192 colour icon and a 32×32 transparent outline.
// Rather than commit binaries nobody can diff, we draw them — no dependencies,
// just zlib and the PNG spec.
import zlib from "node:zlib";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const OUT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "teams");

const crcTable = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});
const crc32 = (buf) => {
  let c = 0xffffffff;
  for (const b of buf) c = crcTable[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
};

const chunk = (type, data) => {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body));
  return Buffer.concat([len, body, crc]);
};

/** @param {(x:number,y:number)=>[number,number,number,number]} shade */
function png(size, shade) {
  const raw = Buffer.alloc(size * (size * 4 + 1));
  let o = 0;
  for (let y = 0; y < size; y++) {
    raw[o++] = 0; // filter: none
    for (let x = 0; x < size; x++) {
      const [r, g, b, a] = shade(x, y);
      raw[o++] = r;
      raw[o++] = g;
      raw[o++] = b;
      raw[o++] = a;
    }
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 6; // RGBA
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", ihdr),
    chunk("IDAT", zlib.deflateSync(raw, { level: 9 })),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

// An "F" built from three bars, in normalised 0..1 coordinates.
const BARS = [
  [0.34, 0.22, 0.13, 0.56], // spine   [x, y, w, h]
  [0.34, 0.22, 0.34, 0.13], // top arm
  [0.34, 0.44, 0.26, 0.12], // middle arm
];
const inF = (u, v) => BARS.some(([x, y, w, h]) => u >= x && u <= x + w && v >= y && v <= y + h);

const roundedSquare = (u, v, r = 0.18) => {
  const dx = Math.max(r - u, 0, u - (1 - r));
  const dy = Math.max(r - v, 0, v - (1 - r));
  return Math.hypot(dx, dy) <= r;
};

// Colour icon: the accent gold from the manifest, white glyph.
const GOLD = [0xc9, 0x8a, 0x2e];
const color = png(192, (x, y) => {
  const u = (x + 0.5) / 192;
  const v = (y + 0.5) / 192;
  if (!roundedSquare(u, v)) return [0, 0, 0, 0];
  return inF(u, v) ? [255, 255, 255, 255] : [...GOLD, 255];
});

// Outline icon: white glyph on transparent, which is what Teams renders in the
// activity rail.
const outline = png(32, (x, y) => {
  const u = (x + 0.5) / 32;
  const v = (y + 0.5) / 32;
  return inF(u, v) ? [255, 255, 255, 255] : [0, 0, 0, 0];
});

fs.mkdirSync(OUT, { recursive: true });
fs.writeFileSync(path.join(OUT, "color.png"), color);
fs.writeFileSync(path.join(OUT, "outline.png"), outline);
console.log(`wrote ${path.join(OUT, "color.png")} (192×192) and outline.png (32×32)`);
