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
  expand: () => ipcRenderer.invoke('orb:expand'),
  collapse: () => ipcRenderer.invoke('orb:collapse'),
  dragStart: () => ipcRenderer.invoke('orb:drag-start'),
  dragEnd: () => ipcRenderer.invoke('orb:drag-end'),
  hide: () => ipcRenderer.invoke('orb:hide'),
  openApp: (pane) => ipcRenderer.invoke('app:open', pane),
  sendCommand: (text) => ipcRenderer.invoke('orion:command', text),
  selectPersona: (id) => ipcRenderer.invoke('orion:persona', id),
  approve: (id, allow) => ipcRenderer.invoke('orion:approve', id, allow),
  cancel: () => ipcRenderer.invoke('orion:cancel'),
  startServices: () => ipcRenderer.invoke('backend:start'),
  retryLink: () => ipcRenderer.invoke('link:retry'),
  onPush: (handler) => subscribe('orion:push', handler),
});
