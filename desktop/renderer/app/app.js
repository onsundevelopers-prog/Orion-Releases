'use strict';

/*
 * Full application renderer.
 *
 * Conversation state, connection state and settings all come from the main
 * process, which is what makes this window and the floating orb the same
 * application rather than two. Nothing here fabricates a successful result: if
 * the local service is down, the UI says so and offers to start it.
 */

const bridge = window.orion;

const state = {
  settings: {},
  link: { state: 'offline', pending: false, persona: 'alfred' },
  history: [],
  backend: null,
  engine: null,
  stream: '',
  approval: null,
  view: 'console',
  onboardStep: 0,
  check: { state: 'idle', text: '', detail: '' },
};

const el = {
  connPill: document.getElementById('connPill'),
  connText: document.getElementById('connText'),
  navButtons: Array.from(document.querySelectorAll('.nav')),
  panes: Array.from(document.querySelectorAll('[data-pane-view]')),
  messages: document.getElementById('consoleMessages'),
  composer: document.getElementById('consoleComposer'),
  input: document.getElementById('consoleInput'),
  send: document.getElementById('consoleSend'),
  status: document.getElementById('consoleStatus'),
  clear: document.getElementById('clearHistory'),
  stop: document.getElementById('consoleStop'),
  approvalBar: document.getElementById('approvalBar'),
  approvalText: document.getElementById('approvalText'),
  approvalAllow: document.getElementById('approvalAllow'),
  approvalDeny: document.getElementById('approvalDeny'),
  chipModel: document.getElementById('chipModel'),
  chipInference: document.getElementById('chipInference'),
  chipVoice: document.getElementById('chipVoice'),
  chipMic: document.getElementById('chipMic'),
  chipSecurity: document.getElementById('chipSecurity'),
  chipSchedule: document.getElementById('chipSchedule'),
  chipAgent: document.getElementById('chipAgent'),
  modelRefresh: document.getElementById('modelRefresh'),
  modelActive: document.getElementById('modelActive'),
  modelList: document.getElementById('modelList'),
  hudFrame: document.getElementById('hudFrame'),
  hudCover: document.getElementById('hudCover'),
  hudCoverText: document.getElementById('hudCoverText'),
  hudTag: document.getElementById('hudTag'),
  hudStart: document.getElementById('hudStart'),
  hudLoad: document.getElementById('hudLoad'),
  optLogin: document.getElementById('optLogin'),
  optServices: document.getElementById('optServices'),
  optOrb: document.getElementById('optOrb'),
  optMotion: document.getElementById('optMotion'),
  factEndpoint: document.getElementById('factEndpoint'),
  factStatus: document.getElementById('factStatus'),
  factPython: document.getElementById('factPython'),
  factAppDir: document.getElementById('factAppDir'),
  factLogs: document.getElementById('factLogs'),
  svcError: document.getElementById('svcError'),
  svcRefresh: document.getElementById('svcRefresh'),
  svcStart: document.getElementById('svcStart'),
  svcStop: document.getElementById('svcStop'),
  replay: document.getElementById('replayOnboarding'),
  factVersion: document.getElementById('factVersion'),
  factPlatform: document.getElementById('factPlatform'),
  showOrb: document.getElementById('showOrb'),
  onboarding: document.querySelector('[data-onboarding]'),
  onboardBody: document.getElementById('onboardBody'),
  onboardActions: document.getElementById('onboardActions'),
  onboardProgress: document.getElementById('onboardProgress'),
};

/* -------------------------------------------------------------- status --- */

function linkLabel() {
  if (state.link.state === 'online') return state.link.pending ? 'Thinking' : 'Ready';
  if (state.link.state === 'connecting') return 'Connecting';
  return 'Offline';
}

function renderStatus() {
  el.connPill.dataset.state = state.link.state === 'online' && state.link.pending ? 'connecting' : state.link.state;
  el.connText.textContent = linkLabel();
  el.send.disabled = state.link.state !== 'online' || state.link.pending;

  el.stop.hidden = !(state.link.state === 'online' && state.link.pending);

  if (state.link.state === 'offline') {
    showConsoleStatus("Orion's engine isn't answering on 127.0.0.1:8767.", 'error', 'Start services', startServices);
  } else if (state.link.state === 'connecting') {
    showConsoleStatus('Waiting for the local service…', 'info');
  } else {
    hideConsoleStatus();
  }
}

