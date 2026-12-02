#!/usr/bin/env node
'use strict';

/*
 * Copy the tactical HUD into the desktop app before running or packaging.
 *
 * The HUD is the product's existing interface and stays owned by the repository
 * root (hud/ and orion_hud.html). The desktop app embeds that same page
 * unmodified, so it is copied in at build time rather than duplicated in git
 * where the two copies would drift apart.
 */

import { cp, mkdir, stat } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const appRoot = resolve(here, '..');
const repoRoot = resolve(appRoot, '..');

const sources = [
  { from: join(repoRoot, 'hud'), to: join(appRoot, 'hud'), kind: 'directory' },
  { from: join(repoRoot, 'orion_hud.html'), to: join(appRoot, 'orion_hud.html'), kind: 'file' },
];

async function exists(path) {
  try {
    await stat(path);
    return true;
  } catch {
    return false;
  }
}

// A packaging host can legitimately have no source tree (the release
// repository holds only installers). Set ORION_HUD_OPTIONAL=1 there: the app
// still builds, with an empty HUD folder, instead of failing the build.
const optional = process.env.ORION_HUD_OPTIONAL === '1';

let missing = 0;
for (const source of sources) {
  if (!(await exists(source.from))) {
    if (optional) {
      console.warn(`Orion: ${source.from} is missing; continuing without it because ORION_HUD_OPTIONAL=1.`);
      if (source.kind === 'directory') await mkdir(source.to, { recursive: true });
      continue;
    }
    console.error(`Orion: ${source.from} is missing, so the HUD cannot be bundled.`);
    missing += 1;
    continue;
  }
  if (source.kind === 'directory') {
    await mkdir(source.to, { recursive: true });
  }
  await cp(source.from, source.to, { recursive: true, force: true });
  console.log(`synced ${source.from} -> ${source.to}`);
}

if (missing > 0) {
  process.exit(1);
}
