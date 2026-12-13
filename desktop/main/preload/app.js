'use strict';

const { contextBridge, ipcRenderer } = require('electron');

function subscribe(channel, handler) {
  const listener = (_event, payload) => handler(payload);
  ipcRenderer.on(channel, listener);
  return () => ipcRenderer.removeListener(channel, listener);
}

contextBridge.exposeInMainWorld('orion', {
  platform: process.platform,
  getState: () => ipcRenderer.invoke('orion:state'),
  setState: (patch) => ipcRenderer.invoke('orion:set-state', patch),
  sendCommand: (text) => ipcRenderer.invoke('orion:command', text),
  selectPersona: (id) => ipcRenderer.invoke('orion:persona', id),
  clearHistory: () => ipcRenderer.invoke('orion:clear-history'),
  approve: (id, allow) => ipcRenderer.invoke('orion:approve', id, allow),
  cancel: () => ipcRenderer.invoke('orion:cancel'),
  engine: (type, payload) => ipcRenderer.invoke('orion:engine', type, payload),
  backendStatus: () => ipcRenderer.invoke('backend:status'),
  startServices: () => ipcRenderer.invoke('backend:start'),
  stopServices: () => ipcRenderer.invoke('backend:stop'),
  retryLink: () => ipcRenderer.invoke('link:retry'),
  finishOnboarding: (options) => ipcRenderer.invoke('onboarding:finish', options),
  replayOnboarding: () => ipcRenderer.invoke('onboarding:replay'),
  showOrb: () => ipcRenderer.invoke('orb:show'),
  appReady: () => ipcRenderer.invoke('app:ready'),
  info: () => ipcRenderer.invoke('app:info'),
  windowControl: (action) => ipcRenderer.invoke('window:control', action),
  setLoginItem: (enabled) => ipcRenderer.invoke('app:login-item', enabled),
  onPush: (handler) => subscribe('orion:push', handler),
});
