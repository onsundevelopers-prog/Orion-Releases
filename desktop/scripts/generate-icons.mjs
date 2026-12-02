#!/usr/bin/env node
'use strict';

/*
 * Generate Orion's application and tray icons.
 *
 * The installer needs a PNG (electron-builder derives the .ico from a 1024px
 * image) and the tray needs a small one. Both are the same orb, drawn here with
 * the Node standard library so building icons never depends on an image
 * package, a Python interpreter, or a particular interpreter name — `python3`
 * does not exist on Windows and `python` is not guaranteed on macOS.
 *
 *     node scripts/generate-icons.mjs
 */

import { mkdir, writeFile } from 'node:fs/promises';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import zlib from 'node:zlib';

const CRC_TABLE = Array.from({ length: 256 }, (_, index) => {
  let value = index;
  for (let bit = 0; bit < 8; bit += 1) value = value & 1 ? 0xedb88320 ^ (value >>> 1) : value >>> 1;
  return value >>> 0;
});

// Implemented here rather than using zlib.crc32, which needs Node 20.15+.
function crc32(buffer) {
  let crc = 0xffffffff;
  for (const byte of buffer) crc = CRC_TABLE[(crc ^ byte) & 0xff] ^ (crc >>> 8);
  return (crc ^ 0xffffffff) >>> 0;
}

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '..');

const ACCENT = [0.35, 0.84, 0.91];
const CORE = [0.016, 0.035, 0.05];

const clamp = (value, low = 0, high = 1) => (value < low ? low : value > high ? high : value);

function smoothstep(edge0, edge1, value) {
  if (edge1 === edge0) return value < edge0 ? 0 : 1;
  const t = clamp((value - edge0) / (edge1 - edge0));
  return t * t * (3 - 2 * t);
}

/** Colour at normalised coordinates (-1..1 on both axes), as [r, g, b, a]. */
function sample(x, y) {
  const radius = Math.hypot(x, y);
  const sphere = 1 - smoothstep(0.72, 0.76, radius);
  const halo = (1 - smoothstep(0.74, 1.0, radius)) * 0.3;

  if (sphere <= 0.002 && halo <= 0.004) return [0, 0, 0, 0];

  const normalZ = Math.sqrt(Math.max(0, 1 - radius * radius));
  const diffuse = Math.max(0, x * -0.45 + y * 0.72 + normalZ * 0.55);
  const rim = Math.pow(clamp(1 - normalZ), 2.1);

  const angle = Math.atan2(y, x);
  const swirl = Math.sin(angle * 3 + radius * 9) * 0.5 + 0.5;
  const veins = smoothstep(0.58, 1.0, swirl) * (0.3 + 0.7 * rim);

  const colour = CORE.map((channel) => channel + diffuse * 0.05);
  for (let i = 0; i < 3; i += 1) {
    colour[i] += rim * ACCENT[i] * 0.95;
    colour[i] += veins * ACCENT[i] * 0.28;
  }

  const alpha = sphere * (0.72 + 0.28 * rim) + halo;
  const total = clamp(alpha);
  if (total <= 0) return [0, 0, 0, 0];

  // Composite the lit sphere over the accent halo.
  const rgb = [0, 1, 2].map((i) =>
    Math.round(clamp((colour[i] * sphere * (0.72 + 0.28 * rim) + ACCENT[i] * halo) / total) * 255),
  );
  return [rgb[0], rgb[1], rgb[2], Math.round(total * 255)];
}

function chunk(kind, payload) {
  const header = Buffer.alloc(4);
  header.writeUInt32BE(payload.length, 0);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(Buffer.concat([kind, payload])), 0);
  return Buffer.concat([header, kind, payload, crc]);
}

async function writePng(path, size) {
  const rows = Buffer.alloc(size * (1 + size * 4));
  let offset = 0;
  for (let row = 0; row < size; row += 1) {
    rows[offset] = 0; // filter type: none
    offset += 1;
    const y = ((row + 0.5) / size) * 2 - 1;
    for (let column = 0; column < size; column += 1) {
      const x = ((column + 0.5) / size) * 2 - 1;
      const pixel = sample(x, y);
      rows[offset] = pixel[0];
      rows[offset + 1] = pixel[1];
      rows[offset + 2] = pixel[2];
      rows[offset + 3] = pixel[3];
      offset += 4;
    }
  }

  const header = Buffer.alloc(13);
  header.writeUInt32BE(size, 0);
  header.writeUInt32BE(size, 4);
  header[8] = 8; // bit depth
  header[9] = 6; // colour type: RGBA
  header[10] = 0;
  header[11] = 0;
  header[12] = 0;

  const data = Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk(Buffer.from('IHDR'), header),
    chunk(Buffer.from('IDAT'), zlib.deflateSync(rows, { level: 9 })),
    chunk(Buffer.from('IEND'), Buffer.alloc(0)),
  ]);

  await mkdir(dirname(path), { recursive: true });
  await writeFile(path, data);
  console.log(`wrote ${relative(root, path).split('\\').join('/')} (${size}x${size}, ${data.length} bytes)`);
}

await writePng(join(root, 'build', 'icon.png'), 1024);
await writePng(join(root, 'assets', 'tray.png'), 32);
