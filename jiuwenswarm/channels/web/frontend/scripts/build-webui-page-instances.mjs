import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';

// Bundles the host pieces the page instance tests drive, with the same artwork stubs as the
// component tests: decorative SVGs become React components and raster artwork stays a URL.
await build({
  absWorkingDir: fileURLToPath(new URL('..', import.meta.url)),
  entryPoints: ['tests/fixtures/webuiPageInstances.ts'],
  outdir: 'node_modules/.cache/webui-page-instances',
  bundle: true, splitting: true, packages: 'external', platform: 'node', format: 'esm',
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
