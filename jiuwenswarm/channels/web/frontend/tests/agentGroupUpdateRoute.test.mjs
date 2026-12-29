import assert from 'node:assert/strict';
import test from 'node:test';

import { assembleWebRest } from '../node_modules/.cache/agent-group-update-route/services/webHttpClient.js';

const BASE = '/api/v1';

test('agent group update assembles PATCH with id in path and fields in body', () => {
  const assembled = assembleWebRest(
    'agent_groups.update',
    { id: 'g1', name: 'renamed', instruction: 'lead the team' },
    BASE,
  );
  assert.ok(assembled);
  assert.equal(assembled.verb, 'PATCH');
  assert.equal(assembled.url, `${BASE}/agent-groups/g1`);
  assert.equal(assembled.jsonBody.name, 'renamed');
  assert.equal(assembled.jsonBody.instruction, 'lead the team');
  assert.equal(assembled.jsonBody.id, undefined);
});
