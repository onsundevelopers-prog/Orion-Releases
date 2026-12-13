'use strict';

/*
 * Floating interface renderer.
 *
 * The orb is the same mark the HawkWire site draws: an ink disc with a
 * four-point paper star, and grain that thickens toward the rim. It is inline
 * SVG on a fully transparent canvas, so the window has no fill of its own.
 * Everything the chat shows comes from the main process, which owns the single
 * connection to the local Orion service; there are no canned replies here.
 */

const bridge = window.orion;
const stage = document.querySelector('[data-orb]');
const panel = document.querySelector('[data-chat-panel]');
const messagesEl = document.getElementById('messages');
const noticeEl = document.getElementById('notice');
const composer = document.getElementById('composer');
const input = document.getElementById('input');
const sendButton = document.getElementById('send');
const statusDot = document.getElementById('statusDot');
const statusLabel = document.getElementById('statusLabel');
const orbButton = document.getElementById('orbButton');
const collapseButton = document.getElementById('collapse');
const openAppButton = document.getElementById('openApp');

const state = {
  view: 'orb',
  link: 'offline',
  tone: 'online',
  pending: false,
  messages: [],
  stream: '',
  backendRunning: false,
  reduceMotion:
    new URLSearchParams(location.search).get('reduceMotion') === '1' ||
    (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches),
};

/* ------------------------------------------------------------ motion --- */

// The mark's motion is CSS in orb.css: a slow turn on the grain and a slow
// breath on the disc. Both stop when the user prefers reduced motion, whether
// the system says so or the main process pushed it to us.
function applyMotion() {
  stage.classList.toggle('reduce-motion', state.reduceMotion);
}

applyMotion();

/* -------------------------------------------------------------- state --- */

function applyStatus() {
  const effective = state.tone;
  stage.dataset.state = effective;
  statusDot.dataset.state = state.link;
  statusLabel.textContent =
    state.link === 'online'
      ? state.pending
        ? 'Thinking'
        : 'Ready'
      : state.link === 'connecting'
        ? 'Connecting'
        : 'Offline';
  panel.setAttribute('aria-hidden', state.view === 'chat' ? 'false' : 'true');
}

function recomputeTone() {
  if (state.link === 'offline') state.tone = 'offline';
  else if (state.link === 'connecting') state.tone = 'connecting';
  else if (state.pending) state.tone = 'thinking';
  else state.tone = 'online';
  applyStatus();
  renderComposerState();
}

function setView(view) {
  state.view = view;
  document.documentElement.setAttribute('data-view', view);
  applyStatus();
  if (view === 'chat') {
    renderMessages();
    requestAnimationFrame(() => {
      scrollToEnd();
      input.focus();
    });
  }
}

function scrollToEnd() {
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

/* ----------------------------------------------------------- messages --- */

function messageNode(message) {
  const wrap = document.createElement('div');
  wrap.className = 'msg';
  wrap.dataset.role = message.role === 'user' ? 'user' : 'assistant';
  wrap.dataset.id = message.id || '';

  const speaker = document.createElement('div');
  speaker.className = 'msg-speaker';
  const label = message.role === 'user' ? 'You' : String(message.speaker || 'Orion');
  speaker.textContent = label;

  const text = document.createElement('div');
  text.className = 'msg-text';
  text.textContent = message.text;

  wrap.append(speaker, text);
  return wrap;
}

function renderMessages() {
  messagesEl.replaceChildren();

  if (state.messages.length === 0) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    const title = document.createElement('strong');
    title.textContent = state.link === 'online' ? 'Orion is listening' : 'Orion is not running yet';
    const body = document.createElement('span');
    body.textContent =
      state.link === 'online'
        ? 'Ask about the grid, switch personas, or request a fault simulation.'
        : 'Start the local services, then ask Orion anything.';
    empty.append(title, body);
    messagesEl.append(empty);
  } else {
    const fragment = document.createDocumentFragment();
    for (const message of state.messages) fragment.append(messageNode(message));
    messagesEl.append(fragment);
  }

  if (state.pending) {
    const thinking = document.createElement('div');
    thinking.className = 'thinking';
    thinking.append(document.createElement('i'), document.createElement('i'), document.createElement('i'));
    const label = document.createElement('span');
    label.textContent = 'Orion is thinking';
    thinking.append(label);
    messagesEl.append(thinking);
  }

  scrollToEnd();
}

