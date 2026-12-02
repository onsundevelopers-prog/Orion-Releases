'use strict';

const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { spawn, execFileSync } = require('node:child_process');
const { app } = require('electron');

const C2_HOST = '127.0.0.1';
const C2_PORT = 8765;
const STARTUP_TIMEOUT_MS = 45000;
// Every child exiting is not the same as "nothing will ever listen": a service
// can hand off to a detached worker and exit 0. The port gets this long to
// appear before the result is called a crash.
const EXIT_GRACE_MS = 4000;

// Same order the shipped launcher uses: the simulator and the server first so
// the HUD has telemetry by the time it connects, then the voice engine.
const SERVICES = [
  { script: 'substation_plc.py', log: 'plc' },
  { script: 'orion_pqc_server.py', log: 'server' },
  { script: 'alfred_voice.py', log: 'voice' },
];

function appDirectory() {
  if (process.env.ORION_APP_DIR) return path.resolve(process.env.ORION_APP_DIR);
  if (app.isPackaged) return path.join(process.resourcesPath, 'app');
  return path.resolve(__dirname, '..', '..');
}

function dataDirectory() {
  return path.join(app.getPath('userData'));
}

function logDirectory() {
  return path.join(dataDirectory(), 'logs');
}

function onPath(command) {
  try {
    const finder = process.platform === 'win32' ? 'where' : 'which';
    const found = execFileSync(finder, [command], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
    const first = found.split(/\r?\n/).map((line) => line.trim()).find(Boolean);
    return first || null;
  } catch {
    return null;
  }
}

function findPython() {
  const candidates = [];
  if (process.env.ORION_PYTHON) candidates.push(process.env.ORION_PYTHON);

  if (app.isPackaged) {
    const runtime = path.join(process.resourcesPath, 'runtime');
    candidates.push(
      path.join(runtime, 'pythonw.exe'),
      path.join(runtime, 'python.exe'),
      path.join(runtime, 'bin', 'python3'),
    );
  }

  const local = appDirectory();
  if (process.platform === 'win32') {
    candidates.push(
      path.join(local, '.venv_voice', 'Scripts', 'python.exe'),
      path.join(local, '.venv', 'Scripts', 'python.exe'),
      path.join(local, 'venv', 'Scripts', 'python.exe'),
    );
  } else {
    candidates.push(
      path.join(local, '.venv_voice', 'bin', 'python3'),
      path.join(local, '.venv', 'bin', 'python3'),
      path.join(local, 'venv', 'bin', 'python3'),
    );
  }

  for (const candidate of candidates) {
    try {
      if (candidate && fs.statSync(candidate).isFile()) return candidate;
    } catch {
      /* keep looking */
    }
  }

  // `py` is the Windows launcher, and it is the only interpreter name present
  // when Python came from the Microsoft Store or was installed without adding
  // python.exe to PATH. Without it those machines report "no interpreter".
  return onPath(process.platform === 'win32' ? 'python' : 'python3') ||
    onPath('python') ||
    onPath('py');
}

function probePort(host = C2_HOST, port = C2_PORT, timeout = 700) {
  return new Promise((resolve) => {
    const socket = new net.Socket();
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      socket.destroy();
      resolve(result);
    };
    socket.setTimeout(timeout);
    socket.once('connect', () => finish(true));
    socket.once('timeout', () => finish(false));
    socket.once('error', () => finish(false));
    socket.connect(port, host);
  });
}

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// How much of a service's own error output is worth showing. A Python
// traceback ends with the line that matters, so the tail is the useful part.
const TAIL_LINES = 12;
const TAIL_CHARS = 1200;

function readTail(file, from = 0) {
  try {
    // `from` is the size of the log before this run started. The logs are
    // appended to across runs, so without it a user who fixes a dependency and
    // presses Start again is shown the traceback from the run they just fixed.
    const text = (from > 0 ? fs.readFileSync(file, 'utf8').slice(from) : fs.readFileSync(file, 'utf8')).trimEnd();
    if (!text) return '';
    return text.split(/\r?\n/).slice(-TAIL_LINES).join('\n').slice(-TAIL_CHARS);
  } catch {
    return '';
  }
}

/**
 * One line per service: how it died and the end of what it wrote to stderr.
 *
 * This exists because the app used to wait the full startup timeout and report
 * "did not answer within 45s" no matter why, which is the same message for a
 * missing dependency, a syntax error and a port that is genuinely slow. The
 * exit code and the traceback are the only things that tell them apart.
 */
function describeExits(runs) {
  return runs
    .map((run) => {
      const how = run.signal ? `was killed by ${run.signal}` : `exited with code ${run.exitCode}`;
      const detail = readTail(run.stderr, run.errFrom) || readTail(run.stdout, run.outFrom);
      const file = path.basename(run.stderr);
      return detail
        ? `${run.script} ${how}. Last lines of ${file}:\n${detail}`
        : `${run.script} ${how} and wrote nothing to ${file}.`;
    })
    .join('\n\n');
}

/**
 * Supervises the local Python services behind the app.
 *
 * Nothing here pretends to work: every outcome is reported with the reason it
 * failed, the interpreter it used and where the logs went, so the UI can show
 * the truth instead of a spinner.
 */
class Backend {
  constructor() {
    this.pids = [];
    this.logs = logDirectory();
    this.lastError = null;
    // What each service did on the last start(): pid, exit code, signal.
    this.runs = [];
  }

