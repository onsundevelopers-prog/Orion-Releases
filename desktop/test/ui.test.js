'use strict';

/*
 * Renderer behaviour tests.
 *
 * The real renderer files are executed in a DOM with a stub bridge, so these
 * cover the parts of the product that do not need a window server: first-run
 * onboarding, the returning-user path, navigation, the offline state and the
 * settings bindings.
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const ROOT = path.join(__dirname, '..');

const delay = (ms = 0) => new Promise((resolve) => setTimeout(resolve, ms));

function baseSnapshot(settings = {}) {
  return {
    settings: {
      onboardingComplete: false,
      onboardingStep: 0,
      startAtLogin: false,
      startBackendOnLaunch: true,
      orbVisible: true,
      reduceMotion: false,
      ...settings,
    },
    link: { state: 'online', persona: 'alfred', pending: false },
    history: [],
    backendRunning: false,
  };
}

function backendStatus(overrides = {}) {
  return {
    online: true,
    host: '127.0.0.1',
    port: 8765,
    python: '/usr/bin/python3',
    appDir: '/opt/orion',
    scripts: [],
    missing: [],
    running: true,
    logs: '/home/user/.config/Orion/logs',
    error: null,
    platform: 'linux 6.0',
    ...overrides,
  };
}

function makeBridge(overrides = {}) {
  const calls = [];
  const listeners = [];
  const bridge = {
    platform: 'linux',
    calls,
    getState: async () => baseSnapshot(),
    setState: async (patch) => {
      calls.push(['setState', patch]);
      return baseSnapshot(patch);
    },
    sendCommand: async (text) => {
      calls.push(['sendCommand', text]);
      return { ok: true };
    },
    selectPersona: async (id) => {
      calls.push(['selectPersona', id]);
      return true;
    },
    clearHistory: async () => {
      calls.push(['clearHistory']);
      return true;
    },
    backendStatus: async () => {
      calls.push(['backendStatus']);
      return backendStatus();
    },
    startServices: async () => {
      calls.push(['startServices']);
      return { ok: true };
    },
    stopServices: async () => {
      calls.push(['stopServices']);
      return { stopped: 1 };
    },
    retryLink: async () => true,
    finishOnboarding: async (options) => {
      calls.push(['finishOnboarding', options]);
      return baseSnapshot({ onboardingComplete: true });
    },
    replayOnboarding: async () => {
      calls.push(['replayOnboarding']);
      return true;
    },
    info: async () => ({ version: '1.0.0', platform: 'linux', electron: '33.4.11' }),
    showOrb: async () => {
      calls.push(['showOrb']);
      return true;
    },
    windowControl: async () => true,
    onPush: (handler) => {
      listeners.push(handler);
      return () => {};
    },
    emit: (payload) => listeners.forEach((listener) => listener(payload)),
    ...overrides,
  };
  return bridge;
}

async function mountApp(bridgeOverrides = {}, snapshotPatch = {}) {
  const html = fs
    .readFileSync(path.join(ROOT, 'renderer/app/index.html'), 'utf8')
    .replace('<script src="app.js"></script>', '');
  const dom = new JSDOM(html, { runScripts: 'dangerously', url: 'https://orion.local/app' });
  const defaults = baseSnapshot();
  const snapshot = {
    ...defaults,
    ...snapshotPatch,
    settings: { ...defaults.settings, ...(snapshotPatch.settings || {}) },
  };
  const bridge = makeBridge({
    getState: async () => snapshot,
    ...bridgeOverrides,
  });
  dom.window.orion = bridge;
  dom.window.eval(fs.readFileSync(path.join(ROOT, 'renderer/app/app.js'), 'utf8'));
  await delay(30);
  return { dom, bridge, doc: dom.window.document, win: dom.window };
}

const visible = (node) => Boolean(node) && node.hidden !== true;

test('first launch opens onboarding automatically', async () => {
  const { doc, bridge } = await mountApp();

  const onboarding = doc.querySelector('[data-onboarding]');
  assert.ok(visible(onboarding), 'onboarding is shown on a fresh install');
  assert.match(doc.getElementById('onboardTitle').textContent, /Welcome to Orion/);
  assert.strictEqual(doc.querySelectorAll('#onboardProgress span').length, 4);

  const begin = Array.from(doc.querySelectorAll('.onboard-actions button')).find(
    (button) => button.textContent === 'Begin setup',
  );
  assert.ok(begin, 'there is a way to start setup');
  begin.click();
  await delay(20);
  assert.match(doc.getElementById('onboardTitle').textContent, /What you get/);
  assert.ok(bridge.calls.some(([name, patch]) => name === 'setState' && patch.onboardingStep === 1));
});

test('the connect step runs a real check and reports failure honestly', async () => {
  const failing = backendStatus({ online: false, error: 'Nothing is listening on 127.0.0.1:8765.' });
  let checks = 0;
  const { doc } = await mountApp({
    backendStatus: async () => {
      checks += 1;
      return failing;
    },
  });

  // Step 1 -> 2 triggers the check.
  Array.from(doc.querySelectorAll('.onboard-actions button'))
    .find((button) => button.textContent === 'Begin setup')
    .click();
  await delay(10);
  Array.from(doc.querySelectorAll('.onboard-actions button'))
    .find((button) => button.textContent === 'Continue')
    .click();
  await delay(60);

  const check = doc.querySelector('.onboard-body .check');
  assert.strictEqual(check.dataset.state, 'error', 'a failed check is shown as failed');
  assert.match(check.textContent, /not answering/);
  assert.match(check.textContent, /Nothing is listening/);
  assert.ok(
    Array.from(doc.querySelectorAll('.onboard-actions button')).some((b) => b.textContent === 'Start services'),
    'a failed check offers the real remedy',
  );
  assert.ok(checks >= 1, 'the check actually asked the main process');
});

test('a passing check is reported as connected, and finishing saves the choices', async () => {
  const { doc, bridge } = await mountApp();

  Array.from(doc.querySelectorAll('.onboard-actions button'))
    .find((button) => button.textContent === 'Begin setup')
    .click();
  await delay(10);
  Array.from(doc.querySelectorAll('.onboard-actions button'))
    .find((button) => button.textContent === 'Continue')
    .click();
  await delay(60);

  const check = doc.querySelector('.onboard-body .check');
  assert.strictEqual(check.dataset.state, 'ok');
  assert.match(check.textContent, /Connected to 127\.0\.0\.1:8765/);

  Array.from(doc.querySelectorAll('.onboard-actions button'))
    .find((button) => button.textContent === 'Continue')
    .click();
  await delay(20);

  assert.match(doc.getElementById('onboardTitle').textContent, /You're set/);
  const login = doc.getElementById('onboardLogin');
  const services = doc.getElementById('onboardServices');
  login.checked = true;
  login.dispatchEvent(new doc.defaultView.Event('change'));
  services.checked = false;

  Array.from(doc.querySelectorAll('.onboard-actions button'))
    .find((button) => button.textContent === 'Finish setup')
    .click();
  await delay(40);

  const finish = bridge.calls.find(([name]) => name === 'finishOnboarding');
  assert.ok(finish, 'finishing calls through to the main process');
  assert.deepStrictEqual(
    { startAtLogin: finish[1].startAtLogin, startBackendOnLaunch: finish[1].startBackendOnLaunch },
    { startAtLogin: true, startBackendOnLaunch: false },
  );
  assert.ok(!visible(doc.querySelector('[data-onboarding]')), 'onboarding closes');
});

test('returning users go straight to the console', async () => {
  const { doc } = await mountApp(
    {},
    {
      settings: { onboardingComplete: true },
      history: [
        { id: 'a', role: 'user', speaker: 'USER', text: 'grid status' },
        { id: 'b', role: 'assistant', speaker: 'ALFRED', text: '4800 kV, nominal.' },
      ],
    },
  );

  assert.ok(!visible(doc.querySelector('[data-onboarding]')), 'onboarding is skipped');
  assert.ok(visible(doc.querySelector('[data-pane-view="console"]')));
  assert.strictEqual(doc.querySelectorAll('.turn').length, 2, 'the transcript is restored');
  assert.match(doc.querySelectorAll('.turn')[1].textContent, /4800 kV/);
});

test('navigation switches panes and the HUD loads only when online', async () => {
  const { doc } = await mountApp({}, { settings: { onboardingComplete: true } });

  const hudButton = doc.querySelector('[data-pane="hud"]');
  hudButton.click();
  await delay(20);

  assert.ok(visible(doc.querySelector('[data-pane-view="hud"]')));
  assert.ok(!visible(doc.querySelector('[data-pane-view="console"]')));
  const frame = doc.getElementById('hudFrame');
  assert.strictEqual(
    frame.getAttribute('src'),
    '../../orion_hud.html',
    'the existing HUD is embedded, not rebuilt',
  );
  assert.strictEqual(doc.getElementById('hudCover').hidden, true);

  doc.querySelector('[data-pane="settings"]').click();
  await delay(20);
  assert.ok(visible(doc.querySelector('[data-pane-view="settings"]')));
});

test('an offline service disables sending and explains why', async () => {
  const { doc, bridge } = await mountApp({}, { settings: { onboardingComplete: true } });

  bridge.emit({ type: 'link', link: { state: 'offline', persona: 'alfred' } });
  await delay(10);

  assert.strictEqual(doc.getElementById('consoleSend').disabled, true);
  const status = doc.getElementById('consoleStatus');
  assert.strictEqual(status.hidden, false);
  assert.match(status.textContent, /isn't answering on 127\.0\.0\.1:8765/);

  const start = Array.from(status.querySelectorAll('button')).find((b) => b.textContent === 'Start services');
  assert.ok(start, 'the offline state offers to start the service');
  start.click();
  await delay(30);
  assert.ok(bridge.calls.some(([name]) => name === 'startServices'));
});

test('sending uses the shared command channel, not local state', async () => {
  const { doc, bridge } = await mountApp({}, { settings: { onboardingComplete: true } });

  const input = doc.getElementById('consoleInput');
  input.value = 'restore grid';
  doc.getElementById('consoleComposer').dispatchEvent(new doc.defaultView.Event('submit'));
  await delay(20);

  const send = bridge.calls.find(([name]) => name === 'sendCommand');
  assert.ok(send, 'the text is sent to the main process');
  assert.strictEqual(send[1], 'restore grid');
  assert.strictEqual(input.value, '', 'the field clears only after the send succeeded');
});

test('settings toggles write through to persisted state', async () => {
  const { doc, bridge } = await mountApp({}, { settings: { onboardingComplete: true } });
  doc.querySelector('[data-pane="settings"]').click();
  await delay(20);

  const toggle = (id) => {
    const node = doc.getElementById(id);
    node.checked = !node.checked;
    node.dispatchEvent(new doc.defaultView.Event('change'));
  };

  toggle('optLogin');
  toggle('optServices');
  toggle('optMotion');

  const patches = bridge.calls.filter(([name]) => name === 'setState').map(([, patch]) => patch);
  assert.ok(patches.some((patch) => patch.startAtLogin === true));
  assert.ok(patches.some((patch) => patch.startBackendOnLaunch === false));
  assert.ok(patches.some((patch) => patch.reduceMotion === true));
});

test('service facts come from the real backend status', async () => {
  const { doc } = await mountApp(
    { backendStatus: async () => backendStatus({ online: false, error: 'No Python interpreter was found.' }) },
    { settings: { onboardingComplete: true } },
  );
  doc.querySelector('[data-pane="settings"]').click();
  await delay(40);

  assert.strictEqual(doc.getElementById('factEndpoint').textContent, '127.0.0.1:8765');
  assert.strictEqual(doc.getElementById('factStatus').textContent, 'Offline');
  assert.strictEqual(doc.getElementById('factStatus').dataset.tone, 'error');
  assert.match(doc.getElementById('factPython').textContent, /python3/);
  assert.strictEqual(doc.getElementById('svcError').hidden, false);
  assert.match(doc.getElementById('svcError').textContent, /No Python interpreter/);
});
