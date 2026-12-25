import assert from 'node:assert/strict';
import test from 'node:test';
import { loadModules } from './testSupport.mjs';

const { startDuplexReceiptLease } = await loadModules(['duplexReceiptLease.ts']);
const flush = async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); };

test('subscription renewals report one failure per episode and recover without overlapping requests', async () => {
  const calls = [], failures = [];
  let tick, succeed = true, finish;
  const stop = startDuplexReceiptLease(async action => {
    calls.push(action);
    if (action === 'renew' && finish === null) await new Promise(resolve => { finish = resolve; });
    if (!succeed) throw new Error('HTTP 429 request_id=lease-42');
  }, failure => failures.push(failure), {
    setInterval: callback => { tick = callback; return 42; },
    clearInterval: id => assert.equal(id, 42),
  });
  await flush();
  succeed = false;
  tick(); await flush(); tick(); await flush();
  assert.equal(failures.length, 1);
  assert.equal(failures[0].domain, 'receipt');
  assert.equal(failures[0].from, 'renewing');
  assert.equal(failures[0].to, 'unconfirmed');
  assert.equal(failures[0].operation, 'renew');
  assert.match(failures[0].detail, /request_id=lease-42/);
  succeed = true; tick(); await flush();
  succeed = false; tick(); await flush();
  assert.equal(failures.filter(item=>!item.revision).length, 2);
  assert.equal(failures[1].id,failures[0].id);
  assert.equal(failures[1].to,'ready');
  succeed = true; finish = null;
  tick(); const count = calls.length; tick();
  assert.equal(calls.length, count);
  stop(); finish(); await flush();
  assert.equal(calls.at(-1), 'stop');
  tick(); assert.equal(calls.at(-1), 'stop');
});

test('failed initial subscription is reported but late failures after cleanup are ignored', async () => {
  const failures = [];
  let reject, tick;
  const stop = startDuplexReceiptLease(action => action === 'stop' ? Promise.resolve() : new Promise((_, fail) => { reject = fail; }),
    failure => failures.push(failure), {
      setInterval: callback => { tick = callback; return 1; }, clearInterval() {},
    });
  reject(new Error('subscription timeout')); await flush();
  assert.equal(failures.length, 1);
  assert.equal(failures[0].from, 'subscribing');
  assert.equal(failures[0].to, 'unconfirmed');
  tick(); stop();
  assert.equal(failures.at(-1).to,'stopped');
  assert.equal(failures.at(-1).id,failures[0].id);
  const count=failures.length; reject(new Error('late renewal error')); await flush();
  assert.equal(failures.length,count);
});
