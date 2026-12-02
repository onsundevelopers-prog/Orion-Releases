'use strict';

/*
 * Floating interface renderer.
 *
 * The orb is a small WebGL sphere drawn on a fully transparent canvas, so the
 * window has no fill of its own. Everything the chat shows comes from the main
 * process, which owns the single connection to the local Orion service; there
 * are no canned replies anywhere in this file.
 */

const bridge = window.orion;
const canvas = document.getElementById('orbCanvas');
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

// The orb keeps one Siri-like palette. State is carried by how much colour
// survives and how fast the plasma moves, not by swapping to a different hue.
const SATURATION = {
  online: 1,
  connecting: 0.55,
  thinking: 1,
  offline: 0.12,
};

const state = {
  view: 'orb',
  link: 'offline',
  tone: 'online',
  pending: false,
  messages: [],
  backendRunning: false,
  reduceMotion: new URLSearchParams(location.search).get('reduceMotion') === '1',
};

/* ------------------------------------------------------------- WebGL --- */

const VERTEX_SOURCE = `
attribute vec2 aPos;
varying vec2 vUv;
void main() {
  vUv = aPos;
  gl_Position = vec4(aPos, 0.0, 1.0);
}
`;

const FRAGMENT_SOURCE = `
precision highp float;
uniform vec2 uRes;
uniform float uTime;
uniform float uEnergy;
uniform float uSat;
varying vec2 vUv;

// Value noise and fbm. Cheap at this size, and it keeps the surface reading as
// moving plasma instead of a couple of spinning gradients.
float hash(vec2 p) {
  return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123);
}

float vnoise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  float a = hash(i);
  float b = hash(i + vec2(1.0, 0.0));
  float c = hash(i + vec2(0.0, 1.0));
  float d = hash(i + vec2(1.0, 1.0));
  return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
}

float fbm(vec2 p) {
  float v = 0.0;
  float amp = 0.5;
  for (int i = 0; i < 4; i++) {
    v += amp * vnoise(p);
    p = vec2(p.x * 2.02 + 11.3, p.y * 2.02 + 7.7);
    amp *= 0.5;
  }
  return v;
}

// Neighbouring stops differ by only a little hue, so no pair of them can blend
// through mud (orange straight into blue lerps to brown).
vec3 palette(float h) {
  float t = fract(h);
  if (t < 0.20) return mix(vec3(0.11, 0.49, 1.00), vec3(0.54, 0.36, 1.00), t / 0.20);
  if (t < 0.40) return mix(vec3(0.54, 0.36, 1.00), vec3(1.00, 0.24, 0.55), (t - 0.20) / 0.20);
  if (t < 0.58) return mix(vec3(1.00, 0.24, 0.55), vec3(1.00, 0.48, 0.66), (t - 0.40) / 0.18);
  if (t < 0.72) return mix(vec3(1.00, 0.48, 0.66), vec3(1.00, 0.63, 0.17), (t - 0.58) / 0.14);
  if (t < 0.86) return mix(vec3(1.00, 0.63, 0.17), vec3(1.00, 0.37, 0.66), (t - 0.72) / 0.14);
  return mix(vec3(1.00, 0.37, 0.66), vec3(0.11, 0.49, 1.00), (t - 0.86) / 0.14);
}

void main() {
  vec2 p = vUv;
  float r = length(p);
  float edge = 4.0 / min(uRes.x, uRes.y);

  float R = 0.64;
  float sphere = 1.0 - smoothstep(R - edge, R + edge, r);

  // The bloom lives strictly outside the ball and dies by 0.95, so the window
  // edge never cuts it and it never washes the sphere itself.
  float bloom = smoothstep(R - 0.02, R + 0.05, r) * (1.0 - smoothstep(R + 0.06, 0.95, r)) * 0.42;

  if (sphere <= 0.001 && bloom <= 0.002) {
    gl_FragColor = vec4(0.0);
    return;
  }

  vec2 q = p / R;
  float z = sqrt(max(0.0, 1.0 - dot(q, q)));
  float ang = atan(q.y, q.x);
  float spin = uTime * (0.5 + 0.7 * uEnergy);
  float qr = length(q);

  float domain = fbm(q * 0.85 + vec2(spin * 0.12, -spin * 0.1));
  float warp = fbm(q * 1.6 + vec2(spin * 0.3, -spin * 0.22));
  float ribbons = sin(ang * 2.0 + (1.0 - z) * 2.6 + warp * 3.6 - uTime);
  // The angular band fades out at the centre, where its arms would meet at a
  // point and read as a drawn star rather than plasma.
  float mask = smoothstep(0.02, 0.44, qr);
  float flow = fbm(q * 2.1 + vec2(ribbons * 0.28, -ribbons * 0.22));

  float hue = 0.37
    + (flow - 0.5) * 0.8
    + (domain - 0.5) * 0.55
    + ribbons * 0.10 * mask
    + q.x * 0.10
    + uTime * 0.015;
  vec3 base = palette(hue);

  vec3 n = vec3(q, z);
  vec3 light = normalize(vec3(-0.42, 0.60, 0.68));
  vec3 halfDir = normalize(light + vec3(0.0, 0.0, 1.0));
  float diffuse = clamp(dot(n, light), 0.0, 1.0);
  float spec = pow(clamp(dot(n, halfDir), 0.0, 1.0), 26.0);
  float fres = pow(clamp(1.0 - z, 0.0, 1.0), 2.2);

  vec3 color = base * (0.42 + 0.9 * diffuse) + spec * 0.4 + base * fres * 0.55;

  // Offline drains the colour rather than swapping palette, so the state stays
  // readable while the sphere keeps its shape.
  float luma = dot(color, vec3(0.3, 0.59, 0.11));
  color = mix(vec3(luma), color, uSat);
  float baseLuma = dot(base, vec3(0.3, 0.59, 0.11));
  vec3 bloomColor = mix(vec3(baseLuma), base, uSat);

  float bodyAlpha = sphere * (0.82 + 0.18 * fres);
  float alpha = min(1.0, bodyAlpha + bloom);
  vec3 premultiplied = color * bodyAlpha + bloomColor * bloom * 0.9;

  gl_FragColor = vec4(premultiplied, alpha);
}
`;

