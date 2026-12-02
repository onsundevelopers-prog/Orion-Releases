#!/usr/bin/env node
'use strict';

/*
 * Fail the packaging run when the installer would not contain what it claims.
 *
 * electron-builder copies extraResources with a filter and does not mind when a
 * filter matches nothing, so a checkout without the Python services or the HUD
 * produced a perfectly valid installer that could not start a single service.
 * The app then reported "no scripts" to the user on first launch. That is the
 * worst possible place to discover the problem, so it is checked here, before
 * electron-builder runs, and the build stops with the missing paths named.
 *
 * The paths are the ones electron-builder actually reads:
 *   extraResources  ../*.py, ../requirements.txt, ../orion_hud.html -> Resources/app
 *   extraResources  hud/** (the copy sync-hud.mjs makes)            -> Resources/app/hud
 */

import { existsSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const appRoot = resolve(here, '..');
const repoRoot = resolve(appRoot, '..');

// main/backend.js starts exactly these, in this order.
const SERVICES = ['substation_plc.py', 'orion_pqc_server.py', 'alfred_voice.py'];

const problems = [];

for (const name of SERVICES) {
  const path = join(repoRoot, name);
  if (!existsSync(path)) {
    problems.push(`service script missing: ${path}`);
  } else if (statSync(path).size === 0) {
    problems.push(`service script is empty: ${path}`);
  }
}

const hudDir = join(repoRoot, 'hud');
if (!existsSync(hudDir)) {
  problems.push(`HUD directory missing: ${hudDir}`);
} else if (readdirSync(hudDir).length === 0) {
  problems.push(`HUD directory is empty: ${hudDir}`);
}

// electron-builder copies it into Resources/app and the packaged interpreter is
// installed from it. Without it the services cannot import their dependencies.
const requirements = join(repoRoot, 'requirements.txt');
if (!existsSync(requirements)) {
  problems.push(`requirements.txt missing: ${requirements}`);
}

// electron-builder packages desktop/hud, which sync-hud.mjs copies from the
// repository root. Checking only the source would pass a bundle with an empty
// interface, so both are checked.
const packagedHud = join(appRoot, 'hud');
if (!existsSync(packagedHud) || readdirSync(packagedHud).length === 0) {
  problems.push(`the HUD copy that gets packaged is missing or empty: ${packagedHud}`);
}

const hudPage = join(repoRoot, 'orion_hud.html');
if (!existsSync(hudPage)) {
  problems.push(`HUD page missing: ${hudPage}`);
}

if (problems.length > 0) {
  console.error('Orion: refusing to package an installer that cannot start its services.');
  for (const problem of problems) console.error(`  - ${problem}`);
  console.error('');
  console.error('The desktop app only ships the services and HUD that live at the repository');
  console.error(`root (${repoRoot}). The items listed above are not there, so the installer`);
  console.error('would install an app that cannot do anything.');
  console.error('');
  console.error('Either build from a checkout that contains them, or stage them into this');
  console.error('checkout before packaging (see docs/engineering/BUNDLE_SERVICES.md).');
  process.exit(1);
}

console.log(`bundle: ${SERVICES.length} service scripts, hud/ and orion_hud.html are present.`);
