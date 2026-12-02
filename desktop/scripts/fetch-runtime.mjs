// Bundles a relocatable CPython interpreter, plus the packages the Orion
// services import, into desktop/runtime. electron-builder copies that folder to
// Resources/runtime and main/backend.js prefers it over whatever Python the
// user happens to have installed.
//
// macOS is why this exists. Windows packages python.org's embeddable
// distribution from CI, and that distribution has no macOS equivalent — which
// is how the macOS disk images came to ship with no interpreter at all and no
// way to start their services. python-build-standalone builds a CPython that is
// relocatable by design, so it runs correctly from inside an .app bundle.
//
// Usage:
//   node scripts/fetch-runtime.mjs                     # this machine's arch
//   node scripts/fetch-runtime.mjs --arch=arm64        # one macOS slice
//   node scripts/fetch-runtime.mjs --arch=x64 --platform=darwin
import { execFileSync } from 'node:child_process';
import { chmodSync, createWriteStream, existsSync, mkdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { fileURLToPath } from 'node:url';
import { readExclusions, splitRequirements } from './requirements.mjs';

// Pinned so a build is reproducible and a broken upstream release cannot change
// what ships. 3.11 matches the embeddable Windows interpreter.
const PYTHON = '3.11.18';
const STANDALONE_TAG = '20261201';

const TRIPLES = {
  darwin: { arm64: 'aarch64-apple-darwin', x64: 'x86_64-apple-darwin' },
  linux: { arm64: 'aarch64-unknown-linux-gnu', x64: 'x86_64-unknown-linux-gnu' },
};

const here = dirname(fileURLToPath(import.meta.url));
const desktop = join(here, '..');
const repository = join(desktop, '..');
const runtime = join(desktop, 'runtime');
const interpreter = join(runtime, 'bin', 'python3');
const marker = join(runtime, '.orion-runtime.json');

function fail(message) {
  console.error(`runtime: ${message}`);
  process.exit(1);
}

const options = new Map();
for (const argument of process.argv.slice(2)) {
  const [key, value = ''] = argument.replace(/^--/, '').split('=');
  options.set(key, value);
}

const platform = options.get('platform') || process.platform;
const arch = options.get('arch') || process.arch;

if (platform === 'win32') {
  fail(
    'Windows uses python.org\'s embeddable distribution, which CI sets up in\n' +
      '       .github/workflows/desktop-app.yml. This script covers macOS and Linux.',
  );
}

const triple = TRIPLES[platform]?.[arch];
if (!triple) {
  fail(`no interpreter is published for platform "${platform}" on arch "${arch}".`);
}

// The services import far more than the five packages that were once installed
// here as a guess (the voice engine alone pulls mss, sounddevice, comtypes,
// pycaw, faster-whisper and kokoro-onnx). Installing a subset produced a
// runtime that started every script straight into an ImportError, which the app
// then reported as a port timeout. There is exactly one list of what the
// services need, and this is it — checked before anything is downloaded, so a
// failed build cannot leave a half-populated runtime behind.
const requirements = join(repository, 'requirements.txt');
if (!existsSync(requirements)) {
  fail(
    'no requirements.txt at the repository root.\n' +
      '       It is the only list of what the services import, so a runtime built\n' +
      '       without it would start them straight into ImportError. Stage it with\n' +
      '       the services (docs/engineering/BUNDLE_SERVICES.md) and build again.',
  );
}

// Windows installs the whole list. Every other platform drops the names in
// requirements/windows-only.txt: pip cannot build the Windows COM bindings that
// pycaw and comtypes need, and a successful install of them would still fail at
// import. The exclusions are a file, not a guess, so they can be reviewed.
const exclusions =
  platform === 'win32'
    ? []
    : readExclusions(readFileSync(join(desktop, 'requirements', 'windows-only.txt'), 'utf8'));
const { install, skipped } = splitRequirements(readFileSync(requirements, 'utf8'), exclusions);
if (skipped.length > 0) {
  console.log(`runtime: skipping Windows-only packages on ${platform}: ${skipped.join(', ')}`);
}
const platformRequirements = join(tmpdir(), `orion-requirements-${platform}-${arch}.txt`);
writeFileSync(platformRequirements, `${install.join('\n')}\n`, 'utf8');

// Re-running a build must not download 26 MB again, but a runtime for the other
// architecture is not reusable: it is copied into the bundle as-is.
if (existsSync(marker) && existsSync(interpreter)) {
  try {
    const bundled = JSON.parse(readFileSync(marker, 'utf8'));
    if (bundled.python === PYTHON && bundled.triple === triple) {
      console.log(`runtime: ${PYTHON} for ${triple} is already bundled, leaving it alone.`);
      process.exit(0);
    }
    console.log(`runtime: replacing ${bundled.triple || 'unknown'} with ${triple}.`);
  } catch {
    console.log('runtime: an unreadable marker was found, rebuilding the runtime.');
  }
}

const url =
  `https://github.com/astral-sh/python-build-standalone/releases/download/${STANDALONE_TAG}/` +
  `cpython-${PYTHON}%2B${STANDALONE_TAG}-${triple}-install_only.tar.gz`;

console.log(`runtime: fetching ${PYTHON} for ${triple}`);
console.log(`runtime: ${url}`);

const archive = join(tmpdir(), `orion-cpython-${triple}.tar.gz`);
const response = await fetch(url, { redirect: 'follow' });
if (!response.ok || !response.body) {
  fail(`the interpreter download failed with HTTP ${response.status}.`);
}
await pipeline(Readable.fromWeb(response.body), createWriteStream(archive));
console.log(`runtime: downloaded ${(statSync(archive).size / 1048576).toFixed(1)} MB`);

// Start from nothing: a runtime left over from another arch or another build
// is worse than no runtime, because it looks correct.
rmSync(runtime, { recursive: true, force: true });
mkdirSync(runtime, { recursive: true });

try {
  // The archive holds a single top-level python/ directory; strip it so the
  // interpreter lands at runtime/bin/python3, which is where main/backend.js
  // looks when the app is packaged.
  execFileSync('tar', ['-xzf', archive, '-C', runtime, '--strip-components=1'], { stdio: 'inherit' });
} finally {
  rmSync(archive, { force: true });
}

if (!existsSync(interpreter)) {
  fail('the archive did not contain bin/python3, so the bundle would not start.');
}
chmodSync(interpreter, 0o755);

try {
  execFileSync(
    interpreter,
    ['-m', 'pip', 'install', '--no-warn-script-location', '--disable-pip-version-check', '-r', platformRequirements],
    { stdio: 'inherit' },
  );
} catch {
  fail('installing the service dependencies into the bundled interpreter failed.');
}

// Fail here, naming the package, rather than on a user's first launch.
const imports = ['websockets', 'pqcrypto', 'cryptography', 'pymodbus', 'numpy'];
for (const name of imports) {
  try {
    execFileSync(interpreter, ['-c', `import ${name}`], { stdio: 'ignore' });
  } catch {
    fail(`the bundled interpreter cannot import ${name}.`);
  }
}

const version = execFileSync(interpreter, ['--version'], { encoding: 'utf8' }).trim();
writeFileSync(
  marker,
  `${JSON.stringify(
    {
      python: PYTHON,
      triple,
      platform,
      arch,
      source: url,
      packages: [`-r ${requirements}`],
      skippedWindowsOnly: skipped,
    },
    null,
    2,
  )}\n`,
  'utf8',
);

console.log(`runtime: ${version} for ${triple} is bundled, with ${imports.join(', ')}.`);