function pushMessage(message) {
  if (!message || !message.text) return;
  if (message.id && state.messages.some((existing) => existing.id === message.id)) return;
  state.messages.push(message);
  if (state.view !== 'chat') return;
  const empty = messagesEl.querySelector('.empty');
  if (empty) empty.remove();
  const thinking = messagesEl.querySelector('.thinking');
  const node = messageNode(message);
  if (thinking) messagesEl.insertBefore(node, thinking);
  else messagesEl.append(node);
  scrollToEnd();
}

/* ------------------------------------------------------------- notice --- */

function showNotice(text, tone = 'error', actionLabel = null, action = null) {
  noticeEl.replaceChildren();
  noticeEl.dataset.tone = tone;
  noticeEl.hidden = false;

  const label = document.createElement('span');
  label.textContent = text;
  noticeEl.append(label);

  if (actionLabel && action) {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = actionLabel;
    button.addEventListener('click', action);
    noticeEl.append(button);
  }
}

function hideNotice() {
  noticeEl.hidden = true;
  noticeEl.replaceChildren();
}

/* ------------------------------------------------------------ streaming --- */

function clearStreaming() {
  const node = document.getElementById('streamMsg');
  if (node) node.remove();
}

function renderStreaming(text) {
  let node = document.getElementById('streamMsg');
  if (!node) {
    node = document.createElement('div');
    node.id = 'streamMsg';
    node.className = 'msg';
    node.dataset.role = 'assistant';
    const speaker = document.createElement('div');
    speaker.className = 'msg-speaker';
    speaker.textContent = 'Orion';
    const body = document.createElement('div');
    body.className = 'msg-text';
    node.append(speaker, body);
    const thinking = messagesEl.querySelector('.thinking');
    if (thinking) messagesEl.insertBefore(node, thinking);
    else messagesEl.append(node);
  }
  node.querySelector('.msg-text').textContent = text;
  scrollToEnd();
}

/* ------------------------------------------------------------- approval --- */

function showApproval(request) {
  noticeEl.replaceChildren();
  noticeEl.dataset.tone = 'info';
  noticeEl.hidden = false;
  const label = document.createElement('span');
  label.textContent = `Orion wants to run ${request.tool}.`;
  const allow = document.createElement('button');
  allow.type = 'button';
  allow.textContent = 'Allow';
  allow.addEventListener('click', () => {
    bridge.approve(request.id, true);
    hideNotice();
  });
  const deny = document.createElement('button');
  deny.type = 'button';
  deny.textContent = 'Deny';
  deny.addEventListener('click', () => {
    bridge.approve(request.id, false);
    hideNotice();
  });
  noticeEl.append(label, allow, deny);
}

function renderComposerState() {
  const canSend = state.link === 'online' && !state.pending;
  sendButton.disabled = !canSend;

  if (state.link === 'offline') {
    showNotice("Orion's local service isn't answering on 127.0.0.1:8765.", 'error', 'Start services', async () => {
      hideNotice();
      const result = await bridge.startServices();
      if (!result || !result.ok) {
        showNotice(result && result.message ? result.message : 'The services could not be started.', 'error', 'Retry', () => bridge.retryLink());
      } else {
        bridge.retryLink();
        hideNotice();
      }
    });
  } else if (state.link === 'connecting') {
    showNotice('Waiting for the local service…', 'info');
  } else {
    hideNotice();
  }
}

/* -------------------------------------------------------------- wiring --- */

