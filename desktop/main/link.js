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
    this.conversation = `conv-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
    this.engineStatus = null;
    this.approval = null;
    this.capabilities = [];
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
    this.detailMessage = detail || null;
    this.onStatus({
      state,
      detail: this.detailMessage,
      persona: this.persona,
      engine: this.engineStatus,
      approval: this.approval,
    });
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
      // The engine also accepts the legacy hud_register shape, which is what
      // older builds send. The hello upgrades this connection to streaming.
      this.raw({ type: 'hud_register' });
      this.raw({ type: 'hello', conversation: this.conversation, title: 'Orion', token: process.env.ORION_TOKEN || '' });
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
      case 'hello_ack': {
        this.conversation = String(message.conversation || this.conversation);
        this.capabilities = Array.isArray(message.capabilities) ? message.capabilities : [];
        if (message.status) this.noteStatus(message.status);
        break;
      }
      case 'status': {
        this.noteStatus(message);
        break;
      }
      case 'assistant_delta': {
        this.pending = this.pending || { at: Date.now() };
        this.onEvent({ kind: 'delta', payload: { text: String(message.text || '') } });
        break;
      }
      case 'assistant_replace': {
        this.onEvent({ kind: 'replace', payload: {} });
        break;
      }
      case 'assistant_done': {
        this.pending = null;
        this.approval = null;
        this.onEvent({ kind: 'done', payload: { cancelled: Boolean(message.cancelled), text: String(message.text || '') } });
        if (typeof message.text === 'string' && message.text.trim()) {
          this.push({ role: 'assistant', speaker: 'ORION', text: message.text });
        }
        break;
      }
      case 'tool_start':
      case 'tool_result':
      case 'handoff':
      case 'notification':
      case 'agent': {
        this.onEvent({ kind: 'tool', payload: message });
        break;
      }
      case 'approval_request': {
        this.approval = message;
        this.onEvent({ kind: 'approval', payload: message });
        break;
      }
      case 'token_required': {
        this.setStatus('offline', message.message || 'The engine needs ORION_TOKEN.');
        break;
      }
      case 'error': {
        this.pending = null;
        this.onEvent({ kind: 'error', payload: message });
        this.setStatus(this.state, message.message || 'The engine reported an error.');
        break;
      }
      case 'models': {
        this.onEvent({ kind: 'models', payload: message });
        break;
      }
      case 'memory':
      case 'tasks':
      case 'voice':
      case 'security':
      case 'config': {
        this.onEvent({ kind: message.type, payload: message });
        break;
      }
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

  noteStatus(message) {
    this.engineStatus = message;
    const activity = typeof message.activity === 'string' ? message.activity : null;
    this.onStatus({
      state: this.state,
      detail: this.detailMessage,
      persona: this.persona,
      activity,
      agent: message.agent || null,
      model: message.model || (message.active ? message.active : null),
      engine: message,
    });
  }

  approve(id, allow) {
    if (!id) return false;
    const sent = this.raw({ type: 'approve', id, allow: Boolean(allow) });
    if (sent) this.approval = null;
    return sent;
  }

  cancel() {
    return this.raw({ type: 'cancel', conversation: this.conversation });
  }

  request(type, payload) {
    return this.raw({ type, conversation: this.conversation, ...(payload || {}) });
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
    const sent = this.raw({
      type: 'command',
      text: command,
      conversation: this.conversation,
      // Only read access is granted up front. Every write and execute step
      // reaches the user as an approval request.
      permissions: ['read'],
    });
    if (!sent) return { ok: false, reason: 'offline', message: 'The connection dropped before the command was sent.' };
    this.pending = { text: command, at: Date.now() };
    this.onEvent({ kind: 'sent', payload: { text: command } });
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
