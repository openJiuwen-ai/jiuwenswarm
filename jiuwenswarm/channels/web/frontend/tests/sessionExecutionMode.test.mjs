import assert from 'node:assert/strict';
import test from 'node:test';

import {
  forgetSessionExecutionMode,
  rememberSessionExecutionMode,
  sessionExecutionMode,
} from '../node_modules/.cache/session-mode-commit/features/sessionMode/sessionExecutionMode.js';

test('the server-reported canonical mode is remembered per Session', () => {
  rememberSessionExecutionMode('web_exec_a', 'agent.work.normal');
  rememberSessionExecutionMode('web_exec_b', 'team.code.plan');
  assert.equal(sessionExecutionMode('web_exec_a'), 'agent.work.normal');
  assert.equal(sessionExecutionMode('web_exec_b'), 'team.code.plan');
  assert.equal(sessionExecutionMode('web_exec_missing'), undefined);
});

test('a later report replaces the remembered mode', () => {
  rememberSessionExecutionMode('web_exec_replace', 'agent.work.normal');
  rememberSessionExecutionMode('web_exec_replace', 'team.code.normal');
  assert.equal(sessionExecutionMode('web_exec_replace'), 'team.code.normal');
});

test('base Agent/Team modes and design are not remembered', () => {
  // The list/runtime folds the route into a base mode; remembering it would make
  // the next CAS expect a route the Session does not store.
  for (const mode of ['agent', 'team', 'team.design', 'minimal', '  ', null]) {
    rememberSessionExecutionMode('web_exec_base', mode);
    assert.equal(sessionExecutionMode('web_exec_base'), undefined, String(mode));
  }
});

test('forget drops the cached mode for its Session only', () => {
  rememberSessionExecutionMode('web_exec_keep', 'agent.code.normal');
  rememberSessionExecutionMode('web_exec_drop', 'agent.code.normal');
  forgetSessionExecutionMode('web_exec_drop');
  assert.equal(sessionExecutionMode('web_exec_drop'), undefined);
  assert.equal(sessionExecutionMode('web_exec_keep'), 'agent.code.normal');
  forgetSessionExecutionMode(undefined);
});
