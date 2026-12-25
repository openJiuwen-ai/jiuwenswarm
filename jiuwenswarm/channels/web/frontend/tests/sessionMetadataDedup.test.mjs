import test from 'node:test';
import assert from 'node:assert/strict';

import {
  dedupeSessionMetadataRequest,
  metadataRequestKey,
} from '../node_modules/.cache/session-metadata-dedup/sessionMetadataDedup.mjs';

test('concurrent callers share one in-flight request per key', async () => {
  let calls = 0;
  const first = dedupeSessionMetadataRequest('k', () => {
    calls += 1;
    return Promise.resolve({ id: 'a' });
  });
  const second = dedupeSessionMetadataRequest('k', () => {
    calls += 1;
    return Promise.resolve({ id: 'b' });
  });
  const [a, b] = await Promise.all([first, second]);
  assert.equal(calls, 1);
  assert.deepEqual(a, { id: 'a' });
  assert.deepEqual(b, { id: 'a' });
});

test('a completed request does not poison the next caller', async () => {
  let calls = 0;
  await dedupeSessionMetadataRequest('k', () => {
    calls += 1;
    return Promise.resolve('first');
  });
  const second = await dedupeSessionMetadataRequest('k', () => {
    calls += 1;
    return Promise.resolve('second');
  });
  assert.equal(calls, 2);
  assert.equal(second, 'second');
});

test('a rejection reaches every joiner and frees the slot', async () => {
  let calls = 0;
  const boom = () => {
    calls += 1;
    return Promise.reject(new Error('down'));
  };
  const results = await Promise.allSettled([
    dedupeSessionMetadataRequest('k', boom),
    dedupeSessionMetadataRequest('k', boom),
  ]);
  assert.equal(calls, 1);
  assert.equal(results.every((r) => r.status === 'rejected'), true);
  await assert.rejects(dedupeSessionMetadataRequest('k', boom), /down/);
  assert.equal(calls, 2);
});

test('keys isolate sessions and epochs', () => {
  assert.equal(metadataRequestKey(3, 's1'), '3:s1');
  assert.notEqual(metadataRequestKey(3, 's1'), metadataRequestKey(3, 's2'));
  assert.notEqual(metadataRequestKey(3, 's1'), metadataRequestKey(4, 's1'));
});
