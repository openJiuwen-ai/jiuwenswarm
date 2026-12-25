import { build } from 'esbuild';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('..', import.meta.url));
// 'webClient$' (not '/services/webClient$') because services inside src/services/
// import './webClient' — the specifier esbuild hands onResolve is the raw relative
// form, so a directory-prefixed filter would silently let the real WS client in.
const webClientStub = [
  'export async function webRequest(method, params, options) {',
  '  const impl = globalThis.__webRequestImpl;',
  '  if (!impl) throw new Error("webRequest stub not configured");',
  '  return impl(method, params, options);',
  '}',
  'export const webClient = { on: () => () => {}, off: () => {}, send: () => {}, close: () => {} };',
  'export const PAUSABLE_STREAM_EVENTS = new Set();',
  'export async function requestGoalAction() { throw new Error("not used in tests"); }',
  'export async function sendGoalStreamCommand() { throw new Error("not used in tests"); }',
  'export async function requestAgentDetail() { return { success: false }; }',
  'export async function requestPhaseAgents() { return { success: false }; }',
].join('\n');

await build({
  absWorkingDir: root,
  entryPoints: ['src/components/AgentManagementPanel/index.tsx'],
  outbase: 'src',
  outdir: 'node_modules/.cache/agent-file-preview-retry',
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  splitting: true,
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  define: { 'import.meta.env': '{"DEV":false}' },
  plugins: [
    {
      name: 'agent-file-preview-retry-test-stubs',
      setup(builder) {
        builder.onResolve({ filter: /(\.svg\?react$|webClient$)/ }, ({ path }) => ({
          path,
          namespace: 'agent-file-preview-retry-stub',
        }));
        builder.onLoad({ filter: /.*/, namespace: 'agent-file-preview-retry-stub' }, ({ path }) => {
          if (/\.svg\?react$/.test(path)) {
            return { contents: 'export default function SvgStub() { return null; }', loader: 'js' };
          }
          return { loader: 'js', contents: webClientStub };
        });
      },
    },
  ],
});
const testArgs = ['--test', ...process.argv.slice(2), 'tests/agentFilePreviewRetry.test.mjs'];
const result = spawnSync(process.execPath, testArgs, { cwd: root, stdio: 'inherit' });
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