function showConsoleStatus(text, tone, actionLabel, action) {
  el.status.hidden = false;
  el.status.dataset.tone = tone || 'error';
  el.status.replaceChildren();

  const label = document.createElement('span');
  label.textContent = text;
  el.status.append(label);

  if (actionLabel && action) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'quiet';
    button.textContent = actionLabel;
    button.addEventListener('click', action);
    el.status.append(button);
  }
}

function hideConsoleStatus() {
  el.status.hidden = true;
  el.status.replaceChildren();
}

/* ------------------------------------------------------------- console --- */

function turnNode(message) {
  const wrap = document.createElement('div');
  wrap.className = 'turn';
  wrap.dataset.role = message.role === 'user' ? 'user' : 'assistant';

  const speaker = document.createElement('div');
  speaker.className = 'turn-speaker';
  speaker.textContent = message.role === 'user' ? 'You' : String(message.speaker || 'Orion');

  const text = document.createElement('div');
  text.className = 'turn-text';
  text.textContent = message.text;

  wrap.append(speaker, text);
  return wrap;
}

function renderConversation() {
  el.messages.replaceChildren();

  if (state.history.length === 0) {
    const empty = document.createElement('div');
    empty.className = 'conversation-empty';
    const title = document.createElement('strong');
    title.textContent = state.link.state === 'online' ? 'Ask Orion anything' : 'Waiting for the local service';
    const body = document.createElement('span');
    body.textContent =
      state.link.state === 'online'
        ? 'Grid queries, persona changes and fault simulations all share this thread with the floating orb.'
        : 'Start the services and this thread will connect on its own.';
    empty.append(title, body);
    el.messages.append(empty);
    return;
  }

  const fragment = document.createDocumentFragment();
  for (const message of state.history) fragment.append(turnNode(message));
  el.messages.append(fragment);
  el.messages.scrollTop = el.messages.scrollHeight;
}

function appendTurn(message) {
  if (!message || !message.text) return;
  if (state.history.some((entry) => entry.id && entry.id === message.id)) return;
  state.history.push(message);
  if (el.messages.querySelector('.conversation-empty')) el.messages.replaceChildren();
  clearStreaming();
  el.messages.append(turnNode(message));
  el.messages.scrollTop = el.messages.scrollHeight;
}

/* ---------------------------------------------------------- live reply --- */

function streamingNode() {
  return document.getElementById('streamTurn');
}

function clearStreaming() {
  state.stream = '';
  const node = streamingNode();
  if (node) node.remove();
}

function renderStreaming() {
  let node = streamingNode();
  if (!node) {
    node = document.createElement('div');
    node.id = 'streamTurn';
    node.className = 'turn turn--stream';
    node.dataset.role = 'assistant';
    const speaker = document.createElement('div');
    speaker.className = 'turn-speaker';
    speaker.textContent = state.engine && state.engine.agent ? state.engine.agent : 'Orion';
    const text = document.createElement('div');
    text.className = 'turn-text';
    node.append(speaker, text);
    el.messages.append(node);
  }
  node.querySelector('.turn-text').textContent = state.stream;
  el.messages.scrollTop = el.messages.scrollHeight;
}

/* ---------------------------------------------------------- system strip --- */

function setChip(node, text, tone) {
  node.textContent = text;
  node.dataset.tone = tone || 'muted';
}

