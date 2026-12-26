import { build } from 'esbuild';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

// Regression bundle for the MCP unbind confirm dialog (issue #7472): the dialog
// must snapshot its wording/action at open time instead of following the live
// isDeleteMode derivation, which flips mid-flight once disconnect sets busyMap.
const root = fileURLToPath(new URL('..', import.meta.url));
await build({
  absWorkingDir: root,
  entryPoints: [
    'src/components/ConnectorMarket/McpDetailPage.tsx',
    'src/stores/connectorStore.ts',
  ],
  outbase: 'src',
  outdir: 'node_modules/.cache/mcp-unbind-confirm',
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  splitting: true,
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  define: { 'import.meta.env': '{"DEV":false}' },
  plugins: [
    {
      name: 'mcp-unbind-confirm-test-stubs',
      setup(builder) {
        // Same reasoning as test-plugin-uninstall-confirm.mjs: api modules inside
        // src/services import './webClient', so the raw relative specifier ends
        // in 'webClient' — a directory-prefixed filter would miss it.
        const STUB_FILTER = /(\.svg\?react$|webClient$)/;
        builder.onResolve({ filter: STUB_FILTER }, ({ path }) => ({ path, namespace: 'mcp-unbind-stub' }));
        builder.onLoad({ filter: /.*/, namespace: 'mcp-unbind-stub' }, ({ path }) => {
          if (/\.svg\?react$/.test(path)) {
            return { contents: 'export default function SvgStub() { return null; }', loader: 'js' };
          }
          return {
            loader: 'js',
            contents: `
              export async function webRequest(method, params, options) {
                const impl = globalThis.__webRequestImpl;
                if (!impl) throw new Error('webRequest stub not configured');
                return impl(method, params, options);
              }
              // Named exports pulled by the McpDetailPage import graph
              // (modals / shared panels); unused in these tests.
              export const webClient = {
                on: () => () => {},
                off: () => {},
                send: () => {},
                close: () => {},
              };
              export const PAUSABLE_STREAM_EVENTS = new Set();
              export async function requestGoalAction() { throw new Error('not used in tests'); }
              export async function sendGoalStreamCommand() { throw new Error('not used in tests'); }
              export async function requestAgentDetail() { return { success: false }; }
              export async function requestPhaseAgents() { return { success: false }; }
            `,
          };
        });
      },
    },
  ],
});
const testArgs = ['--test', ...process.argv.slice(2), 'tests/mcpUnbindConfirm.test.mjs'];
const result = spawnSync(process.execPath, testArgs, { cwd: root, stdio: 'inherit' });
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
