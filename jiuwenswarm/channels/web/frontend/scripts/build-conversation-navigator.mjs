import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';

// Bundles the pure modules behind the conversation navigator: the query derivation (which shares the
// timeline row keys with the timeline), the pending reveal requests and the view-model of the plugin.
await build({
  absWorkingDir: fileURLToPath(new URL('..', import.meta.url)),
  entryPoints: ['tests/fixtures/conversationNavigator.ts'],
  outdir: 'node_modules/.cache/conversation-navigator',
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  define: { 'import.meta.env': '{}' },
  loader: { '.css': 'empty', '.svg': 'dataurl' },
  plugins: [{
    name: 'webui-test-svg',
    setup(builder) {
      builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'svg-stub' }));
      builder.onLoad({ filter: /.*/, namespace: 'svg-stub' }, () => ({
        contents: "export default 'svg';",
        loader: 'js',
      }));
    },
  }],
});