let gl = null;
let program = null;
let uniforms = {};
let startTime = performance.now();

function compile(glContext, type, source) {
  const shader = glContext.createShader(type);
  glContext.shaderSource(shader, source);
  glContext.compileShader(shader);
  if (!glContext.getShaderParameter(shader, glContext.COMPILE_STATUS)) {
    const log = glContext.getShaderInfoLog(shader);
    glContext.deleteShader(shader);
    throw new Error(log || 'shader failed to compile');
  }
  return shader;
}

function initGl() {
  const glContext = canvas.getContext('webgl', {
    alpha: true,
    premultipliedAlpha: true,
    antialias: true,
    depth: false,
    stencil: false,
    preserveDrawingBuffer: false,
  });
  if (!glContext) return false;

  try {
    const vertex = compile(glContext, glContext.VERTEX_SHADER, VERTEX_SOURCE);
    const fragment = compile(glContext, glContext.FRAGMENT_SHADER, FRAGMENT_SOURCE);
    const shaderProgram = glContext.createProgram();
    glContext.attachShader(shaderProgram, vertex);
    glContext.attachShader(shaderProgram, fragment);
    glContext.linkProgram(shaderProgram);
    if (!glContext.getProgramParameter(shaderProgram, glContext.LINK_STATUS)) {
      throw new Error(glContext.getProgramInfoLog(shaderProgram) || 'program failed to link');
    }
    glContext.useProgram(shaderProgram);

    const buffer = glContext.createBuffer();
    glContext.bindBuffer(glContext.ARRAY_BUFFER, buffer);
    glContext.bufferData(
      glContext.ARRAY_BUFFER,
      new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]),
      glContext.STATIC_DRAW,
    );
    const position = glContext.getAttribLocation(shaderProgram, 'aPos');
    glContext.enableVertexAttribArray(position);
    glContext.vertexAttribPointer(position, 2, glContext.FLOAT, false, 0, 0);

    uniforms = {
      res: glContext.getUniformLocation(shaderProgram, 'uRes'),
      time: glContext.getUniformLocation(shaderProgram, 'uTime'),
      energy: glContext.getUniformLocation(shaderProgram, 'uEnergy'),
      sat: glContext.getUniformLocation(shaderProgram, 'uSat'),
    };

    glContext.enable(glContext.BLEND);
    glContext.blendFunc(glContext.ONE, glContext.ONE_MINUS_SRC_ALPHA);
    glContext.clearColor(0, 0, 0, 0);

    gl = glContext;
    program = shaderProgram;
    return true;
  } catch (error) {
    console.error('Orion: the orb could not start WebGL.', error.message);
    return false;
  }
}

function resize() {
  if (!gl) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2.5);
  const width = Math.max(1, Math.round(canvas.clientWidth * dpr));
  const height = Math.max(1, Math.round(canvas.clientHeight * dpr));
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  gl.viewport(0, 0, canvas.width, canvas.height);
}

let currentSat = SATURATION.online;

function frame(now) {
  if (!gl) return;
  resize();
  const seconds = (now - startTime) / 1000;

  const target = SATURATION[state.tone] ?? SATURATION.online;
  currentSat += (target - currentSat) * 0.06;

  const motion = state.reduceMotion ? 0 : 1;
  const idle = Math.sin(seconds * 1.05) * 0.06 + 0.08;
  const active = state.tone === 'thinking' ? 0.42 + Math.sin(seconds * 5.2) * 0.16 : idle;

  gl.clear(gl.COLOR_BUFFER_BIT);
  gl.useProgram(program);
  gl.uniform2f(uniforms.res, canvas.width, canvas.height);
  gl.uniform1f(uniforms.time, seconds * motion);
  gl.uniform1f(uniforms.energy, active);
  gl.uniform1f(uniforms.sat, currentSat);
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

  requestAnimationFrame(frame);
}

if (initGl()) {
  requestAnimationFrame(frame);
  window.addEventListener('resize', resize);
} else {
  stage.classList.add('no-webgl');
}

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
      recomputeTone();
      pushMessage(payload.message);
      break;
    case 'layout':
      setView(payload.mode === 'chat' ? 'chat' : 'orb');
      break;
    case 'motion':
      state.reduceMotion = Boolean(payload.reduceMotion);
      break;
    default:
      break;
  }
});

(async () => {
  const snapshot = await bridge.getState();
  applySnapshot(snapshot);
  if (state.link === 'online') startTime = performance.now();
  applyStatus();
  autosize();
})();