function renderEngine(engine) {
  if (!engine) return;
  const status = engine.status && typeof engine.status === 'object' ? engine.status : engine;
  state.engine = status;

  const model = status.model || {};
  const active = model.active_model || model.preferred_model || '';
  setChip(el.chipModel, active ? `Model ${active}` : 'Model not loaded', active ? 'ok' : 'error');
  if (el.modelActive) {
    el.modelActive.textContent = active
      ? `${active} on ${model.active_provider || 'a local server'} · ${model.local ? 'local inference' : 'cloud inference'}`
      : 'No model is answering. Start LM Studio on 127.0.0.1:1234 or Ollama on 127.0.0.1:11434.';
  }

  const inference = model.active_provider ? (model.local ? 'Local' : 'Cloud') : '—';
  setChip(el.chipInference, `Inference ${inference}`, model.active_provider ? (model.local ? 'ok' : 'warn') : 'muted');

  const voice = status.voice || {};
  setChip(el.chipVoice, voice.tts ? `Voice ${voice.tts}` : 'Voice off', voice.tts ? 'ok' : 'warn');
  setChip(el.chipMic, voice.stt ? (voice.listening ? 'Mic live' : 'Mic ready') : 'No mic', voice.stt ? 'ok' : 'warn');

  const security = status.security || {};
  setChip(el.chipSecurity, security.available ? 'PQC ready' : 'PQC unavailable', security.available ? 'ok' : 'warn');

  const scheduler = status.scheduler || {};
  setChip(el.chipSchedule, scheduler.running ? `${scheduler.count || 0} scheduled` : 'Scheduler off', scheduler.running ? 'ok' : 'warn');

  const agent = status.agent || engine.agent;
  const activity = status.activity || engine.activity;
  setChip(el.chipAgent, activity ? `${agent ? agent + ' · ' : ''}${activity}` : 'Agent idle', activity ? 'ok' : 'muted');

  renderProviders(status.providers || []);
}

function renderProviders(providers) {
  if (!el.modelList || !Array.isArray(providers)) return;
  el.modelList.replaceChildren();
  for (const provider of providers) {
    const item = document.createElement('li');
    const name = document.createElement('strong');
    name.textContent = provider.id;
    const detail = document.createElement('span');
    detail.textContent = provider.reachable
      ? `${provider.model || 'no model loaded'} · ${provider.local ? 'local' : 'cloud'} · ${provider.latency_ms || 0} ms`
      : provider.error || 'unreachable';
    detail.dataset.tone = provider.reachable ? 'ok' : 'error';
    item.append(name, detail);
    el.modelList.append(item);
  }
  if (providers.length === 0) {
    const item = document.createElement('li');
    item.textContent = 'No providers are configured.';
    el.modelList.append(item);
  }
}

/* ------------------------------------------------------------ approval --- */

function showApproval(request) {
  if (!request || !request.id) return;
  state.approval = request;
  el.approvalBar.hidden = false;
  el.approvalText.textContent = `Orion wants to run ${request.tool}. ${request.reason || ''}`;
  el.approvalAllow.focus();
}

function hideApproval() {
  state.approval = null;
  el.approvalBar.hidden = true;
  el.approvalText.textContent = '';
}

async function sendConsole() {
  const text = el.input.value.trim();
  if (!text) return;
  if (state.link.state !== 'online') {
    renderStatus();
    return;
  }
  const result = await bridge.sendCommand(text);
  if (!result || !result.ok) {
    showConsoleStatus(result && result.message ? result.message : 'The message could not be sent.', 'error');
    return;
  }
  el.input.value = '';
  autosize();
  state.link.pending = true;
  renderStatus();
}

function autosize() {
  el.input.style.height = 'auto';
  el.input.style.height = `${Math.min(el.input.scrollHeight, 140)}px`;
}

/* --------------------------------------------------------------- panes --- */

function setPane(name) {
  if (!['console', 'hud', 'settings'].includes(name)) name = 'console';
  state.view = name;

  for (const button of el.navButtons) {
    const active = button.dataset.pane === name;
    button.classList.toggle('is-active', active);
    if (active) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }

  for (const pane of el.panes) {
    pane.hidden = pane.dataset.paneView !== name;
  }

  if (name === 'hud') prepareHud();
  if (name === 'settings') refreshBackend();
}

function prepareHud() {
  const online = state.link.state === 'online';
  if (online) {
    loadHud();
    el.hudCover.hidden = true;
  } else {
    el.hudCover.hidden = false;
    el.hudCoverText.textContent =
      "The tactical display reads live telemetry from the local service, which isn't running.";
    el.hudTag.textContent = 'Paused';
  }
}

function loadHud(force) {
  if (el.hudFrame.dataset.loaded === '1') return;
  el.hudFrame.dataset.loaded = '1';
  el.hudFrame.src = el.hudFrame.dataset.src;
  el.hudTag.textContent = 'Live';
  if (!force) el.hudCover.hidden = true;
}

/* ------------------------------------------------------------ backend --- */

