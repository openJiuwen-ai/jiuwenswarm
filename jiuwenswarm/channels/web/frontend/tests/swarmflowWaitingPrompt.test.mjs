import assert from 'node:assert/strict';
import { test } from 'node:test';
import { build } from 'esbuild';

await build({
  entryPoints: ['src/components/teamArea/workflowTypes.ts'],
  outfile: 'node_modules/.cache/swarmflow-waiting-prompt/workflowTypes.mjs',
  bundle: true,
  platform: 'node',
  format: 'esm',
});
const { findWorkflowAgent, resolveWaitingAgentQuestion } =
  await import('../node_modules/.cache/swarmflow-waiting-prompt/workflowTypes.mjs');

const agent = { id: 'agent-1', detail_pending: true };

function makeLookup(currentAgent) {
  const phase = { id: 'phase-1', agents: [currentAgent] };
  const runs = [{ id: 'run-1', phases: [phase] }];
  const find = () => findWorkflowAgent(runs, 'run-1', 'agent-1');
  return { find, phase };
}

test('a stale graph node reuses the live prompt without a duplicate detail fetch', async () => {
  const { find } = makeLookup({ ...agent, detail_pending: false, human_prompt: ' Current prompt ' });
  const load = () => assert.fail('The live agent already has a prompt');
  assert.equal(await resolveWaitingAgentQuestion(agent, find, load), 'Current prompt');
});

test('a pending agent is loaded from its live phase and read back from the store', async () => {
  const { find, phase } = makeLookup(agent);
  const load = async id => {
    assert.equal(id, 'phase-1');
    phase.agents = [{ ...agent, detail_pending: false, human_prompt: 'Fetched prompt' }];
  };
  assert.equal(await resolveWaitingAgentQuestion(agent, find, load), 'Fetched prompt');
});

test('a failed detail fetch leaves the caller free to show its localized fallback', async () => {
  const { find } = makeLookup(agent);
  const load = async () => { throw new Error('unavailable'); };
  assert.equal(await resolveWaitingAgentQuestion(agent, find, load), undefined);
});
