#!/usr/bin/env node
'use strict';

/*
 * The desktop app starts three Python services from resources/app. Until this
 * guard existed the build copied "*.py" from the repository root, which holds
 * no Python at all, so the copy produced nothing and said nothing: every
 * installer carried an empty service folder and the app could only report that
 * its services were missing.
 *
 * Two checks, both fatal:
 *   1. the sources in desktop/services/ exist and are not empty;
 *   2. if electron-builder left a packaged tree in desktop/release, the same
 *      three files are inside that package's resources/app folder.
 */

import { existsSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const appRoot = resolve(here, '..');
const SERVICES = ['substation_plc.py', 'orion_pqc_server.py', 'alfred_voice.py'];
const SKIP = new Set(['node_modules', '.git', 'runtime', 'site-packages', 'locales']);

const problems = [];

for (const name of SERVICES) {
  const path = join(appRoot, 'services', name);
  if (!existsSync(path) || statSync(path).size === 0) {
    problems.push(`services/${name} is missing or empty`);
  }
}

/** Packaged service folders: <...>/resources/app and <...>/Contents/Resources/app. */
function packagedServiceDirs(root) {
  const found = [];
  const queue = [{ dir: root, depth: 0 }];
  while (queue.length) {
    const { dir, depth } = queue.pop();
    let entries;
    try {
      entries = readdirSync(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      if (!entry.isDirectory()) continue;
      if (SKIP.has(entry.name)) continue;
      const path = join(dir, entry.name);
      if (entry.name === 'resources' || entry.name === 'Resources') {
        const app = join(path, 'app');
        if (existsSync(app)) found.push(app);
        continue;
      }
      if (depth < 5) queue.push({ dir: path, depth: depth + 1 });
    }
  }
  return found;
}

const release = join(appRoot, 'release');
const packaged = existsSync(release) ? packagedServiceDirs(release) : [];

for (const dir of packaged) {
  for (const name of SERVICES) {
    if (!existsSync(join(dir, name))) problems.push(`${dir} is missing ${name}`);
  }
}

if (problems.length) {
  console.error('Orion build: the Python services are not in the package.');
  for (const problem of problems) console.error(`  - ${problem}`);
  console.error('The app would install and immediately report that its services were not found.');
  process.exit(1);
}

const where = packaged.length ? ` and in ${packaged.length} packaged app(s)` : '';
console.log(`services: ${SERVICES.length} present in the source tree${where}.`);