function setFact(node, value, tone) {
  node.textContent = value || '—';
  if (tone) node.dataset.tone = tone;
  else delete node.dataset.tone;
}

async function refreshBackend() {
  let status = null;
  try {
    status = await bridge.backendStatus();
  } catch (error) {
    setFact(el.factStatus, 'Unavailable', 'error');
    el.svcError.hidden = false;
    el.svcError.textContent = `The service status could not be read: ${error.message}`;
    return;
  }
  state.backend = status;

  setFact(el.factEndpoint, `${status.host}:${status.port}`);
  setFact(el.factStatus, status.online ? 'Online' : 'Offline', status.online ? 'ok' : 'error');
  setFact(el.factPython, status.python || 'Not found');
  setFact(el.factAppDir, status.appDir);
  setFact(el.factLogs, status.logs);

  const problems = [];
  if (status.error) problems.push(status.error);
  if (status.missing && status.missing.length) {
    problems.push(`Not found in the application folder: ${status.missing.join(', ')}.`);
  }
  if (!status.python) {
    problems.push('No Python interpreter was found. Set ORION_PYTHON or install Python 3.10+.');
  }
  el.svcError.hidden = problems.length === 0;
  el.svcError.textContent = problems.join(' ');

  el.svcStart.disabled = Boolean(status.online);
  el.svcStop.disabled = !status.running;
  return status;
}

async function startServices() {
  el.svcStart.disabled = true;
  el.svcStart.textContent = 'Starting…';
  hideConsoleStatus();
  let result = null;
  try {
    result = await bridge.startServices();
  } catch (error) {
    result = { ok: false, message: error.message };
  }
  el.svcStart.textContent = 'Start services';
  await refreshBackend();

  if (result && result.ok) {
    bridge.retryLink();
  } else {
    showConsoleStatus(
      (result && result.message) || 'The services could not be started.',
      'error',
      'Details',
      () => setPane('settings'),
    );
  }
  return result;
}

async function stopServices() {
  await bridge.stopServices();
  await refreshBackend();
  state.link.state = 'connecting';
  renderStatus();
}

/* ------------------------------------------------------------ settings --- */

function applySettings(settings) {
  state.settings = { ...state.settings, ...settings };
  el.optLogin.checked = Boolean(state.settings.startAtLogin);
  el.optServices.checked = Boolean(state.settings.startBackendOnLaunch);
  el.optOrb.checked = state.settings.orbVisible !== false;
  el.optMotion.checked = Boolean(state.settings.reduceMotion);
}

/* ---------------------------------------------------------- onboarding --- */

const CHECK_MARK = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M3.4 8.4l3 3 6.2-6.6" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const CROSS_MARK = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M4.2 4.2l7.6 7.6M11.8 4.2l-7.6 7.6" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>';

function progressFor(step) {
  el.onboardProgress.replaceChildren();
  for (let index = 0; index < 4; index += 1) {
    const bar = document.createElement('span');
    if (index <= step) bar.classList.add('is-done');
    el.onboardProgress.append(bar);
  }
}

function body(html) {
  el.onboardBody.replaceChildren();
  const wrapper = document.createElement('div');
  wrapper.innerHTML = html;
  el.onboardBody.append(...wrapper.childNodes);
}

function actions(nodes) {
  el.onboardActions.replaceChildren();
  const right = document.createElement('div');
  right.className = 'right';
  for (const node of nodes) {
    if (node.dataset && node.dataset.slot === 'left') el.onboardActions.append(node);
    else right.append(node);
  }
  el.onboardActions.append(right);
}

function button(label, variant, onClick) {
  const node = document.createElement('button');
  node.type = 'button';
  node.className = variant === 'primary' ? 'primary' : 'quiet';
  node.textContent = label;
  node.addEventListener('click', onClick);
  return node;
}

function goToStep(step) {
  state.onboardStep = Math.max(0, Math.min(3, step));
  bridge.setState({ onboardingStep: state.onboardStep });
  renderOnboarding();
}

