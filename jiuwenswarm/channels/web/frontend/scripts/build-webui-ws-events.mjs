import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';

// Bundles what the session event tests of page plugins drive: the registry, the mount-level subscription,
// the real Web Client with its session event gate, and the React hosts that mount a view.
await build({
  absWorkingDir: fileURLToPath(new URL('..', import.meta.url)),
  entryPoints: ['tests/fixtures/webuiWsEvents.ts'],
  outdir: 'node_modules/.cache/webui-ws-events',
  bundle: true,
  splitting: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  define: { 'import.meta.env': '{}' },
  loader: { '.css': 'empty', '.svg': 'dataurl' },
  plugins: [
    {
      name: 'webui-test-svg',
      setup(builder) {
        builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'svg-stub' }));
        builder.onLoad({ filter: /.*/, namespace: 'svg-stub' }, () => ({
          contents: "export default 'svg';",
          loader: 'js',
        }));
      },
    },
  ],
});
