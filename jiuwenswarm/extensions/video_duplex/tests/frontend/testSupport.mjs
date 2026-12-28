import { readdirSync, existsSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { readFile } from 'node:fs/promises';
import { afterEach } from 'node:test';
import assert from 'node:assert/strict';

const require = createRequire(new URL('../../../../channels/web/frontend/package.json', import.meta.url));
const { build } = require('esbuild');
const frontend = new URL('../../frontend/', import.meta.url);
const webFrontend = new URL('../../../../channels/web/frontend/', import.meta.url);

export const webSource = path => new URL(`src/${path}`, webFrontend);

/** Apply the same installed-adapter discovery as Vite to Node regression bundles. */
export function providerDiscoveryPlugin(omitProviders = []) {
  return { name: 'realtime-provider-discovery', setup(builder) {
    builder.onLoad({ filter: /[\\/]realtimeProtocol\.ts$/ }, async ({ path }) => {
      let source = await readFile(path, 'utf8');
      if (source.includes('import.meta.glob<ProviderModule>')) {
        const providers = ['./qwenOmniProtocol.ts', './doubaoRealtimeProtocol.ts', './vllmOmniDuplexProtocol.ts']
          .filter(name => existsSync(resolve(dirname(path), name)) && !omitProviders.includes(name));
        const imports = providers.map((name, index) => `import * as adapter${index} from ${JSON.stringify(name)};`);
        source = imports.join('\n') + '\n' + source.replace(
          /import\.meta\.glob<ProviderModule>\([\s\S]*?\);/,
          `{${providers.map((name, index) => `${JSON.stringify(name)}: adapter${index}`).join(',')}};`,
        );
      }
      return { contents: source, loader: 'ts' };
    });
  } };
}

/** Compile actual sources together so consumers share their stores and module identity. */
export async function loadModules(paths, { plugins = [], alias = { 'react/jsx-runtime': require.resolve('react/jsx-runtime'), react: require.resolve('react') }, omitProviders = [] } = {}) {
  const contents = paths.map(path => `export * from ${JSON.stringify(fileURLToPath(
    path instanceof URL ? path : new URL(path, frontend),
  ))};`).join('\n');
  const compiled = await build({
    stdin: { contents, resolveDir: fileURLToPath(webFrontend) },
    bundle: true, platform: 'node', format: 'esm', write: false,
    define: { 'import.meta.env.DEV': 'false' }, alias,
    plugins: [providerDiscoveryPlugin(omitProviders), ...plugins, { name: 'source-module-urls', setup(builder) {
      builder.onLoad({ filter: /\.tsx?$/ }, async ({ path }) => {
        let source = await readFile(path, 'utf8');
        if (source.includes('import.meta.url')) {
          source = source.replaceAll('import.meta.url', JSON.stringify(pathToFileURL(path).href));
        }
        return { contents: source, loader: path.endsWith('.tsx') ? 'tsx' : 'ts' };
      });
    } }],
  });
  return import(`data:text/javascript;base64,${Buffer.from(compiled.outputFiles[0].text).toString('base64')}`);
}

// This module is also the suite entry point; importing it never starts another runner.
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  // Keep upstream tests that import prepared modules unchanged.
  for (const [directory, extension, names] of [
    ['frame-encoding', 'mjs', ['frameEncoding']],
    ['video-source', 'js', ['videoSource']],
  ]) {
    for (const name of names) {
      await build({
        entryPoints: [fileURLToPath(name === 'speechGate'
          ? webSource('utils/speechDetection/speechGate.ts') : new URL(`VideoLivePanel/${name}.ts`, frontend))],
        bundle: true, platform: 'node', format: 'esm',
        outfile: fileURLToPath(new URL(`node_modules/.cache/${directory}/${name}.${extension}`, webFrontend)),
      });
    }
  }
  // Discover new tests automatically, independent of the shell's glob expansion.
  const files = readdirSync(new URL('./', import.meta.url))
    .filter(name => name.endsWith('.test.mjs')).sort()
    .map(name => fileURLToPath(new URL(name, import.meta.url)));
  const result = spawnSync(process.execPath, ['--test', '--test-concurrency=1', ...files], { stdio: 'inherit' });
  if (result.error) throw result.error;
  process.exit(result.status ?? 1);
}

