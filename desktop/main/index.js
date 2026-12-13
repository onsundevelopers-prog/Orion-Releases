'use strict';

const path = require('node:path');
const {
  app,
  BrowserWindow,
  Menu,
  Tray,
  dialog,
  globalShortcut,
  ipcMain,
  nativeImage,
  screen,
} = require('electron');

const { Settings } = require('./settings');
const { Backend } = require('./backend');
const { OrionLink } = require('./link');
const windows = require('./windows');

const COMMAND_URL = 'ws://127.0.0.1:8767';
const SMOKE_TEST = process.argv.includes('--smoke-test');
const TOGGLE_SHORTCUT = 'CommandOrControl+Shift+O';

app.setName('Orion');
if (process.platform === 'win32') app.setAppUserModelId('com.orion.pqccore');
if (process.platform === 'linux') app.commandLine.appendSwitch('enable-transparent-visuals');

let settings = null;
let backend = null;
let link = null;
let orbWindow = null;
let appWindow = null;
let tray = null;
let quitting = false;
let backendStartedByUs = false;
let isExpanded = false;
let positionTimer = null;
let dragTimer = null;
let dragOrigin = null;

function liveWindows() {
  return [orbWindow, appWindow].filter((win) => win && !win.isDestroyed() && !win.webContents.isDestroyed());
}

function broadcast(payload) {
  for (const win of liveWindows()) {
    win.webContents.send('orion:push', payload);
  }
}

function snapshot() {
  return {
    settings: settings.all(),
    link: {
      state: link ? link.state : 'offline',
      persona: link ? link.persona : 'alfred',
      pending: Boolean(link && link.pending),
      activity: link && link.engineStatus ? link.engineStatus.activity || null : null,
      agent: link && link.engineStatus ? link.engineStatus.agent || null : null,
      engine: link ? link.engineStatus : null,
      approval: link ? link.approval : null,
    },
    history: link ? link.history.slice(-250) : [],
    backendRunning: Boolean(backend && backend.pids.length > 0),
  };
}

function pushSnapshot() {
  broadcast({ type: 'snapshot', snapshot: snapshot() });
}

function syncLoginItem(enabled) {
  try {
    app.setLoginItemSettings({
      openAtLogin: Boolean(enabled),
      openAsHidden: true,
      args: ['--hidden'],
    });
    return true;
  } catch (error) {
    console.error('Orion: could not update the login item.', error.message);
    return false;
  }
}

/* ------------------------------------------------------------------ orb --- */

function rememberOrbPosition() {
  if (!orbWindow || orbWindow.isDestroyed() || isExpanded) return;
  if (positionTimer) clearTimeout(positionTimer);
  positionTimer = setTimeout(() => {
    if (!orbWindow || orbWindow.isDestroyed() || isExpanded) return;
    const { x, y } = orbWindow.getBounds();
    settings.set({ orbPosition: { x, y } });
  }, 400);
}

function showOrb() {
  if (!orbWindow || orbWindow.isDestroyed()) return;
  if (orbWindow.isMinimized()) orbWindow.restore();
  orbWindow.showInactive();
  orbWindow.setAlwaysOnTop(true, 'floating');
}

async function expandOrb() {
  if (!orbWindow || orbWindow.isDestroyed()) return false;
  if (isExpanded) return true;
  isExpanded = true;
  const target = windows.expandedBounds(orbWindow);
  orbWindow.webContents.send('orion:push', { type: 'layout', mode: 'chat' });
  await windows.animateBounds(orbWindow, target, { duration: 190 });
  orbWindow.focus();
  return true;
}

async function collapseOrb() {
  if (!orbWindow || orbWindow.isDestroyed()) return false;
  if (!isExpanded) return true;
  isExpanded = false;
  const target = windows.collapsedBounds(orbWindow);
  await windows.animateBounds(orbWindow, target, { duration: 170 });
  orbWindow.webContents.send('orion:push', { type: 'layout', mode: 'orb' });
  rememberOrbPosition();
  return true;
}

function toggleOrb() {
  if (!orbWindow || orbWindow.isDestroyed()) return;
  if (orbWindow.isVisible()) {
    orbWindow.hide();
    settings.set({ orbVisible: false });
  } else {
    showOrb();
    settings.set({ orbVisible: true });
  }
}

/* ---------------------------------------------------------- application --- */

