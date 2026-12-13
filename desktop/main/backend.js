'use strict';

const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { spawn, execFileSync } = require('node:child_process');
const { app } = require('electron');

const C2_HOST = '127.0.0.1';
const C2_PORT = 8765;
const ENGINE_PORT = 8767;
const STARTUP_TIMEOUT_MS = 45000;

// The assistant engine starts first: it is what the orb and the console talk
// to. The legacy telemetry services stay optional, so a machine without them
// still gets a working assistant instead of nothing at all.
const SERVICES = [
  { module: 'orion', args: ['serve'], log: 'engine', engine: true },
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
      ORION_HOME: process.env.ORION_HOME || dataDirectory(),
      PYTHONPATH: appDirectory() + (process.env.PYTHONPATH ? path.delimiter + process.env.PYTHONPATH : ''),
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
    const scripts = SERVICES.map((service) => {
      const target = service.module
        ? path.join(appDir, service.module, '__main__.py')
        : path.join(appDir, service.script);
      return {
        name: service.module ? `${service.module} (engine)` : service.script,
        path: target,
        present: fs.existsSync(target),
      };
    });
    const engineOnline = await probePort(C2_HOST, ENGINE_PORT);
    return {
      online: engineOnline,
      engineOnline,
      telemetryOnline: await probePort(),
      enginePort: ENGINE_PORT,
      host: C2_HOST,
      port: C2_PORT,
      python,
      appDir,
      scripts,
      missing: scripts.filter((script) => !script.present).map((script) => script.name),
      running: this.pids.length > 0,
      logs: this.logs,
      error: this.lastError,
      platform: `${os.platform()} ${os.release()}`,
    };
  }

  servicePath(service, appDir) {
    return service.module
      ? path.join(appDir, service.module, '__main__.py')
      : path.join(appDir, service.script);
  }

  async start() {
    const already = await probePort(C2_HOST, ENGINE_PORT);
    const appDir = appDirectory();
    const available = SERVICES.filter((service) => fs.existsSync(this.servicePath(service, appDir)));
    if (already) {
      this.lastError = null;
      return { ok: true, alreadyRunning: true, status: await this.status() };
    }
    if (available.length === 0) {
      this.lastError = `The Orion engine was not found in ${appDir}.`;
      return { ok: false, reason: 'no-scripts', message: this.lastError, status: await this.status() };
    }

    const python = findPython();
    if (!python) {
      this.lastError = 'No Python interpreter was found for the local services.';
      return { ok: false, reason: 'no-python', message: this.lastError, status: await this.status() };
    }

    const env = this.childEnv();
    const failures = [];

    for (const service of available) {
      const stdout = path.join(this.logs, `${service.log}.log`);
      const stderr = path.join(this.logs, `${service.log}.err.log`);
      try {
        const out = fs.openSync(stdout, 'a');
        const err = fs.openSync(stderr, 'a');
        const args = service.module
          ? ['-u', '-m', service.module, ...(service.args || [])]
          : ['-u', path.join(appDir, service.script)];
        const child = spawn(python, args, {
          cwd: appDir,
          env,
          stdio: ['ignore', out, err],
          windowsHide: true,
        });
        child.once('error', (error) => {
          failures.push(`${service.script}: ${error.message}`);
        });
        child.once('exit', () => {
          this.pids = this.pids.filter((pid) => pid !== child.pid);
        });
        if (child.pid) this.pids.push(child.pid);
      } catch (error) {
        failures.push(`${service.script}: ${error.message}`);
      }
    }

    if (this.pids.length === 0) {
      this.lastError = failures.join('; ') || 'The services could not be started.';
      return { ok: false, reason: 'spawn-failed', message: this.lastError, status: await this.status() };
    }

    const deadline = Date.now() + STARTUP_TIMEOUT_MS;
    while (Date.now() < deadline) {
      if (await probePort(C2_HOST, ENGINE_PORT)) {
        this.lastError = null;
        return { ok: true, alreadyRunning: false, status: await this.status() };
      }
      await delay(400);
    }

    this.lastError = `Orion started the services, but the engine on ${C2_HOST}:${ENGINE_PORT} did not answer within ${STARTUP_TIMEOUT_MS / 1000}s.`;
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

module.exports = { Backend, probePort, findPython, appDirectory, C2_HOST, C2_PORT, ENGINE_PORT, SERVICES };