const cleanups = [];
afterEach(() => {
  const errors = [];
  for (const dispose of cleanups.splice(0).reverse()) {
    try { dispose(); } catch (error) { errors.push(error); }
  }
  if (errors.length) throw new AggregateError(errors, 'Test fixture cleanup failed');
});

/** Keep browser globals installed until test cleanup, including timers used after connect. */
export function installTestTransport({ sent, decode = JSON.parse, timers = {}, construct } = {}) {
  const previous = Object.fromEntries(['window', 'WebSocket'].map(key =>
    [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  const sockets = [];
  globalThis.window = { ...globalThis.window, setTimeout, clearTimeout, setInterval, clearInterval, ...timers };
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    sent = sent || [];
    constructor() { construct?.(this); sockets.push(this); }
    send(raw) { this.sent.push(decode(raw)); }
    close() { this.readyState = 3; }
    receive(event) { this.onmessage({ data: JSON.stringify(event) }); }
  };
  cleanups.push(() => {
    for (const socket of sockets) socket.close();
    for (const [key, descriptor] of Object.entries(previous)) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  });
  return { sockets };
}

/** Exercise the public connection port without reaching into transport-private fields. */
export function connectTestProtocol(protocol, sent, callbacks = {}, options = {}) {
  const { sockets } = installTestTransport({ sent });
  cleanups.push(() => protocol.close());
  const opening = protocol.connect({ url: 'ws://example.test/realtime',
    session: { inputRate: 16000, outputRate: 24000 }, ...options }, {
    onReady() {}, onEvent() {}, onError() {}, onClosed() {}, onDiagnostic() {}, ...callbacks,
  });
  const socket = sockets.at(-1);
  socket.onopen();
  socket.receive({ type: 'session.created' });
  sent.length = 0;
  return { socket, opening };
}

/** Record all callbacks, including failure revisions, while allowing scenario-specific observers. */
export function createTestSession(Session, config = {}, callbacks = {}, videoFrame = null) {
  const record = Object.fromEntries(['states', 'posted', 'sent', 'dispatchedToolResults', 'assistantTexts',
    'userTexts', 'diagnostics', 'functionCalls', 'failures', 'errors', 'texts'].map(key => [key, []]));
  const observers = {
    onAssistantText: (text, final, toolJobId, responseId) => {
      record.assistantTexts.push({ text, final, toolJobId, responseId }); record.texts.push(text);
    },
    onUserText: (text, final) => record.userTexts.push({ text, final }),
    onState: state => record.states.push(state),
    onToolResultDispatched: id => record.dispatchedToolResults.push(id),
    onFunctionCall: call => record.functionCalls.push(call),
    onDiagnostic: event => record.diagnostics.push(event),
    onError: error => record.errors.push(error),
    onFailure: failure => {
      record.failures.push(failure);
      if (!callbacks.onFailure && !failure.revision) {
        record.errors.push(failure.detail); callbacks.onError?.(failure.detail);
      }
    },
  };
  const session = new Session({ url: 'ws://example.test/realtime', ...config }, {
    getVideoFrame: () => videoFrame, ...callbacks,
    ...Object.fromEntries(Object.entries(observers).map(([name, observe]) => [name, (...args) => {
      observe(...args); callbacks[name]?.(...args);
    }])),
  });
  session.playbackNode = { port: { postMessage: message => record.posted.push(message) } };
  cleanups.push(() => session.stop());
  return { session, ...record };
}

export function openTestSession(Session, config = {}, callbacks = {}, autoOpen = true) {
  const { sockets } = installTestTransport();
  const context = createTestSession(Session, config, callbacks);
  const opening = context.session.connectModel();
  const socket = sockets.at(-1);
  if (autoOpen) socket.onopen();
  return { ...context, sent: socket.sent, socket, opening,
    event: value => socket.receive(value), calls: context.functionCalls };
}

export function failSocketWrites(socket, message) {
  const send = socket.send;
  socket.send = () => { throw new Error(message); };
  return () => { socket.send = send; };
}

/** Only the common terminal contract; each test still checks its cause and recovery policy. */
export function assertSessionClosed({ session, states }) {
  assert.equal(states.at(-1), 'closed');
  assert.equal(session.getDiagnosticState('response'), 'stopped');
  assert.equal(session.protocol.connected, false);
}
