'use strict';

/*
 * What the app says when a service dies.
 *
 * This is the regression test for the bug that made BUG-012 look like a network
 * problem: every service was started, every one of them exited immediately, and
 * the app waited out the full 45-second startup window and then reported only
 * that nothing was listening. The exit code and the traceback were on disk the
 * whole time.
 *
 * No real Python and no window are involved: ORION_PYTHON points at a shell
 * script that writes a line to stderr and exits 7, which is exactly the shape of
 * an ImportError at import time.
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const Module = require('node:module');

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'orion-backend-'));
const appDir = path.join(tmp, 'app');
const userData = path.join(tmp, 'user-data');
fs.mkdirSync(appDir, { recursive: true });
fs.mkdirSync(userData, { recursive: true });

// backend.js asks electron two things: where user data lives and whether it is
// packaged. Neither exists under plain node, so both are stubbed before the
// module is loaded.
const originalLoad = Module._load;
Module._load = function (request, parent, isMain) {
  if (request === 'electron') {
    return { app: { isPackaged: false, resourcesPath: tmp, getPath: () => userData } };
  }
  return originalLoad.apply(this, arguments);
};

process.env.ORION_APP_DIR = appDir;

const { Backend } = require('../main/backend');

for (const name of ['substation_plc.py', 'orion_pqc_server.py', 'alfred_voice.py']) {
  fs.writeFileSync(path.join(appDir, name), '# fixture, never executed\n');
}

const fakePython = path.join(tmp, 'fake-python');
fs.writeFileSync(
  fakePython,
  '#!/bin/sh\necho "ImportError: No module named comtypes" >&2\nexit 7\n',
  { mode: 0o755 },
);
process.env.ORION_PYTHON = fakePython;

test('a service that dies reports its exit code and stderr instead of a bare timeout', async () => {
  const started = Date.now();
  const result = await new Backend().start();
  const elapsed = Date.now() - started;

  assert.strictEqual(result.ok, false, 'starting services that die is a failure');
  assert.strictEqual(result.reason, 'crash', 'a dead process is not a timeout');

  assert.match(result.message, /orion_pqc_server\.py exited with code 7/);
  assert.match(result.message, /ImportError: No module named comtypes/);
  assert.doesNotMatch(result.message, /did not answer within/, 'the old message hid the cause');

  assert.ok(elapsed < 10000, `answered in ${elapsed}ms rather than waiting out 45s`);

  const runs = result.status.runs;
  assert.strictEqual(runs.length, 3, 'every service is accounted for');
  assert.deepStrictEqual(
    runs.map((run) => run.script).sort(),
    ['alfred_voice.py', 'orion_pqc_server.py', 'substation_plc.py'],
  );
  assert.ok(runs.every((run) => run.exitCode === 7), 'each exit code is reported');
});
