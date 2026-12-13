'use strict';

/*
 * Protocol test for the main-process link.
 *
 * It runs the real link.js against a real WebSocket server that speaks the
 * Orion server's message shapes ({type:"command"} in, {type:"feed"} out), so a
 * passing run means the chat is wired to the actual protocol rather than to a
 * stub that only looks like one.
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { WebSocketServer } = require('ws');

const { OrionLink } = require('../main/link.js');

const PORT = 8765;
const URL = `ws://127.0.0.1:${PORT}`;

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function waitFor(predicate, timeout = 4000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (predicate()) return true;
    await delay(25);
  }
  return false;
}

function makeHistoryPath() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'orion-test-'));
  return { file: path.join(dir, 'history.json'), dir };
}

function startServer(behaviour = {}) {
  const server = new WebSocketServer({ host: '127.0.0.1', port: PORT });
  const received = [];

  server.on('connection', (socket) => {
    socket.on('message', (raw) => {
      const message = JSON.parse(raw.toString());
      received.push(message);
      if (message.type === 'command') {
        socket.send(JSON.stringify({ type: 'feed', speaker: 'USER', text: message.text }));
        socket.send(
          JSON.stringify({
            type: 'feed',
            speaker: 'ALFRED',
            persona: 'alfred',
            text: behaviour.reply || `acknowledged: ${message.text}`,
          }),
        );
      }
      if (message.type === 'hud_register') {
        socket.send(JSON.stringify({ type: 'persona', id: 'alfred' }));
        socket.send(JSON.stringify({ type: 'tts_status', engine: 'offline' }));
      }
    });
  });

  return {
    server,
    received,
    ready: new Promise((resolve) => server.once('listening', resolve)),
    close: () =>
      new Promise((resolve) => {
        for (const client of server.clients) client.terminate();
        server.close(resolve);
      }),
  };
}

test('link registers, sends commands and records both sides of the conversation', async () => {
  const { file } = makeHistoryPath();
  const server = startServer();
  await server.ready;

  const statuses = [];
  const messages = [];
  const link = new OrionLink({
    url: URL,
    historyFile: file,
    onStatus: (status) => statuses.push(status.state),
    onMessage: (message) => messages.push(message),
  });

  link.connect();
  assert.ok(await waitFor(() => link.state === 'online'), 'link should come online');
  assert.ok(await waitFor(() => server.received.some((m) => m.type === 'hud_register')), 'should register as a HUD client');

  const result = link.sendCommand('grid status');
  assert.deepStrictEqual(result, { ok: true });

  assert.ok(await waitFor(() => link.history.length === 2), 'both messages should arrive');
  assert.strictEqual(link.history[0].role, 'user');
  assert.strictEqual(link.history[0].text, 'grid status');
  assert.strictEqual(link.history[1].role, 'assistant');
  assert.strictEqual(link.history[1].text, 'acknowledged: grid status');
  assert.strictEqual(link.pending, null, 'pending clears when the reply lands');
  assert.ok(messages.length >= 2, 'each message is announced to the windows');

  // The reply arrives from the server, never from local code.
  assert.ok(server.received.some((m) => m.type === 'command' && m.text === 'grid status'));
  assert.ok(statuses.includes('connecting'));
  assert.ok(statuses.includes('online'));

  link.stop();
  await server.close();
});

test('commands are refused while the service is unreachable', async () => {
  const { file } = makeHistoryPath();
  const link = new OrionLink({ url: URL, historyFile: file });
  link.connect();
  await delay(300);

  const result = link.sendCommand('anything');
  assert.strictEqual(result.ok, false);
  assert.strictEqual(result.reason, 'offline');
  assert.strictEqual(link.history.length, 0, 'nothing is recorded for an unsent command');

  const empty = link.sendCommand('   ');
  assert.strictEqual(empty.ok, false);
  assert.strictEqual(empty.reason, 'empty');

  link.stop();
});

test('reconnects after the service drops and keeps the transcript', async () => {
  const { file } = makeHistoryPath();
  let server = startServer({ reply: 'first' });
  await server.ready;

  const link = new OrionLink({ url: URL, historyFile: file });
  link.connect();
  assert.ok(await waitFor(() => link.state === 'online'));

  link.sendCommand('one');
  assert.ok(await waitFor(() => link.history.length === 2));

  await server.close();
  assert.ok(await waitFor(() => link.state === 'offline'), 'should notice the drop');

  server = startServer({ reply: 'second' });
  await server.ready;
  assert.ok(await waitFor(() => link.state === 'online', 8000), 'should reconnect on its own');

  link.sendCommand('two');
  assert.ok(await waitFor(() => link.history.length === 4));
  assert.deepStrictEqual(
    link.history.map((entry) => entry.text),
    ['one', 'first', 'two', 'second'],
  );

  link.stop();
  await server.close();
});

test('history survives a restart and can be cleared', async () => {
  const { file } = makeHistoryPath();
  const server = startServer();
  await server.ready;

  const first = new OrionLink({ url: URL, historyFile: file });
  first.connect();
  assert.ok(await waitFor(() => first.state === 'online'));
  first.sendCommand('remember this');
  assert.ok(await waitFor(() => first.history.length === 2));
  first.stop();
  await server.close();

  const second = new OrionLink({ url: URL, historyFile: file });
  assert.strictEqual(second.history.length, 2, 'transcript is restored from disk');
  assert.strictEqual(second.history[0].text, 'remember this');

  second.clearHistory();
  assert.strictEqual(second.history.length, 0);
});

test('persona selection reaches the server', async () => {
  const { file } = makeHistoryPath();
  const server = startServer();
  await server.ready;

  const link = new OrionLink({ url: URL, historyFile: file });
  link.connect();
  assert.ok(await waitFor(() => link.state === 'online'));

  assert.strictEqual(link.selectPersona('jarvis'), true);
  assert.ok(await waitFor(() => server.received.some((m) => m.type === 'persona' && m.id === 'jarvis')));

  link.stop();
  await server.close();
});

test('streams deltas and records one final assistant message', async () => {
  const { file } = makeHistoryPath();
  const { WebSocketServer } = require('ws');
  const server = new WebSocketServer({ host: '127.0.0.1', port: PORT });
  const received = [];
  server.on('connection', (socket) => {
    socket.on('message', (raw) => {
      const message = JSON.parse(raw.toString());
      received.push(message);
      if (message.type === 'command') {
        socket.send(JSON.stringify({ type: 'feed', speaker: 'USER', text: message.text }));
        socket.send(JSON.stringify({ type: 'assistant_delta', text: 'Hello ' }));
        socket.send(JSON.stringify({ type: 'assistant_delta', text: 'Sam' }));
        socket.send(JSON.stringify({ type: 'assistant_done', text: 'Hello Sam' }));
      }
    });
  });
  await new Promise((resolve) => server.once('listening', resolve));

  const events = [];
  const link = new OrionLink({
    url: URL,
    historyFile: file,
    onEvent: (event) => events.push(event),
  });
  link.connect();
  assert.ok(await waitFor(() => link.state === 'online'));
  assert.strictEqual(link.sendCommand('say hello').ok, true);
  assert.ok(await waitFor(() => link.history.length === 2), 'the user turn and the answer are recorded');
  assert.strictEqual(link.history[0].role, 'user');
  assert.strictEqual(link.history[1].text, 'Hello Sam');
  assert.strictEqual(link.pending, null, 'pending clears when the answer is done');

  const deltas = events.filter((event) => event.kind === 'delta');
  assert.strictEqual(deltas.length, 2, 'both deltas reach the windows');
  assert.ok(events.some((event) => event.kind === 'done'));

  const command = received.find((message) => message.type === 'command');
  assert.deepStrictEqual(command.permissions, ['read'], 'only read access is granted up front');
  assert.ok(received.some((message) => message.type === 'hello'), 'the link upgrades to the streaming protocol');

  link.stop();
  for (const client of server.clients) client.terminate();
  await new Promise((resolve) => server.close(resolve));
});

test('an approval request reaches the user and the answer is sent back', async () => {
  const { file } = makeHistoryPath();
  const { WebSocketServer } = require('ws');
  const server = new WebSocketServer({ host: '127.0.0.1', port: PORT });
  const received = [];
  server.on('connection', (socket) => {
    socket.on('message', (raw) => {
      const message = JSON.parse(raw.toString());
      received.push(message);
      if (message.type === 'hello') {
        socket.send(JSON.stringify({
          type: 'approval_request', id: 'req-1', tool: 'fs.write', reason: 'fs.write wants write access', args: {},
        }));
      }
    });
  });
  await new Promise((resolve) => server.once('listening', resolve));

  const events = [];
  const link = new OrionLink({ url: URL, historyFile: file, onEvent: (event) => events.push(event) });
  link.connect();
  assert.ok(await waitFor(() => events.some((event) => event.kind === 'approval')));
  assert.strictEqual(link.approval.id, 'req-1');
  assert.strictEqual(link.approve('req-1', true), true);
  assert.ok(await waitFor(() => received.some((message) => message.type === 'approve' && message.id === 'req-1' && message.allow === true)));

  link.stop();
  for (const client of server.clients) client.terminate();
  await new Promise((resolve) => server.close(resolve));
});
