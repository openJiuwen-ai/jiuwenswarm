import { readdirSync, existsSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { readFile } from 'node:fs/promises';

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

/** Exercise the public connection port without reaching into transport-private fields. */
export function connectTestProtocol(protocol, sent, callbacks = {}, options = {}) {
  const previousWindow = globalThis.window;
  let socket;
  globalThis.window = { ...previousWindow, setTimeout, clearTimeout };
  globalThis.WebSocket = class {
    static OPEN = 1;
    readyState = 1;
    constructor() { socket = this; }
    send(raw) { sent.push(JSON.parse(raw)); }
    close() { this.readyState = 3; }
  };
  try {
    const opening = protocol.connect({ url: 'ws://example.test/realtime',
      session: { inputRate: 16000, outputRate: 24000 }, ...options }, {
      onReady() {}, onEvent() {}, onError() {}, onClosed() {}, onDiagnostic() {}, ...callbacks,
    });
    socket.onopen();
    socket.onmessage({data: JSON.stringify({type:'session.created'})});
    sent.length = 0;
    return {socket, opening};
  } finally {
    globalThis.window = previousWindow;
  }
}
