import { build } from 'esbuild';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('..', import.meta.url));
await build({
  absWorkingDir: root,
  entryPoints: [
    'src/hooks/useWebSocket.ts',
    'src/stores/chatStore.ts',
    'src/stores/sessionStore.ts',
  ],
  outbase: 'src',
  outdir: 'node_modules/.cache/session-error-lifecycle',
  splitting: true,
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outExtension: { '.js': '.mjs' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  define: { 'import.meta.env': '{"DEV":false}' },
  plugins: [
    {
      name: 'session-error-lifecycle-stubs',
      setup(builder) {
        const STUB_FILTER = /(\.svg\?react$|\/services\/webClient$)/;
        builder.onResolve({ filter: STUB_FILTER }, ({ path }) => ({ path, namespace: 'lifecycle-stub' }));
        builder.onLoad({ filter: /.*/, namespace: 'lifecycle-stub' }, ({ path }) => {
          if (/\.svg\?react$/.test(path)) {
            return { contents: 'export default function SvgStub() { return null; }', loader: 'js' };
          }
          // 捕获 webClient.on 注册的事件回调到 globalThis，测试手动触发真实处理链。
          if (/\/services\/webClient$/.test(path)) {
            return {
              loader: 'js',
              contents: `
                const handlers = (globalThis.__webClientHandlers ??= {});
                export const webClient = {
                  on(event, cb) {
                    (handlers[event] ??= []).push(cb);
                    return () => {};
                  },
                  off() {},
                  send() {},
                  close() {},
                  request() { return new Promise(() => {}); },
                  connect() { return new Promise(() => {}); },
                  disconnect() {},
                  onStateChange() { return () => {}; },
                  retainConnection() { return () => {}; },
                  // 只读连接状态（'ready' 判定）；保持 idle 避免触发真实连接流程。
                  getState() { return 'idle'; },
                };
                export async function webRequest(method, params) {
                  const impl = globalThis.__webRequestImpl;
                  if (!impl) throw new Error('webRequest stub not configured: ' + method);
                  return impl(method, params);
                }
                export async function requestGoalAction() { throw new Error('not used in tests'); }
                export async function sendGoalStreamCommand() { throw new Error('not used in tests'); }
                // sessionStore 的 import 链还拉这些命名导出；本测试不触达，stub 为惰性值。
                export async function requestWorkflowList() { return { success: false }; }
                export async function requestWorkflowDetail() { return { success: false }; }
                export async function requestPhaseAgents() { return { success: false }; }
                export async function requestAgentDetail() { return { success: false }; }
              `,
            };
          }
          return { contents: 'export default {}', loader: 'js' };
        });
      },
    },
  ],
});
const testArgs = ['--test', ...process.argv.slice(2), 'tests/sessionErrorLifecycle.test.mjs'];
const result = spawnSync(process.execPath, testArgs, { cwd: root, stdio: 'inherit' });
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
