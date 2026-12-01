'use strict';

const fs = require('node:fs');
const path = require('node:path');
const WebSocket = require('ws');

const MAX_HISTORY = 400;

/**
 * Single connection to the Orion command-and-control server.
 *
 * The connection lives in the main process on purpose: the floating chat and
 * the full application are two views of one conversation, so a message typed in
 * the orb must show up in the app's console and survive a window being closed.
 */
class OrionLink {
  constructor({ url, historyFile, onStatus, onMessage, onEvent }) {
    this.url = url;
    this.historyFile = historyFile;
    this.onStatus = onStatus || (() => {});
    this.onMessage = onMessage || (() => {});
    this.onEvent = onEvent || (() => {});
    this.history = [];
    this.socket = null;
    this.state = 'idle';
    this.persona = 'alfred';
    this.retryDelay = 1000;
    this.retryTimer = null;
    this.saveTimer = null;
    this.pending = null;
    this.stopped = false;
    this.loadHistory();
  }

  loadHistory() {
    try {
      const parsed = JSON.parse(fs.readFileSync(this.historyFile, 'utf8'));
      if (Array.isArray(parsed)) this.history = parsed.slice(-MAX_HISTORY);
    } catch {
      this.history = [];
    }
  }

  saveHistory() {
    if (this.saveTimer) clearTimeout(this.saveTimer);
    this.saveTimer = setTimeout(() => this.flushHistory(), 400);
  }

  /** Write the transcript now. Called on every quit path so nothing is lost. */
  flushHistory() {
    if (this.saveTimer) {
      clearTimeout(this.saveTimer);
      this.saveTimer = null;
    }
    try {
      fs.mkdirSync(path.dirname(this.historyFile), { recursive: true });
      const temp = `${this.historyFile}.tmp`;
      fs.writeFileSync(temp, JSON.stringify(this.history.slice(-MAX_HISTORY)), 'utf8');
      fs.renameSync(temp, this.historyFile);
    } catch (error) {
      console.error('Orion: could not save conversation history.', error.message);
    }
  }

  setStatus(state, detail) {
    this.state = state;
    this.onStatus({ state, detail: detail || null, persona: this.persona });
  }

  connect() {
    this.stopped = false;
    this.clearRetry();
    if (this.socket && (this.socket.readyState === WebSocket.OPEN || this.socket.readyState === WebSocket.CONNECTING)) {
      return;
    }

    this.setStatus('connecting');
    let socket;
    try {
      socket = new WebSocket(this.url, { handshakeTimeout: 5000 });
    } catch (error) {
      this.setStatus('offline', error.message);
      this.scheduleRetry();
      return;
    }
    this.socket = socket;

    socket.on('open', () => {
      this.retryDelay = 1000;
      this.setStatus('online');
      this.raw({ type: 'hud_register' });
    });

    socket.on('message', (data) => this.handleRaw(data));

    socket.on('close', () => {
      this.socket = null;
      this.pending = null;
      this.setStatus('offline');
      this.scheduleRetry();
    });

    socket.on('error', (error) => {
      this.setStatus('offline', error.message);
      // 'close' follows and owns the reconnect.
    });
  }

  scheduleRetry() {
    if (this.stopped || this.retryTimer) return;
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null;
      this.connect();
    }, this.retryDelay);
    this.retryDelay = Math.min(Math.round(this.retryDelay * 1.6), 10000);
  }

  clearRetry() {
    if (this.retryTimer) {
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
    }
  }

  stop() {
    this.stopped = true;
    this.flushHistory();
    this.clearRetry();
    if (this.socket) {
      try {
        this.socket.close();
      } catch {
        /* closing anyway */
      }
      this.socket = null;
    }
    this.setStatus('offline');
  }

  raw(payload) {
    if (!this.socket || this.socket.readyState !== WebSocket.OPEN) return false;
    try {
      this.socket.send(JSON.stringify(payload));
      return true;
    } catch {
      return false;
    }
  }

  handleRaw(data) {
    let message;
    try {
      message = JSON.parse(data.toString());
    } catch {
      return;
    }
    if (!message || typeof message !== 'object') return;
    this.handleMessage(message);
  }

  handleMessage(message) {
    switch (message.type) {
      case 'feed': {
        const speaker = String(message.speaker || message.persona || 'ORION');
        const text = typeof message.text === 'string' ? message.text : '';
        if (!text.trim()) return;
        const role = speaker.toUpperCase() === 'USER' ? 'user' : 'assistant';
        this.push({ role, speaker, text });
        this.pending = null;
        break;
      }
      case 'persona':
        this.persona = String(message.id || this.persona);
        this.onStatus({ state: this.state, detail: null, persona: this.persona });
        break;
      case 'tts_status':
        this.onEvent({ kind: 'voice', payload: message });
        break;
      case 'modbus_telemetry':
        this.onEvent({ kind: 'telemetry', payload: message });
        break;
      default:
        this.onEvent({ kind: 'raw', payload: message });
        break;
    }
  }

  push(entry) {
    const record = {
      id: `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`,
      at: Date.now(),
      ...entry,
    };
    this.history.push(record);
    if (this.history.length > MAX_HISTORY) this.history = this.history.slice(-MAX_HISTORY);
    this.saveHistory();
    this.onMessage(record);
    return record;
  }

  sendCommand(text) {
    const command = String(text || '').trim();
    if (!command) return { ok: false, reason: 'empty' };
    if (this.state !== 'online') {
      return { ok: false, reason: 'offline', message: 'Orion is not connected to its local service yet.' };
    }
    const sent = this.raw({ type: 'command', text: command });
    if (!sent) return { ok: false, reason: 'offline', message: 'The connection dropped before the command was sent.' };
    this.pending = { text: command, at: Date.now() };
    return { ok: true };
  }

  selectPersona(id) {
    if (!id) return false;
    return this.raw({ type: 'persona', id: String(id) });
  }

  clearHistory() {
    this.history = [];
    this.pending = null;
    this.flushHistory();
    return this.history;
  }
}

module.exports = { OrionLink };
