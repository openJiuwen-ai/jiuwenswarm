// 构建 webClient / env / wsAuthNotice / toastStore 单体 bundle 供 auth-lifecycle 测试使用
// （模式与 scripts/test-web-client-connect-settle.mjs 一致）
import { rmSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';

const root = fileURLToPath(new URL('..', import.meta.url));
const outdir = join(root, 'node_modules/.cache/web-client-auth-lifecycle');
rmSync(outdir, { recursive: true, force: true });

await build({
  absWorkingDir: root,
  entryPoints: [
    'src/services/webClient.ts',
    'src/utils/env.ts',
    'src/hooks/wsAuthNotice.ts',
    'src/components/ui/Toast/toastStore.ts',
  ],
  outbase: 'src',
  outdir: 'node_modules/.cache/web-client-auth-lifecycle',
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  define: { 'import.meta.env': '{"DEV":false}' },
  plugins: [{
    name: 'auth-lifecycle-test-svg',
    setup(builder) {
      builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'svg-stub' }));
      builder.onLoad({ filter: /.*/, namespace: 'svg-stub' }, () => ({
        contents: 'export default "svg-stub";',
        loader: 'js',
      }));
    },
  }],
});
console.log('webClient auth lifecycle bundle ready');