function ensureAppWindow(pane) {
  if (!appWindow || appWindow.isDestroyed()) {
    appWindow = windows.createAppWindow({ reduceMotion: settings.get('reduceMotion') });
    appWindow.once('ready-to-show', () => {
      appWindow.show();
      appWindow.focus();
    });
    appWindow.webContents.once('did-finish-load', () => {
      if (pane) appWindow.webContents.send('orion:push', { type: 'pane', pane });
    });
    appWindow.on('closed', () => {
      appWindow = null;
    });
  } else {
    if (appWindow.isMinimized()) appWindow.restore();
    appWindow.show();
    appWindow.focus();
    if (pane) appWindow.webContents.send('orion:push', { type: 'pane', pane });
  }
  return appWindow;
}

/* ------------------------------------------------------------- services --- */

async function startServices() {
  const result = await backend.start();
  if (result.ok) {
    backendStartedByUs = true;
    link.connect();
  }
  pushSnapshot();
  return result;
}

function buildTray() {
  const iconPath = path.join(__dirname, '..', 'assets', 'tray.png');
  let icon = nativeImage.createFromPath(iconPath);
  if (icon.isEmpty()) {
    icon = nativeImage.createEmpty();
  }
  tray = new Tray(icon);
  tray.setToolTip('Orion');

  const render = () => {
    const menu = Menu.buildFromTemplate([
      { label: link && link.state === 'online' ? 'Orion — connected' : 'Orion — offline', enabled: false },
      { type: 'separator' },
      {
        label: orbWindow && orbWindow.isVisible() ? 'Hide floating Orion' : 'Show floating Orion',
        click: toggleOrb,
      },
      { label: 'Open Orion', click: () => ensureAppWindow('console') },
      { type: 'separator' },
      { label: 'Start local services', click: () => startServices() },
      {
        label: 'Stop local services',
        enabled: Boolean(backend && backend.pids.length),
        click: () => {
          backend.stop();
          backendStartedByUs = false;
          pushSnapshot();
        },
      },
      { type: 'separator' },
      { label: 'Settings…', click: () => ensureAppWindow('settings') },
      {
        label: 'Quit Orion',
        click: () => {
          quitting = true;
          app.quit();
        },
      },
    ]);
    tray.setContextMenu(menu);
  };

  render();
  tray.on('click', toggleOrb);
  tray.on('right-click', render);
  return render;
}

/* ------------------------------------------------------------------ ipc --- */