function renderCheck() {
  const node = document.createElement('div');
  node.className = 'check';
  node.dataset.state = state.check.state === 'ok' ? 'ok' : state.check.state === 'error' ? 'error' : 'pending';

  const marker = document.createElement('span');
  marker.className = 'marker';
  if (state.check.state === 'ok') marker.innerHTML = CHECK_MARK;
  else if (state.check.state === 'error') marker.innerHTML = CROSS_MARK;
  else {
    const spinner = document.createElement('span');
    spinner.className = 'spinner';
    marker.append(spinner);
  }

  const text = document.createElement('span');
  text.textContent = state.check.text || 'Checking…';
  if (state.check.detail) {
    const detail = document.createElement('span');
    detail.className = 'check-detail';
    detail.textContent = state.check.detail;
    text.append(detail);
  }

  node.append(marker, text);
  return node;
}

function renderOnboarding() {
  const step = state.onboardStep;
  progressFor(step);

  if (step === 0) {
    body(`
      <h1 id="onboardTitle">Welcome to Orion</h1>
      <p>Orion is a desktop assistant for simulated power systems. It runs entirely on this machine and speaks to a local model.</p>
      <p>Setup takes about a minute and you can change any of it later in Settings.</p>
    `);
    actions([button('Begin setup', 'primary', () => goToStep(1))]);
    return;
  }

  if (step === 1) {
    body(`
      <h1 id="onboardTitle">What you get</h1>
      <ul>
        <li>A floating orb that stays out of the way until you need it.</li>
        <li>One conversation shared by the orb and this window.</li>
        <li>Live substation and reactor telemetry in the tactical HUD.</li>
        <li>Post-quantum encrypted transport between the parts of Orion.</li>
      </ul>
      <p>Nothing leaves your machine except what the local model server itself is configured to send.</p>
    `);
    actions([
      button('Back', 'quiet', () => goToStep(0)),
      button('Continue', 'primary', () => {
        goToStep(2);
        runCheck();
      }),
    ]);
    return;
  }

  if (step === 2) {
    body(`
      <h1 id="onboardTitle">Connect the local service</h1>
      <p>Orion listens on <code>127.0.0.1:8765</code>. This check runs for real: if the service is not up, you will see why.</p>
    `);
    el.onboardBody.append(renderCheck());

    const controls = [button('Back', 'quiet', () => goToStep(1))];
    if (state.check.state === 'error') {
      controls.push(button('Start services', 'quiet', startFromOnboarding));
    }
    controls.push(button('Check again', 'quiet', runCheck));
    controls.push(
      button(state.check.state === 'ok' ? 'Continue' : 'Continue anyway', 'primary', () => goToStep(3)),
    );
    actions(controls);
    return;
  }

  const online = state.check.state === 'ok';
  body(`
    <h1 id="onboardTitle">You're set</h1>
    <p>${online ? 'Orion is connected and ready.' : 'Orion will keep trying to reach the local service in the background.'}</p>
  `);

  const summary = document.createElement('div');
  summary.className = 'check';
  summary.dataset.state = online ? 'ok' : 'error';
  const marker = document.createElement('span');
  marker.innerHTML = online ? CHECK_MARK : CROSS_MARK;
  const text = document.createElement('span');
  text.textContent = online ? 'Local service connected' : 'Local service not connected';
  if (!online && state.check.detail) {
    const detail = document.createElement('span');
    detail.className = 'check-detail';
    detail.textContent = state.check.detail;
    text.append(detail);
  }
  summary.append(marker, text);
  el.onboardBody.append(summary);

  const loginRow = document.createElement('label');
  loginRow.className = 'onboard-toggle';
  const loginCheck = document.createElement('input');
  loginCheck.type = 'checkbox';
  loginCheck.id = 'onboardLogin';
  loginCheck.checked = Boolean(state.settings.startAtLogin);
  loginRow.append(loginCheck, document.createTextNode('Open Orion when I sign in'));
  el.onboardBody.append(loginRow);

  const servicesRow = document.createElement('label');
  servicesRow.className = 'onboard-toggle';
  const servicesCheck = document.createElement('input');
  servicesCheck.type = 'checkbox';
  servicesCheck.id = 'onboardServices';
  servicesCheck.checked = state.settings.startBackendOnLaunch !== false;
  servicesRow.append(servicesCheck, document.createTextNode('Start the local services when Orion opens'));
  el.onboardBody.append(servicesRow);

  actions([
    button('Back', 'quiet', () => goToStep(2)),
    button('Finish setup', 'primary', async () => {
      await bridge.finishOnboarding({
        startAtLogin: loginCheck.checked,
        startBackendOnLaunch: servicesCheck.checked,
      });
      hideOnboarding();
    }),
  ]);
}

