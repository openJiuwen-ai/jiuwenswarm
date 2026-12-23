import assert from 'node:assert/strict';
import test from 'node:test';

import {
  SESSION_CREATE_METADATA_POLL_ATTEMPTS,
  SESSION_CREATE_METADATA_POLL_INTERVAL_MS,
  SESSION_CREATE_TIMEOUT_MS,
  createConversationSession,
  isAlreadyExistsError,
  isRequestTimeoutError,
  isRuntimeCapacityError,
  parsePersistSessionCommand,
  resolveCreatedSessionId,
} from '../node_modules/.cache/create-conversation-session/multi-session/state/createConversationSession.js';

const fastRetryOptions = {
  metadataPollAttempts: 3,
  metadataPollIntervalMs: 0,
  noPodRetryWindowMs: 60_000,
  noPodRetryBaseDelayMs: 0,
  noPodRetryMaxDelayMs: 0,
  sleep: async () => {},
};

test('session.create constants and response ID normalization', () => {
  assert.equal(SESSION_CREATE_TIMEOUT_MS, 60_000);
  assert.equal(SESSION_CREATE_METADATA_POLL_ATTEMPTS, 5);
  assert.equal(SESSION_CREATE_METADATA_POLL_INTERVAL_MS, 500);
  assert.equal(resolveCreatedSessionId({ session_id: 'web_a' }), 'web_a');
  assert.equal(resolveCreatedSessionId({ sessionId: 'web_b' }), 'web_b');
});

test('error helpers read error.code', () => {
  assert.equal(isRequestTimeoutError({ code: 'REQUEST_TIMEOUT' }), true);
  assert.equal(isAlreadyExistsError({ code: 'ALREADY_EXISTS' }), true);
});

test('parses Persist Session only from an exact leading command', () => {
  assert.deepEqual(parsePersistSessionCommand('/persist build the login flow'), {
    content: 'build the login flow',
    persistSession: true,
  });
  assert.deepEqual(parsePersistSessionCommand('/persist + build the login flow'), {
    content: '+ build the login flow',
    persistSession: true,
  });
  assert.deepEqual(parsePersistSessionCommand('/persistent data'), {
    content: '/persistent data',
    persistSession: false,
  });
  assert.deepEqual(parsePersistSessionCommand('explain /persist usage'), {
    content: 'explain /persist usage',
    persistSession: false,
  });
  assert.deepEqual(parsePersistSessionCommand('/persist'), {
    content: '',
    persistSession: true,
  });
});

test('uses the AgentServer-returned ID', async () => {
  const calls = [];
  const request = async (method, params, options) => {
    calls.push({ method, params, options });
    return { sessionId: 'web_real', projectId: 'default', workMode: 'work' };
  };
  const created = await createConversationSession(request, {
    create_token: 'stable-token',
    mode: 'agent',
    persist_session: true,
  });
  assert.equal(created.session_id, 'web_real');
  assert.equal(created.persist_session, false);
  assert.equal(calls[0].params.session_id, undefined);
  assert.equal(calls[0].params.persist_session, true);
  assert.equal(calls[0].options.timeoutMs, SESSION_CREATE_TIMEOUT_MS);
});

test('response-loss retry reuses the same create_token', async () => {
  const calls = [];
  const request = async (method, params) => {
    calls.push({ method, params: { ...params } });
    if (calls.length === 1) {
      const error = new Error('timeout');
      error.code = 'REQUEST_TIMEOUT';
      throw error;
    }
    return { session_id: 'web_retry', persist_session: true };
  };
  const created = await createConversationSession(
    request,
    { create_token: 'retry-token', mode: 'agent' },
    fastRetryOptions,
  );
  assert.equal(created.session_id, 'web_retry');
  assert.equal(created.persist_session, true);
  assert.deepEqual(calls.map((call) => call.params.create_token), [
    'retry-token',
    'retry-token',
  ]);
  assert.deepEqual(calls.map((call) => call.params.persist_session), [
    undefined,
    undefined,
  ]);
});

test('requires create_token and does not swallow non-timeout errors', async () => {
  await assert.rejects(
    () => createConversationSession(async () => ({}), { mode: 'agent' }),
    /requires create_token/,
  );
  await assert.rejects(
    () =>
      createConversationSession(async () => {
        const error = new Error('bad request');
        error.code = 'BAD_REQUEST';
        throw error;
      }, { create_token: 'x' }),
    (error) => error.code === 'BAD_REQUEST',
  );
});

test('NO_POD_AVAILABLE retries within the 30s budget and reuses create_token', async () => {
  const calls = [];
  const request = async (method, params) => {
    calls.push({ method, params: { ...params } });
    if (calls.length < 3) {
      const error = new Error('no pod available in scope');
      error.code = 'NO_POD_AVAILABLE';
      throw error;
    }
    return { session_id: 'web_no_pod', persist_session: false };
  };
  const created = await createConversationSession(
    request,
    { create_token: 'no-pod-token', mode: 'agent' },
    fastRetryOptions,
  );
  assert.equal(created.session_id, 'web_no_pod');
  assert.equal(calls.length, 3);
  assert.deepEqual(
    calls.map((call) => call.params.create_token),
    ['no-pod-token', 'no-pod-token', 'no-pod-token'],
  );
});

