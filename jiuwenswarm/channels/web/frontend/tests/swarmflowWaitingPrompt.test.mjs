import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

// B-M12 + B-L10 残余守护：swarmflow 图视图点击 waiting_for_human 节点必须懒拉
// agent 完整体再取 human_prompt（与树视图 handleAgentClick 同款），兜底文案走
// i18n；两处视图都不得再出现英文硬编码兜底串。

const frontend = fileURLToPath(new URL('../', import.meta.url));
const graphView = 'src/components/teamArea/SwarmflowGraphView.tsx';
const treeView = 'src/components/teamArea/SwarmflowTreeView.tsx';

test('graph view lazily loads the agent detail before building the ask-user payload', async () => {
  const source = await readFile(new URL(`../${graphView}`, import.meta.url), 'utf8');
  assert.ok(
    /loadAgentDetail\(sessionId, runId, lookup\.phase\.id, agent\.id\)/.test(source),
    'graph view must call loadAgentDetail for skeleton agents',
  );
  assert.ok(
    /agent\.detail_pending === true/.test(source),
    'lazy load must be gated on detail_pending',
  );
  assert.ok(
    /question \|\| t\('swarmflow\.waitingForHumanFallback'\)/.test(source),
    'fallback prompt must come from i18n',
  );
  assert.ok(
    !source.includes('(SwarmFlow is waiting for your input)'),
    'hardcoded english fallback must be gone',
  );
});

test('tree view fallback prompt also comes from i18n', async () => {
  const source = await readFile(new URL(`../${treeView}`, import.meta.url), 'utf8');
  assert.ok(
    /question \|\| t\('swarmflow\.waitingForHumanFallback'\)/.test(source),
    'tree view fallback must use i18n',
  );
  assert.ok(
    !source.includes('(SwarmFlow is waiting for your input)'),
    'hardcoded english fallback must be gone',
  );
});

for (const locale of ['zh', 'en']) {
  test(`waitingForHumanFallback key exists in ${locale}.json`, async () => {
    const locales = JSON.parse(
      await readFile(new URL(`../src/i18n/locales/${locale}.json`, import.meta.url), 'utf8'),
    );
    const fallback = locales?.swarmflow?.waitingForHumanFallback;
    assert.equal(typeof fallback, 'string');
    assert.ok(fallback.length > 0);
  });
}
