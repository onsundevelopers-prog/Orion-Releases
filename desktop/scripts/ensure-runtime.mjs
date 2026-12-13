// electron-builder fails when an extraResources source is missing, so a local
// build without a bundled interpreter still needs the directory to exist. CI
// fills it with a real runtime (the embeddable build on Windows, fetch-runtime.mjs
// on macOS); a marker file is what a build with no interpreter gets, and the app
// reports that honestly instead of pretending it can start.
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const runtime = join(here, '..', 'runtime');

// extraResources points at this folder, and electron-builder refuses to package
// a source that does not exist. On a host without the HUD source tree it stays
// empty, which packages cleanly.
mkdirSync(join(here, '..', 'hud'), { recursive: true });

if (existsSync(join(runtime, 'python.exe')) || existsSync(join(runtime, 'bin', 'python3'))) {
  console.log('runtime: an interpreter is already bundled, leaving it alone.');
} else {
  mkdirSync(runtime, { recursive: true });
  writeFileSync(
    join(runtime, 'NO-INTERPRETER.txt'),
    'This build has no bundled Python runtime.\n\n' +
      'The app will look for python.exe on PATH and report that it found none if\n' +
      'there is not one. CI bundles an interpreter on Windows and macOS; a local\n' +
      'macOS build can too with node scripts/fetch-runtime.mjs, and a local build\n' +
      'on any platform by placing one in desktop/runtime before packaging.\n',
    'utf8',
  );
  console.log('runtime: no interpreter bundled; wrote NO-INTERPRETER.txt.');
}
