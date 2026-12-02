'use strict';

/*
 * The requirements split.
 *
 * The services ship one dependency list and both installers install from it,
 * but two of its entries are Windows COM bindings. If the macOS runtime tries
 * them, pip fails or the interpreter imports a package that cannot work, so the
 * split has to keep everything except exactly those names — no more, no less.
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

// ESM module, loaded dynamically inside the tests.
const load = () => import('../scripts/requirements.mjs');

const REQUIREMENTS = `# Orion PQC Core — runtime dependencies.
# --- core: server, PQC transport, telemetry -------------------------
websockets>=12,<16
pqcrypto>=0.3.4
cryptography>=42
pymodbus>=3.6
numpy>=1.26,<3

# --- desktop integration ---------------------------------------------
mss>=9
pillow>=10
psutil>=5.9
sounddevice>=0.4.6
comtypes>=1.4
pycaw>=20240210

# --- voice ------------------------------------------------------------
faster-whisper>=1.0.2
kokoro-onnx>=0.3.5
`;

test('package names are read through markers, extras and specifiers', async () => {
  const { packageName } = await load();
  assert.strictEqual(packageName('pillow>=10'), 'pillow');
  assert.strictEqual(packageName('comtypes>=1.4 ; sys_platform == "win32"'), 'comtypes');
  assert.strictEqual(packageName('kokoro-onnx>=0.3.5'), 'kokoro-onnx');
  assert.strictEqual(packageName('requests[socks]==2.0'), 'requests');
  assert.strictEqual(packageName('  PyAudio>=0.2.11 '), 'pyaudio');
  assert.strictEqual(packageName('# a comment'), null);
  assert.strictEqual(packageName(''), null);
});

test('macOS installs everything except the Windows-only packages', async () => {
  const { splitRequirements, readExclusions } = await load();
  const windowsOnly = readExclusions(
    fs.readFileSync(path.join(__dirname, '..', 'requirements', 'windows-only.txt'), 'utf8'),
  );
  assert.deepStrictEqual(windowsOnly.sort(), ['comtypes', 'pycaw']);

  const { install, skipped } = splitRequirements(REQUIREMENTS, windowsOnly);
  assert.deepStrictEqual(skipped.sort(), ['comtypes', 'pycaw']);

  const text = install.join('\n');
  for (const kept of ['websockets', 'pqcrypto', 'cryptography', 'pymodbus', 'numpy', 'mss', 'pillow', 'psutil', 'sounddevice', 'faster-whisper', 'kokoro-onnx']) {
    assert.ok(text.includes(kept), `${kept} must still be installed on macOS`);
  }
  for (const gone of ['comtypes', 'pycaw', 'pycaw>=20240210']) {
    assert.ok(!install.some((line) => line.startsWith(gone)), `${gone} must not be installed on macOS`);
  }
  assert.ok(text.startsWith('# Orion PQC Core'), 'comments are carried through unchanged');
});

test('Windows installs the list unmodified', async () => {
  const { splitRequirements } = await load();
  const { install, skipped } = splitRequirements(REQUIREMENTS, []);
  assert.deepStrictEqual(skipped, []);
  assert.strictEqual(install.join('\n'), REQUIREMENTS, 'the file is reproduced byte for byte');
  assert.ok(install.includes('comtypes>=1.4'));
  assert.ok(install.includes('pycaw>=20240210'));
});

test('a name is matched regardless of case', async () => {
  const { splitRequirements } = await load();
  const { skipped } = splitRequirements('PyCaw>=2024\nCOMTYPES>=1.4\n', ['comtypes', 'pycaw']);
  assert.deepStrictEqual(skipped, ['pycaw', 'comtypes']);
});