function registerIpc(refreshTray) {
  ipcMain.handle('orion:state', () => snapshot());

  ipcMain.handle('orion:set-state', (_event, patch) => {
    const accepted = settings.set(patch || {});
    if ('startAtLogin' in (patch || {})) syncLoginItem(accepted.startAtLogin);
    if ('orbVisible' in (patch || {})) {
      if (accepted.orbVisible) showOrb();
      else if (orbWindow) orbWindow.hide();
    }
    if ('reduceMotion' in (patch || {})) {
      broadcast({ type: 'motion', reduceMotion: accepted.reduceMotion });
    }
    refreshTray && refreshTray();
    pushSnapshot();
    return snapshot();
  });

  ipcMain.handle('orb:expand', () => expandOrb());
  ipcMain.handle('orb:collapse', () => collapseOrb());

  // Dragging a frameless transparent window is done by following the cursor in
  // the main process: it keeps the click target usable (a CSS drag region would
  // swallow clicks) and the window stays glued to the pointer.
  ipcMain.handle('orb:drag-start', () => {
    if (!orbWindow || orbWindow.isDestroyed()) return false;
    const cursor = screen.getCursorScreenPoint();
    const bounds = orbWindow.getBounds();
    dragOrigin = { cursorX: cursor.x, cursorY: cursor.y, x: bounds.x, y: bounds.y };
    if (dragTimer) clearInterval(dragTimer);
    dragTimer = setInterval(() => {
      if (!dragOrigin || !orbWindow || orbWindow.isDestroyed()) return;
      const point = screen.getCursorScreenPoint();
      const current = orbWindow.getBounds();
      orbWindow.setBounds(
        {
          x: dragOrigin.x + (point.x - dragOrigin.cursorX),
          y: dragOrigin.y + (point.y - dragOrigin.cursorY),
          width: current.width,
          height: current.height,
        },
        false,
      );
    }, 16);
    return true;
  });

  ipcMain.handle('orb:drag-end', () => {
    if (dragTimer) {
      clearInterval(dragTimer);
      dragTimer = null;
    }
    dragOrigin = null;
    rememberOrbPosition();
    return true;
  });
  ipcMain.handle('orb:show', () => {
    showOrb();
    settings.set({ orbVisible: true });
    return true;
  });
  ipcMain.handle('orb:hide', () => {
    if (orbWindow) orbWindow.hide();
    settings.set({ orbVisible: false });
    return true;
  });

  ipcMain.handle('app:open', (_event, pane) => {
    ensureAppWindow(pane);
    return true;
  });
  ipcMain.handle('app:ready', () => ({ onboardingComplete: settings.get('onboardingComplete') }));
  ipcMain.handle('app:info', () => ({
    version: app.getVersion(),
    platform: process.platform,
    electron: process.versions.electron,
  }));

  ipcMain.handle('orion:command', (_event, text) => {
    const result = link.sendCommand(text);
    pushSnapshot();
    return result;
  });

  ipcMain.handle('orion:persona', (_event, id) => {
    const sent = link.selectPersona(id);
    if (sent) settings.set({ persona: String(id) });
    return sent;
  });

  ipcMain.handle('orion:clear-history', () => {
    link.clearHistory();
    pushSnapshot();
    return true;
  });

  ipcMain.handle('orion:approve', (_event, id, allow) => link.approve(id, allow));
  ipcMain.handle('orion:cancel', () => link.cancel());
  ipcMain.handle('orion:engine', (_event, type, payload) => {
    const allowed = new Set([
      'models', 'model.select', 'status', 'memory.list', 'memory.search', 'memory.save', 'memory.delete',
      'tasks.list', 'tasks.add', 'tasks.remove', 'tasks.run', 'tasks.toggle',
      'voice.status', 'voice.speak', 'voice.stop', 'security.status', 'config.get', 'config.set',
    ]);
    if (!allowed.has(String(type))) return false;
    return link.request(type, payload);
  });

  ipcMain.handle('backend:status', () => backend.status());
  ipcMain.handle('backend:start', () => startServices());
  ipcMain.handle('backend:stop', () => {
    const stopped = backend.stop();
    backendStartedByUs = false;
    pushSnapshot();
    return { stopped };
  });

  ipcMain.handle('link:retry', () => {
    link.connect();
    return true;
  });

  ipcMain.handle('onboarding:finish', async (_event, options) => {
    const chosen = options || {};
    settings.set({
      onboardingComplete: true,
      startAtLogin: Boolean(chosen.startAtLogin),
      startBackendOnLaunch: Boolean(chosen.startBackendOnLaunch),
    });
    syncLoginItem(Boolean(chosen.startAtLogin));
    if (chosen.startBackendOnLaunch) await startServices();
    pushSnapshot();
    return snapshot();
  });

  ipcMain.handle('onboarding:replay', () => {
    settings.set({ onboardingComplete: false });
    ensureAppWindow('onboarding');
    pushSnapshot();
    return true;
  });

  ipcMain.handle('app:login-item', (_event, enabled) => {
    settings.set({ startAtLogin: Boolean(enabled) });
    return syncLoginItem(Boolean(enabled));
  });

  ipcMain.handle('window:control', (event, action) => {
    const win = BrowserWindow.fromWebContents(event.sender);
    if (!win || win.isDestroyed()) return false;
    if (action === 'minimize') win.minimize();
    if (action === 'maximize') {
      if (win.isMaximized()) win.unmaximize();
      else win.maximize();
    }
    if (action === 'close') win.close();
    if (action === 'quit') {
      quitting = true;
      app.quit();
    }
    return true;
  });
}

/* -------------------------------------------------------------- startup --- */

function createTrayAndShortcuts() {
  const refreshTray = buildTray();
  const registered = globalShortcut.register(TOGGLE_SHORTCUT, toggleOrb);
  if (!registered) {
    console.warn(`Orion: ${TOGGLE_SHORTCUT} is already taken by another application.`);
  }
  return refreshTray;
}

function wireOrbLifecycle() {
  orbWindow.on('moved', rememberOrbPosition);

  orbWindow.on('blur', () => {
    if (isExpanded) collapseOrb();
  });

  // Closing the floating interface parks it in the tray; the app keeps running
  // so the shortcut and the tray can bring it back.
  orbWindow.on('close', (event) => {
    if (quitting) return;
    event.preventDefault();
    orbWindow.hide();
    settings.set({ orbVisible: false });
  });
}

