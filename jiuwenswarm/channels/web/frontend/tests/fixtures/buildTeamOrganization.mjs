import { build } from 'esbuild';

await build({
  entryPoints: ['tests/fixtures/teamOrganizationExports.ts'],
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  jsx: 'automatic',
  define: { 'import.meta.env': '{}' },
  loader: { '.svg': 'dataurl', '.png': 'dataurl', '.css': 'empty' },
  outfile: 'node_modules/.cache/team-organization/organization.mjs',
  plugins: [{
    name: 'svg-test',
    setup(builder) {
      builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'svg-test' }));
      builder.onLoad({ filter: /.*/, namespace: 'svg-test' }, () => ({
        contents: "export default 'svg';",
        loader: 'js',
      }));
    },
  }],
});
