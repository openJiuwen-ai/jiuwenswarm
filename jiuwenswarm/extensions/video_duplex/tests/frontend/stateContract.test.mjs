import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { loadModules } from './testSupport.mjs';

const { DUPLEX_STATES } = await loadModules(['duplexFailure.ts']);
const spec = readFileSync(new URL('../../../../../.agents/agent-docs/specs/jiuwenswarm/video_duplex/S_01_failure_states.md', import.meta.url), 'utf8');

test('the nine domain diagrams cover the observed state vocabulary without inventing states', () => {
  const diagrams = [...spec.matchAll(/```mermaid\r?\n([\s\S]*?)\r?\n```/g)].map(match => match[1]);
  assert.equal(diagrams.length, 11);
  const domains = Object.keys(DUPLEX_STATES);
  for (let i = 0; i < domains.length; i++) {
    const states = new Set();
    for (const match of diagrams[i].matchAll(/(\[\*\]|\w+)\s*-->\s*(\[\*\]|\w+)/g)) {
      for (const name of match.slice(1)) if (name !== '[*]') states.add(name);
    }
    for (const name of states) assert.ok(DUPLEX_STATES[domains[i]].includes(name), `${domains[i]}: undocumented ${name}`);
    for (const name of DUPLEX_STATES[domains[i]]) {
      if (name !== 'unknown') assert.ok(states.has(name), `${domains[i]}: missing diagram state ${name}`);
    }
  }
});