async function bootstrap() {
  settings = new Settings();
  backend = new Backend();
  link = new OrionLink({
    url: COMMAND_URL,
    historyFile: path.join(app.getPath('userData'), 'history.json'),
    onStatus: (status) => broadcast({ type: 'link', link: status }),
    onMessage: (message) => broadcast({ type: 'message', message }),
    onEvent: (event) => broadcast({ type: 'engine', event }),
  });

  const orbBounds = windows.normaliseOrbBounds(settings.get('orbPosition'));
  orbWindow = windows.createOrbWindow({
    bounds: orbBounds,
    reduceMotion: settings.get('reduceMotion'),
  });
  wireOrbLifecycle();

  const refreshTray = createTrayAndShortcuts();
  registerIpc(refreshTray);

  orbWindow.once('ready-to-show', () => {
    if (settings.get('orbVisible') !== false && !process.argv.includes('--hidden')) {
      orbWindow.showInactive();
    }
  });

  link.connect();

  if (settings.get('startBackendOnLaunch')) {
    backend
      .start()
      .then((result) => {
        if (result.ok) {
          backendStartedByUs = true;
          if (result.alreadyRunning) backendStartedByUs = false;
          link.connect();
        }
        pushSnapshot();
      })
      .catch(() => pushSnapshot());
  }

  syncLoginItem(settings.get('startAtLogin'));

  if (SMOKE_TEST) {
    runSmokeTest().catch((error) => {
      console.error('smoke test failed:', error);
      app.exit(1);
    });
  }
}

/* ----------------------------------------------------------- smoke test --- */

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function waitUntil(predicate, timeout = 10000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (predicate()) return true;
    await delay(100);
  }
  return false;
}

async function runSmokeTest() {
  const results = {};

  results.orbWindowCreated = Boolean(orbWindow && !orbWindow.isDestroyed());
  results.orbTransparent = orbWindow.isDestroyed() ? false : orbWindow.getBackgroundColor();
  await waitUntil(() => !orbWindow.webContents.isLoading(), 15000);
  await delay(900);

  results.collapsedBounds = orbWindow.getBounds();
  results.visible = orbWindow.isVisible();

  results.dom = await orbWindow.webContents.executeJavaScript(`(() => {
    const html = getComputedStyle(document.documentElement);
    const body = getComputedStyle(document.body);
    const orb = document.querySelector('[data-orb]');
    return {
      htmlBackground: html.backgroundColor,
      bodyBackground: body.backgroundColor,
      hasOrb: Boolean(orb),
      hasChatPanel: Boolean(document.querySelector('[data-chat-panel]')),
      bridge: typeof window.orion === 'object',
    };
  })()`);

  const expanded = await expandOrb();
  await delay(700);
  results.expanded = expanded;
  results.expandedBounds = orbWindow.getBounds();
  results.expandedView = await orbWindow.webContents.executeJavaScript(
    `document.documentElement.getAttribute('data-view') || null`,
  );
  results.linkState = link.state;

  await collapseOrb();
  await delay(500);
  results.collapsedAgain = orbWindow.getBounds();

  const appWin = ensureAppWindow('console');
  await waitUntil(() => !appWin.webContents.isLoading(), 15000);
  await delay(900);
  results.appBounds = appWin.getBounds();
  results.appDom = await appWin.webContents.executeJavaScript(`(() => ({
    title: document.title,
    view: document.querySelector('[data-view-name]') ? document.querySelector('[data-view-name]').textContent : null,
    bridge: typeof window.orion === 'object',
    onboardingVisible: Boolean(document.querySelector('[data-onboarding]')),
  }))()`);

  console.log('SMOKE ' + JSON.stringify(results, null, 2));
  app.exit(0);
}

/* ------------------------------------------------------------ app events --- */

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    showOrb();
    if (appWindow && !appWindow.isDestroyed()) {
      if (appWindow.isMinimized()) appWindow.restore();
      appWindow.show();
      appWindow.focus();
    }
  });

  app.whenReady().then(async () => {
    // Linux will occasionally create a window before the compositor is ready,
    // which loses the alpha channel; the short delay is the documented fix.
    if (process.platform === 'linux') await delay(120);
    await bootstrap();
  });

  app.on('activate', () => {
    showOrb();
  });

  app.on('window-all-closed', () => {
    if (process.platform !== 'darwin' && quitting) app.quit();
  });

  app.on('before-quit', () => {
    quitting = true;
    if (positionTimer) clearTimeout(positionTimer);
    if (link) link.stop();
    if (backend && backendStartedByUs) backend.stop();
    if (settings) settings.flush();
  });

  app.on('will-quit', () => {
    globalShortcut.unregisterAll();
  });
}

process.on('uncaughtException', (error) => {
  console.error('Orion: unhandled error in the main process.', error);
  if (app.isReady() && !SMOKE_TEST) {
    dialog.showErrorBox('Orion', `An unexpected error stopped part of the application.\n\n${error.message}`);
  }
});
