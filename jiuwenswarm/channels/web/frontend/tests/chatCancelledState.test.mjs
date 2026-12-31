import assert from 'node:assert/strict';
import test from 'node:test';

import { applyChatCancelled } from '../node_modules/.cache/chat-cancelled-state/utils/chatCancelled.js';

function makeDeps() {
  const calls = [];
  const state = new Map();
  const deps = {
    flushPendingStreamDelta: (sessionId) => {
      calls.push(`flush:${sessionId}`);
    },
    clearPauseBuffer: () => {
      calls.push('clearPause');
    },
    store: {
      setPaused: (sessionId, paused) => {
        state.set(`${sessionId}:paused`, paused);
        calls.push(`paused:${paused}`);
      },
      setProcessing: (sessionId, processing) => {
        state.set(`${sessionId}:processing`, processing);
        calls.push(`processing:${processing}`);
      },
      setThinking: (sessionId, thinking) => {
        state.set(`${sessionId}:thinking`, thinking);
        calls.push(`thinking:${thinking}`);
      },
      markInterruptedExecutions: (sessionId) => {
        calls.push(`interrupted:${sessionId}`);
      },
      stopStreaming: (sessionId) => {
        calls.push(`stopStreaming:${sessionId}`);
      },
    },
    closeActiveTeamLeaderMessages: (sessionId) => {
      calls.push(`closeTeamLeader:${sessionId}`);
    },
    clearActiveRequestId: () => {
      calls.push('clearActiveRequestId');
    },
  };
  return { deps, calls, state };
}

test('applyChatCancelled resets every streaming flag in a stable order', () => {
  const { deps, calls, state } = makeDeps();
  state.set('s1:paused', true);
  state.set('s1:processing', true);
  state.set('s1:thinking', true);

  applyChatCancelled(deps, 's1');

  assert.deepEqual(calls, [
    'flush:s1',
    'clearPause',
    'paused:false',
    'processing:false',
    'thinking:false',
    'interrupted:s1',
    'stopStreaming:s1',
    'closeTeamLeader:s1',
    'clearActiveRequestId',
  ]);
  assert.equal(state.get('s1:paused'), false);
  assert.equal(state.get('s1:processing'), false);
  assert.equal(state.get('s1:thinking'), false);
});

test('applyChatCancelled is idempotent for the same session', () => {
  const { deps, state } = makeDeps();

  applyChatCancelled(deps, 's1');
  const first = new Map(state);
  applyChatCancelled(deps, 's1');

  assert.deepEqual(state, first);
  assert.equal(state.get('s1:paused'), false);
  assert.equal(state.get('s1:processing'), false);
  assert.equal(state.get('s1:thinking'), false);
});