async function runCheck() {
  state.check = { state: 'pending', text: 'Checking the local service…', detail: '' };
  renderOnboarding();

  let status = null;
  try {
    status = await bridge.backendStatus();
  } catch (error) {
    state.check = { state: 'error', text: 'The service status could not be read.', detail: error.message };
    renderOnboarding();
    return;
  }

  state.backend = status;
  if (status.online) {
    state.check = {
      state: 'ok',
      text: 'Connected to 127.0.0.1:8765',
      detail: status.python ? `Interpreter: ${status.python}` : '',
    };
  } else {
    const reasons = [];
    if (status.error) reasons.push(status.error);
    if (status.missing && status.missing.length) reasons.push(`Missing: ${status.missing.join(', ')}`);
    if (!status.python) reasons.push('No Python interpreter was found.');
    state.check = {
      state: 'error',
      text: 'The local service is not answering.',
      detail: reasons.join(' ') || 'Nothing is listening on 127.0.0.1:8765.',
    };
  }
  renderOnboarding();
}

async function startFromOnboarding() {
  state.check = { state: 'pending', text: 'Starting the local services…', detail: 'The first start can take a few seconds.' };
  renderOnboarding();

  let result = null;
  try {
    result = await bridge.startServices();
  } catch (error) {
    result = { ok: false, message: error.message };
  }
  if (result && result.ok) {
    bridge.retryLink();
    state.check = { state: 'ok', text: 'Connected to 127.0.0.1:8765', detail: 'The services are running.' };
  } else {
    state.check = {
      state: 'error',
      text: 'The services could not be started.',
      detail: (result && result.message) || 'Check the logs in Settings.',
    };
  }
  renderOnboarding();
}

function showOnboarding(step) {
  state.onboardStep = Number.isInteger(step) ? step : 0;
  el.onboarding.hidden = false;
  renderOnboarding();
  if (state.onboardStep === 2) runCheck();
}

function hideOnboarding() {
  el.onboarding.hidden = true;
  setPane('console');
}

/* --------------------------------------------------------------- wiring --- */

for (const navButton of el.navButtons) {
  navButton.addEventListener('click', () => setPane(navButton.dataset.pane));
}

el.composer.addEventListener('submit', (event) => {
  event.preventDefault();
  sendConsole();
});

el.input.addEventListener('input', autosize);
el.input.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault();
    sendConsole();
  }
});

el.stop.addEventListener('click', async () => {
  await bridge.cancel();
  state.link.pending = false;
  renderStatus();
});

el.approvalAllow.addEventListener('click', async () => {
  const request = state.approval;
  hideApproval();
  if (request) await bridge.approve(request.id, true);
});

el.approvalDeny.addEventListener('click', async () => {
  const request = state.approval;
  hideApproval();
  if (request) await bridge.approve(request.id, false);
});

el.modelRefresh.addEventListener('click', () => bridge.engine('models'));

el.clear.addEventListener('click', async () => {
  await bridge.clearHistory();
  state.history = [];
  renderConversation();
});

el.optLogin.addEventListener('change', () => bridge.setState({ startAtLogin: el.optLogin.checked }));
el.optServices.addEventListener('change', () => bridge.setState({ startBackendOnLaunch: el.optServices.checked }));
el.optOrb.addEventListener('change', () => bridge.setState({ orbVisible: el.optOrb.checked }));
el.optMotion.addEventListener('change', () => bridge.setState({ reduceMotion: el.optMotion.checked }));

el.showOrb.addEventListener('click', () => {
  bridge.showOrb();
  el.optOrb.checked = true;
});

el.svcRefresh.addEventListener('click', refreshBackend);
el.svcStart.addEventListener('click', startServices);
el.svcStop.addEventListener('click', stopServices);

el.hudStart.addEventListener('click', async () => {
  const result = await startServices();
  if (result && result.ok) prepareHud();
});

el.hudLoad.addEventListener('click', () => loadHud(true));

el.replay.addEventListener('click', async () => {
  await bridge.replayOnboarding();
});

