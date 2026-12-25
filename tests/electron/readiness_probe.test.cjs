const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../jiuwenswarm/channels/desktop/electron/main.cjs'), 'utf8');

function probe({ fetchImpl, child = null }) {
  const start = source.indexOf('async function waitForAgentReady(');
  const end = source.indexOf('function runToExit(', start);
  assert.ok(start >= 0 && end > start, 'waitForAgentReady source not found');
  const context = vm.createContext({
    net: { fetch: fetchImpl },
    setTimeout,
    clearTimeout,
    AbortController,
    STARTUP_TIMEOUT_MS: 120_000,
    console: { warn() {} },
  });
  vm.runInContext(source.slice(start, end), context);
  return timeoutMs => context.waitForAgentReady('127.0.0.1', 19000, child, timeoutMs);
}

function answer(payload) {
  return async () => ({ ok: true, json: async () => payload });
}

test('waitForAgentReady accepts the enveloped status payload', async () => {
  const run = probe({ fetchImpl: answer({ ok: true, data: { agent_ready: true } }) });
  await run(500);
});

test('waitForAgentReady accepts a bare agent_ready payload', async () => {
  const run = probe({ fetchImpl: answer({ agent_ready: true }) });
  await run(500);
});

test('waitForAgentReady keeps polling while ok is false', async () => {
  const run = probe({ fetchImpl: answer({ ok: false, agent_ready: true }) });
  await assert.rejects(run(60), /Timed out waiting for agent readiness/);
});

test('waitForAgentReady fails fast when the service already exited', async () => {
  const run = probe({
    fetchImpl: answer({ ok: true, data: { agent_ready: true } }),
    child: { exitCode: 2, signalCode: null },
  });
  await assert.rejects(run(500), /exited with code 2/);
});

test('waitForAgentReady bounds a hung request by the remaining budget', async () => {
  const fetchImpl = (_url, options = {}) => new Promise((_resolve, reject) => {
    options.signal?.addEventListener('abort', () => reject(new Error('aborted')));
  });
  const run = probe({ fetchImpl });
  const started = Date.now();
  await assert.rejects(run(80), /Timed out waiting for agent readiness/);
  assert.ok(Date.now() - started < 1000, 'hung request must not outlive the startup budget');
});