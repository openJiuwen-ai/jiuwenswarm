import assert from 'node:assert/strict';
import test from 'node:test';
import {
  createRequestIdGenerator,
  randomNonce,
} from '../node_modules/.cache/request-id/requestId.mjs';

test('ids keep the req_ prefix and number each request in order', () => {
  const next = createRequestIdGenerator({ now: () => 1000, randomNonce: () => 'abcd1234' });
  const first = next();
  const second = next();
  assert.match(first, /^req_[0-9a-z]+_abcd1234_1$/);
  assert.match(second, /^req_[0-9a-z]+_abcd1234_2$/);
  assert.notEqual(first, second);
});

test('two pages issuing the same request number in the same millisecond do not collide', () => {
  const frozen = () => 1_793_000_000_000;
  for (let page = 0; page < 500; page += 1) {
    const a = createRequestIdGenerator({ now: frozen });
    const b = createRequestIdGenerator({ now: frozen });
    for (let n = 0; n < 5; n += 1) {
      assert.notEqual(a(), b(), 'independent clients must not share an id');
    }
  }
});

test('the same generator never repeats an id even when the clock does not move', () => {
  const next = createRequestIdGenerator({ now: () => 42 });
  const seen = new Set();
  for (let n = 0; n < 1000; n += 1) {
    const id = next();
    assert.equal(seen.has(id), false);
    seen.add(id);
  }
});

test('the random nonce is a fixed-length lowercase base36 token and varies between calls', () => {
  const nonces = new Set();
  for (let n = 0; n < 200; n += 1) {
    const nonce = randomNonce();
    assert.match(nonce, /^[0-9a-z]{8}$/);
    nonces.add(nonce);
  }
  assert.ok(nonces.size > 190, `expected near-unique nonces, got ${nonces.size}/200`);
});

test('ids contain no characters that need escaping in headers or paths', () => {
  const id = createRequestIdGenerator()();
  assert.match(id, /^[A-Za-z0-9_]+$/);
});
