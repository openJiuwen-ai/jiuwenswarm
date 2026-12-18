// 构建 webClient 单体 bundle 供 connect-settle 行为锁测试使用
// （模式与 scripts/test-permission-answer-transport.mjs 一致）
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('..', import.meta.url));
await build({
  absWorkingDir: root,
  entryPoints: ['src/services/webClient.ts'],
  outbase: 'src', outdir: 'node_modules/.cache/web-client-connect-settle',
  bundle: true, packages: 'external', platform: 'node', format: 'esm',
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  define: { 'import.meta.env': '{"DEV":false}' },
  plugins: [{
    name: 'connect-settle-test-svg',
    setup(builder) {
      builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'svg-stub' }));
      builder.onLoad({ filter: /.*/, namespace: 'svg-stub' }, () => ({
        contents: 'export default "svg-stub";', loader: 'js',
      }));
    },
  }],
});
console.log('webClient bundle ready');
