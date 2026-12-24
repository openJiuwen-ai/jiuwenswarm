import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import test, { afterEach, beforeEach } from 'node:test';
import { build } from 'esbuild';

// Bundle the real transport, stubbing only browser/auth infrastructure.
const root = fileURLToPath(new URL('../', import.meta.url));
const outDir = path.join(root, 'node_modules/.cache/reply-stream-slots');
await mkdir(outDir, { recursive: true });
const infrastructure = {
  '../utils/env': 'export const getGatewayHttpBase = () => "/api/v1";',
  '../auth/manager/authSession':
    'export const hasManagerSessionCredentials = () => false; export const getManagerAccessToken = () => null; export const managerAuthenticatedFetch = (...args) => fetch(...args);',
  '../auth/config': 'export const isLoginAuthSimulateEnabled = () => false;',
  '../i18n': 'export default { t: key => key };',
  './runtimeScope': 'export const buildRuntimeIdentityHeaders = id => ({"X-Request-ID": id});',
  './webClient': 'export const PAUSABLE_STREAM_EVENTS = new Set();',
};
async function bundle(entry, name) {
  const outfile = path.join(outDir, `${name}.mjs`);
  await build({
    absWorkingDir: root,
    entryPoints: [entry],
    bundle: true,
    outfile,
    platform: 'node',
    format: 'esm',
    define: { 'import.meta.env': '{}' },
    nodePaths: [fileURLToPath(new URL('../node_modules', import.meta.url))],
    plugins: [{
      name: 'browser-infrastructure',
      setup(builder) {
        builder.onResolve({ filter: /.*/ }, args => (
          args.importer.endsWith('webHttpClient.ts') && args.path in infrastructure
            ? { path: args.path, namespace: 'stub' }
            : undefined
        ));
        builder.onLoad({ filter: /.*/, namespace: 'stub' }, args => ({
          contents: infrastructure[args.path], loader: 'js',
        }));
      },
    }],
  });
  return import(pathToFileURL(outfile).href);
}
const { selectReplyStreamsToYield } = await bundle('src/services/webHttpSseLifecycle.ts', 'webHttpSseLifecycle');
const { WebHttpClient } = await bundle('src/services/webHttpClient.ts', 'webHttpClient');

const encoder = new TextEncoder();
const frame = (name, payload) => `id: ${payload.request_id}\nevent: ${name}\ndata: ${JSON.stringify(payload)}\n\n`;

/** A team reply: the server accepted it and its round keeps running, so the stream stays open. */
function openReply(requestId, sessionId, signal, accepted) {
  const stream = new ReadableStream({
    start(controller) {
      if (accepted) {
        controller.enqueue(encoder.encode(frame('runtime.accepted', { request_id: requestId, session_id: sessionId })));
        controller.enqueue(encoder.encode(frame('chat.processing_status', {
          request_id: requestId, session_id: sessionId, is_processing: true,
        })));
      }
      signal.addEventListener('abort', () => {
        controller.error(new DOMException('aborted', 'AbortError'));
      }, { once: true });
    },
  });
  return new Response(stream, { headers: { 'content-type': 'text/event-stream' } });
}

function installGateway({ notAccepted = [] } = {}) {
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    const requestId = init.headers?.['X-Request-ID'];
    const body = init.body ? JSON.parse(init.body) : {};
    calls.push({ url: String(url), sessionId: body.session_id, signal: init.signal });
    if (String(url).endsWith('/chat/completions')) {
      return openReply(requestId, body.session_id, init.signal, !notAccepted.includes(body.session_id));
    }
    return new Response(JSON.stringify({ ok: true, payload: {} }), {
      headers: { 'content-type': 'application/json' },
    });
  };
  const yielded = () => calls
    .filter(call => call.url.endsWith('/chat/completions') && call.signal.aborted)
    .map(call => call.sessionId);
  return { calls, yielded };
}

const acceptedReplies = client => [...client.sseInflight.values()].filter(slot => slot.accepted === true).length;