/* ---------------------------------------------------------- push events --- */

function applySnapshot(snapshot) {
  if (!snapshot) return;
  if (Array.isArray(snapshot.history)) state.history = snapshot.history.slice();
  if (snapshot.link) state.link = { ...state.link, ...snapshot.link };
  if (snapshot.settings) applySettings(snapshot.settings);
  if (snapshot.link && snapshot.link.engine) renderEngine(snapshot.link.engine);
  if (snapshot.link && snapshot.link.approval) showApproval(snapshot.link.approval);
  renderStatus();
  renderConversation();
}

function handleEngineEvent(event) {
  if (!event || !event.kind) return;
  const payload = event.payload || {};
  switch (event.kind) {
    case 'sent':
      clearStreaming();
      renderStatus();
      break;
    case 'delta':
      state.link.pending = true;
      state.stream += String(payload.text || '');
      setChip(el.chipAgent, 'Orion is replying', 'ok');
      renderStatus();
      if (el.messages.querySelector('.conversation-empty')) el.messages.replaceChildren();
      renderStreaming();
      break;
    case 'replace':
      clearStreaming();
      break;
    case 'done':
      state.link.pending = false;
      clearStreaming();
      hideApproval();
      renderStatus();
      break;
    case 'tool':
      if (payload.type === 'tool_start') {
        setChip(el.chipAgent, `Running ${payload.tool}`, 'ok');
      } else if (payload.type === 'tool_result') {
        const outcome = payload.ok ? 'done' : 'failed';
        setChip(el.chipAgent, `${payload.tool} ${outcome}`, payload.ok ? 'ok' : 'error');
      } else if (payload.type === 'agent') {
        setChip(el.chipAgent, `${payload.title || payload.name} is working`, 'ok');
      }
      break;
    case 'approval':
      showApproval(payload);
      break;
    case 'models':
      renderProviders(payload.providers || []);
      if (payload.active) renderEngine({ ...state.engine, model: payload.active, providers: payload.providers });
      break;
    case 'error':
      state.link.pending = false;
      renderStatus();
      showConsoleStatus(String(payload.message || 'The engine reported an error.'), 'error');
      break;
    case 'security':
      renderEngine({ ...state.engine, security: payload });
      break;
    case 'voice':
      renderEngine({ ...state.engine, voice: { ...(state.engine && state.engine.voice), ...payload } });
      break;
    default:
      break;
  }
}

bridge.onPush((payload) => {
  if (!payload || !payload.type) return;
  switch (payload.type) {
    case 'snapshot':
      applySnapshot(payload.snapshot);
      break;
    case 'link':
      state.link.state = payload.link.state;
      state.link.pending = Boolean(payload.link.pending);
      if (state.link.state !== 'online') state.link.pending = false;
      if (payload.link.engine) renderEngine(payload.link.engine);
      renderStatus();
      if (state.view === 'hud') prepareHud();
      if (state.history.length === 0) renderConversation();
      break;
    case 'message':
      state.link.pending = false;
      renderStatus();
      hideApproval();
      appendTurn(payload.message);
      break;
    case 'engine':
      handleEngineEvent(payload.event);
      break;
    case 'pane':
      setPane(payload.pane);
      if (payload.pane === 'onboarding') showOnboarding(0);
      break;
    case 'motion':
      document.documentElement.dataset.reduceMotion = payload.reduceMotion ? '1' : '0';
      break;
    default:
      break;
  }
});

/* ------------------------------------------------------------- startup --- */

(async () => {
  document.documentElement.classList.add(`platform-${bridge.platform || 'unknown'}`);

  let snapshot = null;
  try {
    snapshot = await bridge.getState();
  } catch {
    snapshot = null;
  }
  if (snapshot) applySnapshot(snapshot);
  autosize();

  try {
    const info = await bridge.info();
    el.factVersion.textContent = info.version;
    el.factPlatform.textContent = `${info.platform} · Electron ${info.electron}`;
  } catch {
    el.factVersion.textContent = 'Unknown';
  }

  if (!snapshot || !snapshot.settings || !snapshot.settings.onboardingComplete) {
    showOnboarding(snapshot && snapshot.settings ? snapshot.settings.onboardingStep : 0);
  } else {
    setPane('console');
  }

  refreshBackend();
})();