  childEnv() {
    const cache = path.join(dataDirectory(), 'cache');
    const huggingface = path.join(cache, 'huggingface');
    for (const dir of [this.logs, cache, huggingface, path.join(huggingface, 'hub'), path.join(cache, 'torch'), path.join(cache, 'tmp')]) {
      try {
        fs.mkdirSync(dir, { recursive: true });
      } catch {
        /* reported later through the spawn error */
      }
    }
    return {
      ...process.env,
      HF_HOME: process.env.HF_HOME || huggingface,
      HF_HUB_CACHE: process.env.HF_HUB_CACHE || path.join(huggingface, 'hub'),
      HUGGINGFACE_HUB_CACHE: process.env.HUGGINGFACE_HUB_CACHE || path.join(huggingface, 'hub'),
      TORCH_HOME: process.env.TORCH_HOME || path.join(cache, 'torch'),
      PYTHONDONTWRITEBYTECODE: '1',
    };
  }

  async status() {
    const appDir = appDirectory();
    const python = findPython();
    const scripts = SERVICES.map((service) => ({
      name: service.script,
      path: path.join(appDir, service.script),
      present: fs.existsSync(path.join(appDir, service.script)),
    }));
    return {
      online: await probePort(),
      host: C2_HOST,
      port: C2_PORT,
      python,
      appDir,
      scripts,
      missing: scripts.filter((script) => !script.present).map((script) => script.name),
      running: this.pids.length > 0,
      runs: this.runs.map((run) => ({
        script: run.script,
        pid: run.pid,
        exitCode: run.exitCode,
        signal: run.signal,
      })),
      logs: this.logs,
      error: this.lastError,
      platform: `${os.platform()} ${os.release()}`,
    };
  }

  async start() {
    if (await probePort()) {
      this.lastError = null;
      return { ok: true, alreadyRunning: true, status: await this.status() };
    }

    const python = findPython();
    if (!python) {
      this.lastError = 'No Python interpreter was found for the local services.';
      return { ok: false, reason: 'no-python', message: this.lastError, status: await this.status() };
    }

    const appDir = appDirectory();
    const available = SERVICES.filter((service) => fs.existsSync(path.join(appDir, service.script)));
    if (available.length === 0) {
      this.lastError = `The Orion service scripts were not found in ${appDir}.`;
      return { ok: false, reason: 'no-scripts', message: this.lastError, status: await this.status() };
    }

    const env = this.childEnv();
    const failures = [];
    const runs = available.map((service) => ({
      script: service.script,
      stdout: path.join(this.logs, `${service.log}.log`),
      stderr: path.join(this.logs, `${service.log}.err.log`),
      pid: null,
      exitCode: null,
      signal: null,
      errFrom: 0,
      outFrom: 0,
    }));

    for (const run of runs) {
      try {
        run.errFrom = fs.existsSync(run.stderr) ? fs.statSync(run.stderr).size : 0;
        run.outFrom = fs.existsSync(run.stdout) ? fs.statSync(run.stdout).size : 0;
        const out = fs.openSync(run.stdout, 'a');
        const err = fs.openSync(run.stderr, 'a');
        const child = spawn(python, ['-u', path.join(appDir, run.script)], {
          cwd: appDir,
          env,
          stdio: ['ignore', out, err],
          windowsHide: true,
        });
        run.pid = child.pid || null;
        child.once('error', (error) => {
          failures.push(`${run.script}: ${error.message}`);
          // A process that never ran is not a process that exited with 0.
          if (run.exitCode === null) run.exitCode = 'spawn-error';
        });
        child.once('exit', (code, signal) => {
          run.exitCode = code;
          run.signal = signal;
          this.pids = this.pids.filter((pid) => pid !== child.pid);
        });
        if (child.pid) this.pids.push(child.pid);
      } catch (error) {
        failures.push(`${run.script}: ${error.message}`);
        if (run.exitCode === null) run.exitCode = 'spawn-error';
      }
    }

    this.runs = runs;

    if (this.pids.length === 0) {
      this.lastError = failures.join('; ') || 'The services could not be started.';
      return { ok: false, reason: 'spawn-failed', message: this.lastError, status: await this.status() };
    }

    const exited = (run) => run.exitCode !== null || run.signal !== null;
    const deadline = Date.now() + STARTUP_TIMEOUT_MS;
    while (Date.now() < deadline) {
      if (await probePort()) {
        this.lastError = null;
        return { ok: true, alreadyRunning: false, status: await this.status() };
      }
      // Everything has already died. Waiting out the clock cannot open the
      // port, and the reason is already on disk.
      if (runs.every(exited)) break;
      await delay(400);
    }

    if (runs.every(exited)) {
      const graceDeadline = Date.now() + EXIT_GRACE_MS;
      while (Date.now() < graceDeadline) {
        if (await probePort()) {
          this.lastError = null;
          return { ok: true, alreadyRunning: false, status: await this.status() };
        }
        await delay(400);
      }
      const clean = runs.every((run) => run.exitCode === 0 && !run.signal);
      const tail = describeExits(runs);
      this.lastError = clean
        ? `Every service exited with code 0, but nothing is listening on ${C2_HOST}:${C2_PORT}.\n\n${tail}`
        : tail;
      return { ok: false, reason: clean ? 'exited' : 'crash', message: this.lastError, status: await this.status() };
    }

    this.lastError = `Orion started the services, but ${C2_HOST}:${C2_PORT} did not answer within ${STARTUP_TIMEOUT_MS / 1000}s.`;
    return { ok: false, reason: 'timeout', message: this.lastError, status: await this.status() };
  }

  stop() {
    const stopped = [];
    for (const pid of this.pids) {
      try {
        if (process.platform === 'win32') {
          execFileSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'ignore' });
        } else {
          process.kill(pid, 'SIGTERM');
        }
        stopped.push(pid);
      } catch {
        /* already gone */
      }
    }
    this.pids = [];
    return stopped.length;
  }

  owns(pid) {
    return this.pids.includes(pid);
  }
}

module.exports = { Backend, probePort, findPython, appDirectory, C2_HOST, C2_PORT };