async function send() {
  const text = input.value.trim();
  if (!text) return;
  if (state.link !== 'online') {
    renderComposerState();
    return;
  }
  const result = await bridge.sendCommand(text);
  if (!result || !result.ok) {
    showNotice(result && result.message ? result.message : 'The message could not be sent.', 'error');
    return;
  }
  input.value = '';
  autosize();
  state.pending = true;
  recomputeTone();
  renderMessages();
}

function autosize() {
  input.style.height = 'auto';
  input.style.height = `${Math.min(input.scrollHeight, 104)}px`;
}

composer.addEventListener('submit', (event) => {
  event.preventDefault();
  send();
});

input.addEventListener('input', autosize);
input.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault();
    send();
  }
});

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && state.view === 'chat') {
    event.preventDefault();
    bridge.collapse();
    setView('orb');
  }
});

/* Orb: a click opens the chat, a small drag moves the window. */
let pointerStart = null;

orbButton.addEventListener('pointerdown', async (event) => {
  if (event.button !== 0) return;
  if (state.view === 'chat') return;
  pointerStart = { x: event.screenX, y: event.screenY };
  bridge.dragStart();
});

window.addEventListener('pointerup', (event) => {
  if (!pointerStart) return;
  const moved = Math.hypot(event.screenX - pointerStart.x, event.screenY - pointerStart.y);
  pointerStart = null;
  bridge.dragEnd();
});

orbButton.addEventListener('click', () => {
  if (state.view === 'chat') {
    bridge.collapse();
    setView('orb');
    return;
  }
  openChat();
});

async function openChat() {
  setView('chat');
  await bridge.expand();
}

collapseButton.addEventListener('click', async () => {
  setView('orb');
  await bridge.collapse();
});

openAppButton.addEventListener('click', () => {
  bridge.openApp('console');
  setView('orb');
  bridge.collapse();
});

/* ------------------------------------------------------------ startup --- */

function applySnapshot(snapshot) {
  if (!snapshot) return;
  if (Array.isArray(snapshot.history)) state.messages = snapshot.history.slice();
  if (snapshot.link) {
    state.link = snapshot.link.state || 'offline';
    state.pending = Boolean(snapshot.link.pending);
  }
  state.backendRunning = Boolean(snapshot.backendRunning);
  recomputeTone();
  if (state.view === 'chat') renderMessages();
}

bridge.onPush((payload) => {
  if (!payload || !payload.type) return;
  switch (payload.type) {
    case 'snapshot':
      applySnapshot(payload.snapshot);
      break;
    case 'link':
      state.link = payload.link.state;
      if (state.link !== 'online') state.pending = false;
      recomputeTone();
      if (state.view === 'chat') renderMessages();
      break;
    case 'message':
      state.pending = false;
      clearStreaming();
      recomputeTone();
      pushMessage(payload.message);
      break;
    case 'engine': {
      const event = payload.event || {};
      const data = event.payload || {};
      if (event.kind === 'delta') {
        state.pending = true;
        state.stream = (state.stream || '') + String(data.text || '');
        recomputeTone();
        if (state.view === 'chat') renderStreaming(state.stream);
      } else if (event.kind === 'replace' || event.kind === 'done') {
        state.pending = false;
        state.stream = '';
        clearStreaming();
        recomputeTone();
        if (state.view === 'chat') renderMessages();
      } else if (event.kind === 'approval') {
        showApproval(data);
      } else if (event.kind === 'error') {
        state.pending = false;
        recomputeTone();
        showNotice(String(data.message || 'The engine reported an error.'), 'error');
      }
      break;
    }
    case 'layout':
      setView(payload.mode === 'chat' ? 'chat' : 'orb');
      break;
    case 'motion':
      state.reduceMotion = Boolean(payload.reduceMotion);
      applyMotion();
      break;
    default:
      break;
  }
});

(async () => {
  const snapshot = await bridge.getState();
  applySnapshot(snapshot);
  applyStatus();
  autosize();
})();
