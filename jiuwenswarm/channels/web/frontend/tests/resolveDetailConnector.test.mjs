import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';
import test from 'node:test';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, '..');
const outFile = path.join(
  frontendRoot,
  'node_modules/.cache/resolve-detail-connector/resolveDetailConnector.mjs',
);

const build = spawnSync(
  path.join(frontendRoot, 'node_modules/.bin/esbuild'),
  [
    path.join(frontendRoot, 'src/components/ConnectorMarket/resolveDetailConnector.ts'),
    '--bundle',
    '--platform=node',
    '--format=esm',
    `--outfile=${outFile}`,
  ],
  { encoding: 'utf8' },
);
assert.equal(build.status, 0, build.stderr || build.stdout);

const { resolveDetailConnector, resolveDetailConnectorPersonal, detailShowSource } = await import(outFile);

function card(partial) {
  return {
    name: partial.runtimePackageName,
    displayName: partial.displayName || partial.runtimePackageName,
    description: '',
    category: '',
    integrationType: 'stdio-mcp',
    connectionState: partial.connectionState || 'disconnected',
    hasBundledSkills: false,
    source: partial.source || 'hub',
    hubAssetId: partial.hubAssetId ?? partial.id,
    ...partial,
  };
}

test('prefers installed mine card over plaza uninstalled card with same asset id', () => {
  const assetId = '527993ffd3aa4fc2bd67727a056b9d59';
  const plaza = card({
    id: assetId,
    runtimePackageName: 'harmonyos-mcp',
    installed: false,
  });
  const mine = card({
    id: assetId,
    runtimePackageName: 'harmonyos-mcp',
    installed: true,
    connectionState: 'connected',
  });
  assert.equal(resolveDetailConnector(assetId, [[plaza], [], [mine]]), mine);
});

test('returns first match when none are installed', () => {
  const assetId = 'asset-1';
  const plaza = card({ id: assetId, runtimePackageName: 'pkg', installed: false });
  const other = card({ id: assetId, runtimePackageName: 'pkg', installed: false });
  assert.equal(resolveDetailConnector(assetId, [[plaza], [], [other]]), plaza);
});

test('falls back to runtime package name lookup', () => {
  const mine = card({
    id: 'custom-1',
    runtimePackageName: 'my-custom',
    installed: true,
    source: 'customize',
    hubAssetId: undefined,
  });
  assert.equal(resolveDetailConnector('my-custom', [[], [], [mine]]), mine);
});

test('enterprise installed hub detail asks mcp.show for the local hub card', () => {
  assert.equal(
    detailShowSource({ source: 'hub', installed: true }, true),
    'hub',
  );
});

test('enterprise leftover cards keep their own source on detail show', () => {
  assert.equal(
    detailShowSource({ source: 'customize', installed: true, conflictWithPreset: true }, true),
    'customize',
  );
  assert.equal(
    detailShowSource({ source: 'hub', installed: true, conflictWithPreset: true }, true),
    'hub',
  );
});

test('preset, uninstalled hub, customize, and personal detail stay unscoped', () => {
  assert.equal(detailShowSource({ source: 'preset', installed: true }, true), undefined);
  assert.equal(detailShowSource({ source: 'hub', installed: false }, true), undefined);
  assert.equal(detailShowSource({ source: 'customize', installed: true }, true), undefined);
  assert.equal(detailShowSource({ source: 'hub', installed: true }, false), undefined);
});

test('personal lookup keeps first match and does not prefer installed', () => {
  const assetId = 'asset-personal';
  const plaza = card({
    id: assetId,
    runtimePackageName: 'pkg',
    installed: false,
  });
  const mine = card({
    id: assetId,
    runtimePackageName: 'pkg',
    installed: true,
    connectionState: 'connected',
  });
  assert.equal(
    resolveDetailConnectorPersonal(assetId, [[plaza], [], [mine]]),
    plaza,
  );
});