test('NO_POD_AVAILABLE is still recognized when the gateway folds the code', async () => {
  const calls = [];
  const request = async () => {
    calls.push(1);
    if (calls.length === 1) {
      const error = new Error('scope service-1 Pod 冷启动中，暂时没有可用 Pod，请稍后再试');
      error.code = 'SERVICE_UNAVAILABLE';
      throw error;
    }
    return { session_id: 'web_cold' };
  };
  const created = await createConversationSession(
    request,
    { create_token: 'cold-token' },
    fastRetryOptions,
  );
  assert.equal(created.session_id, 'web_cold');
  assert.equal(calls.length, 2);
});

test('only NO_POD_AVAILABLE is retried; other transient-looking errors fail fast', async () => {
  let calls = 0;
  const request = async () => {
    calls += 1;
    const error = new Error('scope service-1 at concurrency limit (4)');
    error.code = 'SERVICE_UNAVAILABLE';
    throw error;
  };
  await assert.rejects(
    () =>
      createConversationSession(request, { create_token: 'full-token' }, fastRetryOptions),
    (error) => error.code === 'SERVICE_UNAVAILABLE',
  );
  assert.equal(calls, 1);
});

test('runtime capacity errors are recognized with and without the gateway-folded code', () => {
  // Gateway folds both SCOPE_FULL and NO_POD_AVAILABLE into SERVICE_UNAVAILABLE.
  const folded = (message) => {
    const error = new Error(message);
    error.code = 'SERVICE_UNAVAILABLE';
    return error;
  };
  assert.equal(isRuntimeCapacityError(folded('scope service-1 at concurrency limit (3)')), true);
  assert.equal(isRuntimeCapacityError(folded('scope service-1 reached max_pods=2')), true);
  assert.equal(
    isRuntimeCapacityError(folded('scope service-1 外部供给池已耗尽（routing 模式），请扩容 StatefulSet 并注册新 Pod')),
    true,
  );
  assert.equal(
    isRuntimeCapacityError(folded('scope service-1 Pod 冷启动中，暂时没有可用 Pod，请稍后再试')),
    true,
  );
  assert.equal(isRuntimeCapacityError({ code: 'SCOPE_FULL' }), true);
  assert.equal(isRuntimeCapacityError({ code: 'NO_POD_AVAILABLE' }), true);
});

test('runtime capacity errors exclude other create failures', () => {
  const unavailable = new Error('AgentServer is unavailable');
  unavailable.code = 'SERVICE_UNAVAILABLE';
  assert.equal(isRuntimeCapacityError(unavailable), false);
  assert.equal(isRuntimeCapacityError({ code: 'JEV_CONFIGURATION_REQUIRED' }), false);
  assert.equal(isRuntimeCapacityError({ code: 'WORKSPACE_QUOTA_EXCEEDED' }), false);
  assert.equal(isRuntimeCapacityError(new Error('session.create failed')), false);
  assert.equal(isRuntimeCapacityError(undefined), false);
});

test('scope-full is not retried and still reaches the caller as a capacity error', async () => {
  let calls = 0;
  const request = async () => {
    calls += 1;
    const error = new Error('scope service-1 at concurrency limit (3)');
    error.code = 'SERVICE_UNAVAILABLE';
    throw error;
  };
  await assert.rejects(
    () => createConversationSession(request, { create_token: 'scope-full-token' }, fastRetryOptions),
    (error) => error.code === 'SERVICE_UNAVAILABLE' && isRuntimeCapacityError(error),
  );
  assert.equal(calls, 1);
});

test('cold start is still reported as a capacity error once the retry budget is exhausted', async () => {
  const request = async () => {
    const error = new Error('scope service-1 Pod 冷启动中，暂时没有可用 Pod，请稍后再试');
    error.code = 'SERVICE_UNAVAILABLE';
    throw error;
  };
  await assert.rejects(
    () =>
      createConversationSession(
        request,
        { create_token: 'cold-exhausted-token' },
        { ...fastRetryOptions, noPodRetryWindowMs: 0 },
      ),
    (error) => isRuntimeCapacityError(error),
  );
});

test('NO_POD_AVAILABLE backoff grows 1s→2s and stays at 2s', async () => {
  const delays = [];
  const stop = new Error('stop-after-three');
  const request = async () => {
    const error = new Error('NO_POD_AVAILABLE');
    error.code = 'NO_POD_AVAILABLE';
    throw error;
  };
  await assert.rejects(
    () =>
      createConversationSession(request, { create_token: 'backoff-token' }, {
        noPodRetryWindowMs: 60_000,
        noPodRetryBaseDelayMs: 1_000,
        noPodRetryMaxDelayMs: 2_000,
        sleep: async (ms) => {
          delays.push(ms);
          if (delays.length === 3) throw stop;
        },
      }),
    (error) => error === stop,
  );
  assert.deepEqual(delays, [1000, 2000, 2000]);
});

test('NO_POD_AVAILABLE stops retrying once the budget is exhausted', async () => {
  let calls = 0;
  const request = async () => {
    calls += 1;
    const error = new Error('NO_POD_AVAILABLE');
    error.code = 'NO_POD_AVAILABLE';
    throw error;
  };
  await assert.rejects(
    () =>
      createConversationSession(
        request,
        { create_token: 'exhaust-token' },
        { ...fastRetryOptions, noPodRetryWindowMs: 0 },
      ),
    (error) => error.code === 'NO_POD_AVAILABLE',
  );
  assert.equal(calls, 1);
});

