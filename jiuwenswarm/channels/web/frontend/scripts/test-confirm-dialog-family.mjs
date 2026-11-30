import { build } from 'esbuild';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('..', import.meta.url));
await build({
  absWorkingDir: root,
  entryPoints: [
    'src/components/ConnectorMarket/PluginDetailPage.tsx',
    'src/components/AgentManagementPanel/index.tsx',
    'src/stores/pluginPackageStore.ts',
  ],
  outbase: 'src',
  outdir: 'node_modules/.cache/confirm-dialog-family',
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  splitting: true,
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  define: { 'import.meta.env': '{"DEV":false}' },
  plugins: [
    {
      name: 'confirm-dialog-family-test-stubs',
      setup(builder) {
        // 'webClient$' (not '/services/webClient$') because pluginPackagesApi.ts
        // lives inside src/services/ and imports './webClient' — the specifier
        // esbuild hands onResolve is the raw relative form, so a directory-
        // prefixed filter would silently let the real WS client in.
        const STUB_FILTER = /(\.svg\?react$|webClient$)/;
        builder.onResolve({ filter: STUB_FILTER }, ({ path }) => ({ path, namespace: 'confirm-dialog-stub' }));
        builder.onLoad({ filter: /.*/, namespace: 'confirm-dialog-stub' }, ({ path }) => {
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
              // The panels' import graphs (useWebSocket / sessionStore) also pull
              // these named exports; unused in the confirm-dialog tests, so stub
              // them as inert values.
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
const testArgs = [
  '--test',
  ...process.argv.slice(2),
  'tests/pluginUninstallConfirm.test.mjs',
  'tests/agentUninstallConfirm.test.mjs',
];
const result = spawnSync(process.execPath, testArgs, { cwd: root, stdio: 'inherit' });
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
