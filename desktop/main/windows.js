'use strict';

const path = require('node:path');
const { BrowserWindow, screen } = require('electron');

// The collapsed floating window is exactly the orb. Nothing else is drawn, so
// there is no panel, border or background of any kind around it.
const ORB_SIZE = { width: 112, height: 112 };
const CHAT_SIZE = { width: 392, height: 560 };
const MARGIN = 24;
const NETWORK_MARGIN = 18;

function preload(name) {
  return path.join(__dirname, 'preload', `${name}.js`);
}

function renderer(...segments) {
  return path.join(__dirname, '..', 'renderer', ...segments);
}

function clampToWorkArea(bounds) {
  const area = screen.getDisplayNearestPoint({
    x: Math.round(bounds.x + bounds.width / 2),
    y: Math.round(bounds.y + bounds.height / 2),
  }).workArea;

  const x = Math.min(
    Math.max(bounds.x, area.x + NETWORK_MARGIN),
    area.x + area.width - bounds.width - NETWORK_MARGIN,
  );
  const y = Math.min(
    Math.max(bounds.y, area.y + NETWORK_MARGIN),
    area.y + area.height - bounds.height - NETWORK_MARGIN,
  );
  return { ...bounds, x, y };
}

function defaultOrbBounds() {
  const { workArea } = screen.getPrimaryDisplay();
  return {
    width: ORB_SIZE.width,
    height: ORB_SIZE.height,
    x: workArea.x + workArea.width - ORB_SIZE.width - MARGIN,
    y: workArea.y + workArea.height - ORB_SIZE.height - MARGIN,
  };
}

function normaliseOrbBounds(saved) {
  if (!saved || typeof saved.x !== 'number' || typeof saved.y !== 'number') {
    return defaultOrbBounds();
  }
  return clampToWorkArea({
    x: Math.round(saved.x),
    y: Math.round(saved.y),
    width: ORB_SIZE.width,
    height: ORB_SIZE.height,
  });
}

/**
 * The floating window.
 *
 * True OS-level transparency: `transparent` + `frame: false` + an explicit
 * fully transparent background colour, with window shadows and rounded-corner
 * masking switched off so the platform never paints a rectangle of its own
 * behind the page. The page itself sets `background: transparent`, so whatever
 * is on the desktop shows through around the orb.
 */
function createOrbWindow({ bounds, reduceMotion }) {
  const win = new BrowserWindow({
    ...normaliseOrbBounds(bounds),
    title: 'Orion',
    show: false,
    transparent: true,
    frame: false,
    hasShadow: false,
    roundedCorners: false,
    backgroundColor: '#00000000',
    resizable: false,
    movable: true,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    acceptFirstMouse: true,
    useContentSize: true,
    webPreferences: {
      preload: preload('orb'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: true,
      backgroundThrottling: false,
    },
  });

  win.setBackgroundColor('#00000000');
  win.setAlwaysOnTop(true, 'floating');
  win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  win.setFullScreenable(false);
  win.setWindowButtonVisibility?.(false);

  win.loadFile(renderer('orb', 'index.html'), {
    query: { reduceMotion: reduceMotion ? '1' : '0' },
  });

  return win;
}

function createAppWindow({ reduceMotion }) {
  const isMac = process.platform === 'darwin';
  const isWindows = process.platform === 'win32';

  const win = new BrowserWindow({
    width: 1180,
    height: 780,
    minWidth: 940,
    minHeight: 620,
    show: false,
    title: 'Orion',
    backgroundColor: '#0a0d12',
    // Native window controls, drawn over our own header: the window stays a
    // first-class citizen of the OS while the chrome matches the app.
    ...(isMac
      ? { titleBarStyle: 'hiddenInset', trafficLightPosition: { x: 18, y: 18 } }
      : isWindows
        ? { titleBarStyle: 'hidden', titleBarOverlay: { color: '#0a0d12', symbolColor: '#cfe2ee', height: 46 } }
        : {}),
    webPreferences: {
      preload: preload('app'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: true,
    },
  });

  win.setMenuBarVisibility(false);
  win.loadFile(renderer('app', 'index.html'), {
    query: { reduceMotion: reduceMotion ? '1' : '0' },
  });

  return win;
}

const easeOutCubic = (t) => 1 - Math.pow(1 - t, 3);

/**
 * Resize a window along an eased curve. Transparent windows have no native
 * animation, so a short frame loop is what makes the orb feel like it unfolds
 * instead of snapping.
 */
function animateBounds(win, target, { duration = 190 } = {}) {
  return new Promise((resolve) => {
    if (!win || win.isDestroyed()) {
      resolve();
      return;
    }
    const start = win.getBounds();
    const startedAt = Date.now();

    const step = () => {
      if (!win || win.isDestroyed()) {
        resolve();
        return;
      }
      const progress = Math.min(1, (Date.now() - startedAt) / duration);
      const eased = easeOutCubic(progress);
      win.setBounds(
        {
          x: Math.round(start.x + (target.x - start.x) * eased),
          y: Math.round(start.y + (target.y - start.y) * eased),
          width: Math.round(start.width + (target.width - start.width) * eased),
          height: Math.round(start.height + (target.height - start.height) * eased),
        },
        false,
      );
      if (progress < 1) {
        setTimeout(step, 14);
      } else {
        resolve();
      }
    };

    step();
  });
}

/** Grow up and to the left, keeping the orb's screen position fixed. */
function expandedBounds(win) {
  const current = win.getBounds();
  const target = clampToWorkArea({
    x: current.x + current.width - CHAT_SIZE.width,
    y: current.y + current.height - CHAT_SIZE.height,
    width: CHAT_SIZE.width,
    height: CHAT_SIZE.height,
  });
  return target;
}

/** Shrink back to the orb, again keeping the bottom-right corner fixed. */
function collapsedBounds(win) {
  const current = win.getBounds();
  return clampToWorkArea({
    x: current.x + current.width - ORB_SIZE.width,
    y: current.y + current.height - ORB_SIZE.height,
    width: ORB_SIZE.width,
    height: ORB_SIZE.height,
  });
}

function orbAnchor(win) {
  const bounds = win.getBounds();
  return { x: bounds.x + bounds.width - ORB_SIZE.width, y: bounds.y + bounds.height - ORB_SIZE.height };
}

module.exports = {
  ORB_SIZE,
  CHAT_SIZE,
  createOrbWindow,
  createAppWindow,
  animateBounds,
  expandedBounds,
  collapsedBounds,
  normaliseOrbBounds,
  orbAnchor,
  clampToWorkArea,
};
