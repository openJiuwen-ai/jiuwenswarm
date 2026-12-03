import { build } from 'esbuild';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('..', import.meta.url));
await build({
  absWorkingDir: root,
  stdin: {
    contents: `export {useWebSocket} from './src/hooks/useWebSocket';
      export {webClient} from './src/services/webClient';
      export {WebHttpClient, sseFrameToWsEvent} from './src/services/webHttpClient';
      export {useChatStore} from './src/stores/chatStore';
      export {useSessionStore} from './src/stores/sessionStore';`,
    resolveDir: root,
  },
  outfile: 'node_modules/.cache/team-live-recovery/runtime.mjs',
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl', '.webp': 'dataurl' },
  define: { 'import.meta.env': '{"DEV":false}' },
});
const result = spawnSync(process.execPath, ['--test', ...process.argv.slice(2), 'tests/teamLiveRecovery.test.mjs'], {
  cwd: root, stdio: 'inherit',
});
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