async function waitFor(predicate, message) {
  for (let attempt = 0; attempt < 400; attempt += 1) {
    if (predicate()) return;
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  assert.fail(message);
}

let previousWindow;
let previousFetch;
beforeEach(() => {
  previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  previousFetch = globalThis.fetch;
  globalThis.window = { __JIUWENSWARM_EDITION__: 'enterprise', setTimeout, clearTimeout };
});
afterEach(() => {
  if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
  else delete globalThis.window;
  globalThis.fetch = previousFetch;
});

test('selectReplyStreamsToYield keeps limit background replies and yields the oldest first', () => {
  const streams = new Map([
    ['r1', { sessionId: 's1', accepted: true }],
    ['r2', { sessionId: 's2', accepted: true }],
    ['r3', { sessionId: 's3', accepted: true }],
    ['r4', { sessionId: 's4', accepted: true }],
    ['r5', { sessionId: 's5', accepted: true }],
  ]);
  assert.deepEqual(selectReplyStreamsToYield(streams, new Set(['s5']), 4), []);
  assert.deepEqual(selectReplyStreamsToYield(streams, new Set(['s5']), 3), ['r1']);
  assert.deepEqual(selectReplyStreamsToYield(streams, new Set(['s5']), 2), ['r1', 'r2']);
  assert.deepEqual(selectReplyStreamsToYield(streams, new Set(['s1', 's5']), 1), ['r2', 'r3']);
});

test('selectReplyStreamsToYield leaves unaccepted, kept and sessionless replies alone', () => {
  const streams = new Map([
    ['pending', { sessionId: 's1', accepted: false }],
    ['legacy', { sessionId: 's1' }],
    ['kept', { sessionId: 's2', accepted: true }],
    ['yieldable', { sessionId: 's3', accepted: true }],
  ]);
  assert.deepEqual(selectReplyStreamsToYield(streams, new Set(['s2']), 0), ['yieldable']);
});

test('a team send yields the oldest accepted background replies only above the limit', async () => {
  const client = new WebHttpClient();
  client.state = 'ready';
  const { calls, yielded } = installGateway();
  const events = [];
  client.on('chat.processing_status', event => events.push(event));
  client.on('chat.error', event => events.push(event));
  const send = sessionId => client.request('chat.send', { session_id: sessionId, query: 'hi' });

  for (const sessionId of ['s1', 's2']) await send(sessionId);
  await waitFor(() => acceptedReplies(client) === 2, 'two background replies accepted');
  assert.deepEqual(yielded(), []);

  await send('s3');
  assert.deepEqual(yielded(), [], 'two background replies is still within the limit');
  await waitFor(() => acceptedReplies(client) === 3, 'three replies accepted');

  await send('s4');
  assert.deepEqual(yielded(), ['s1']);
  await waitFor(() => acceptedReplies(client) === 3 && client.getInflightCount() === 3, 'the yielded slot is reused');

  await send('s5');
  assert.deepEqual(yielded(), ['s1', 's2']);

  // Yielding only detaches the reader: no local completion, no error bubble, no automatic cancel.
  const s1Events = events.filter(event => event.payload.session_id === 's1');
  assert.deepEqual(s1Events.map(event => [event.event, event.payload.is_processing]), [['chat.processing_status', true]]);
  assert.equal(calls.some(call => call.url.includes('/actions/interrupt')), false);
});

test('the foreground session and the sending session never yield their replies', async () => {
  const client = new WebHttpClient();
  client.state = 'ready';
  const { yielded } = installGateway();
  // The live subscription closes while the session waits for user input; it stays the foreground session.
  client.ensureSessionLive('s1');
  client.closeSessionLive();
  const send = sessionId => client.request('chat.send', { session_id: sessionId, query: 'hi' });

  await send('s1');
  for (const sessionId of ['s2', 's3']) await send(sessionId);
  await waitFor(() => acceptedReplies(client) === 3, 'three replies accepted');

  await send('s4');
  assert.deepEqual(yielded(), [], 'two background replies is still within the limit');
  await waitFor(() => acceptedReplies(client) === 4, 'four replies accepted');

  await send('s5');
  assert.deepEqual(yielded(), ['s2'], 's1 is older than s2 but belongs to the foreground session');
});

test('replies the server has not accepted yet are never yielded', async () => {
  const client = new WebHttpClient();
  client.state = 'ready';
  const { calls, yielded } = installGateway({ notAccepted: ['pending'] });
  const send = sessionId => client.request('chat.send', { session_id: sessionId, query: 'hi' });

  for (const sessionId of ['s1', 's2']) await send(sessionId);
  await waitFor(() => acceptedReplies(client) === 2, 'two background replies accepted');
  await send('pending');
  await waitFor(() => client.getInflightCount() === 3, 'the unaccepted reply is in flight');

  await send('s3');
  assert.deepEqual(yielded(), [], 'an unaccepted reply does not count against the limit');
  await waitFor(() => acceptedReplies(client) === 3, 'three replies accepted');

  await send('s4');
  assert.deepEqual(yielded(), ['s1']);
  assert.equal(calls.find(call => call.sessionId === 'pending').signal.aborted, false);
});

test('personal edition never yields reply streams', async () => {
  globalThis.window.__JIUWENSWARM_EDITION__ = 'personal';
  const client = new WebHttpClient();
  client.state = 'ready';
  const { yielded } = installGateway();
  for (const sessionId of ['s1', 's2', 's3', 's4', 's5', 's6']) {
    await client.request('chat.send', { session_id: sessionId, query: 'hi' });
  }
  assert.deepEqual(yielded(), []);
});
