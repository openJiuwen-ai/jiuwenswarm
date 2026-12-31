import { build } from 'esbuild';

const assetStubPlugin = {
  name: 'agent-management-test-assets',
  setup(builder) {
    builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({
      path,
      namespace: 'svg-react-stub',
    }));
    builder.onLoad({ filter: /.*/, namespace: 'svg-react-stub' }, () => ({
      contents: 'export default function SvgStub() { return null; }',
      loader: 'js',
    }));
    builder.onResolve({ filter: /^\/logo\.svg$/ }, () => ({
      path: 'logo.svg',
      namespace: 'asset-url-stub',
    }));
    builder.onLoad({ filter: /.*/, namespace: 'asset-url-stub' }, () => ({
      contents: 'export default "logo.svg";',
      loader: 'js',
    }));
  },
};

await build({
  stdin: {
    contents: `
      export { AgentManagementPanel } from './src/components/AgentManagementPanel/index.tsx';
      export { AgentEditor } from './src/components/AgentManagementPanel/AgentEditor.tsx';
      export { expertLimitFromError } from './src/features/agentManagement/limits.ts';
      export { webClient } from './src/services/webClient';
    `,
    resolveDir: process.cwd(),
  },
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outfile: 'node_modules/.cache/agent-management-layout/AgentManagementPanel.mjs',
  loader: {
    '.css': 'empty',
    '.png': 'dataurl',
    '.svg': 'dataurl',
  },
  define: {
    'import.meta.env': '{}',
  },
  plugins: [assetStubPlugin],
});

await build({
  entryPoints: ['src/components/AgentManagementPanel/DefinitionDetailPage.tsx'],
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outfile: 'node_modules/.cache/agent-management-layout/DefinitionDetailPage.mjs',
  loader: { '.css': 'empty', '.png': 'dataurl', '.svg': 'dataurl' },
  define: { 'import.meta.env': '{}' },
  plugins: [assetStubPlugin],
});

await build({
  entryPoints: ['src/components/AgentManagementPanel/AgentGroupDetailPage.tsx'],
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outfile: 'node_modules/.cache/agent-management-layout/AgentGroupDetailPage.mjs',
  loader: { '.css': 'empty', '.png': 'dataurl', '.svg': 'dataurl' },
  define: { 'import.meta.env': '{}' },
  plugins: [assetStubPlugin],
});

for (const name of ['MarketCard', 'MyMarketCard']) {
  await build({
    entryPoints: [`src/components/ConnectorMarket/${name}.tsx`], bundle: true,
    packages: 'external', platform: 'node', format: 'esm',
    outfile: `node_modules/.cache/agent-management-layout/${name}.mjs`,
    loader: { '.css': 'empty', '.png': 'dataurl', '.svg': 'dataurl' },
    define: { 'import.meta.env': '{}' }, plugins: [assetStubPlugin],
  });
}

await build({
  entryPoints: ['src/components/AgentManagementPanel/CatalogPage.tsx'],
  bundle: true, packages: 'external', platform: 'node', format: 'esm',
  outfile: 'node_modules/.cache/agent-management-layout/CatalogPage.mjs',
  loader: { '.css': 'empty', '.png': 'dataurl', '.svg': 'dataurl' },
  define: { 'import.meta.env': '{}' }, plugins: [assetStubPlugin],
});

await build({
  entryPoints: ['src/components/AgentManagementPanel/GroupCard.tsx'],
  bundle: true, packages: 'external', platform: 'node', format: 'esm',
  outfile: 'node_modules/.cache/agent-management-layout/GroupCard.mjs',
  loader: { '.css': 'empty', '.png': 'dataurl', '.svg': 'dataurl' },
  define: { 'import.meta.env': '{}' }, plugins: [assetStubPlugin],
});

await build({
  entryPoints: ['src/components/AgentManagementPanel/AgentGroupEditor.tsx'],
  bundle: true, packages: 'external', platform: 'node', format: 'esm',
  outfile: 'node_modules/.cache/agent-management-layout/AgentGroupEditor.mjs',
  loader: { '.css': 'empty', '.png': 'dataurl', '.svg': 'dataurl' },
  define: { 'import.meta.env': '{}' }, plugins: [assetStubPlugin],
});
