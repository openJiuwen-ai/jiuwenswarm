import assert from 'node:assert/strict';
import test from 'node:test';

import { resolveTailCommandOutputScroll } from '../node_modules/.cache/command-output-scroll/commandOutputScroll.mjs';

const commandMessage = (id, extra = {}) => ({
  id,
  role: 'system',
  content: '',
  timestamp: '2026-12-22T00:00:00.000Z',
  isCommandOutput: true,
  commandInput: '/mcp list',
  commandOutput: 'MCP (0)',
  ...extra,
});

const userMessage = (id) => ({
  id,
  role: 'user',
  content: 'hello',
  timestamp: '2026-12-22T00:00:00.000Z',
});

test('a newly appended slash command output requests forced scroll to bottom', () => {
  const result = resolveTailCommandOutputScroll(null, [userMessage('u1'), commandMessage('cmd-1')]);
  assert.deepEqual(result, { forceScroll: true, nextTailCommandId: 'cmd-1' });
});

test('in-place command output replacement keeps follow-bottom instead of forcing again', () => {
  const result = resolveTailCommandOutputScroll('cmd-1', [
    userMessage('u1'),
    commandMessage('cmd-1', { commandOutput: 'MCP (2)' }),
  ]);
  assert.deepEqual(result, { forceScroll: false, nextTailCommandId: 'cmd-1' });
});

test('non-command messages never force command scroll and reset the tracked tail', () => {
  const result = resolveTailCommandOutputScroll('cmd-1', [commandMessage('cmd-1'), userMessage('u2')]);
  assert.deepEqual(result, { forceScroll: false, nextTailCommandId: null });
});

test('a later slash command result requests forced scroll again', () => {
  const result = resolveTailCommandOutputScroll(null, [userMessage('u2'), commandMessage('cmd-2')]);
  assert.deepEqual(result, { forceScroll: true, nextTailCommandId: 'cmd-2' });

  const appended = resolveTailCommandOutputScroll('cmd-1', [commandMessage('cmd-1'), commandMessage('cmd-2')]);
  assert.deepEqual(appended, { forceScroll: true, nextTailCommandId: 'cmd-2' });
});
