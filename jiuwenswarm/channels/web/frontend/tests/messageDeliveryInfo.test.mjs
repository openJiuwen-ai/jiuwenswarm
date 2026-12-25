import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { mkdir } from 'node:fs/promises';

await mkdir('node_modules/.cache/message-delivery', { recursive: true });
await build({
  entryPoints: ['src/components/teamArea/MessageDeliveryInfo.tsx'],
  outfile: 'node_modules/.cache/message-delivery/view.mjs', bundle: true,
  platform: 'node', format: 'esm', packages: 'external', jsx: 'automatic',
  plugins: [{ name: 'view-only', setup(builder) {
    builder.onResolve({ filter: /stores\/chatStore|teamOrganization\/conversation|services\/webClient|react-i18next/ }, args => ({ path: args.path, namespace: 'view-stub' }));
    builder.onLoad({ filter: /.*/, namespace: 'view-stub' }, () => ({ contents: `
      export const useChatStore = () => null;
      export const parseConversationKey = () => ({});
      export const ownerTeamSnapshotId = () => undefined;
      export const useOrganizationConversationKey = () => null;
      export const webRequest = (...args) => globalThis.deliveryRequest(...args);
      export const useTranslation = () => ({ t: key => key });
    ` }));
  } }],
});
const { MessageDeliveryDetails, subscribeDelivery, getDeliverySnapshot } = await import('../node_modules/.cache/message-delivery/view.mjs');
const render = (isBroadcast, state, overrides = {}) => renderToStaticMarkup(createElement(MessageDeliveryDetails, {
  event: { isBroadcast, type: isBroadcast ? 'team.message.broadcast' : 'team.message.p2p',
    fromMember: 'alice', toMember: 'bob', ...overrides }, state,
}));

test('only agent exchanges can display a private mode', () => {
  for (const event of [{ fromMember: 'user' }, { toMember: 'user' }, { recipientIsHuman: true },
    { isDisplayProjection: true }, { handoff: {} }, { type: 'team.notification' }, { toMember: undefined }]) {
    assert.equal(render(false, { meta: { private_delivery_mode: 'steer' } }, event), '');
  }
  assert.match(render(false, { meta: { private_delivery_mode: 'steer' } }), /steer/);
});

test('private follow_up remains visibly pending', () => {
  const html = render(false, { is_read: false, meta: { private_delivery_mode: 'follow_up' } });
  assert.match(html, /follow_up/);
  assert.match(html, /team.delivery.pending/);
  assert.doesNotMatch(html, /team.delivery.handled</);
});

test('consumed abort is not reported as confirmed execution stop', () => {
  const html = render(false, { is_read: true, meta: { private_delivery_mode: 'abort' } });
  assert.match(html, /abort/);
  assert.match(html, /team.delivery.handled/);
  assert.doesNotMatch(html, /stopped|completed/);
});

test('hide notifications, default sends and messages without delivery evidence', () => {
  assert.equal(render(false), '');
  for (const meta of [{}, { delivery_source: 'default' }, { delivery_source: 'system' },
    { template: 'task_assigned', private_delivery_mode: 'steer' }, { private_delivery_mode: 'other' }]) {
    assert.equal(render(false, { meta, is_read: true }), '');
  }
});

test('broadcast preserves independent receiver decisions', () => {
  const html = render(true, { meta: { receiver_routed: true, delivery_feedback: {
    alice: { mode: 'steer', handled: true },
    bob: { mode: 'follow_up', handled: false },
    carol: { mode: 'drop', handled: true },
    dana: { mode: 'legacy', handled: false },
  } } });
  for (const value of ['alice', 'bob', 'carol', 'steer', 'follow_up', 'drop']) assert.ok(html.includes(value));
  assert.match(html, /dana: team.delivery.modes.legacy · team.delivery.pending/);
  assert.match(html, /team.delivery.pending/);
});

test('hide ordinary broadcasts and incomplete receiver feedback', () => {
  assert.equal(render(true, { meta: { delivery_feedback: { alice: { mode: 'steer' } } } }), '');
  assert.equal(render(true, { meta: { receiver_routed: true, delivery_feedback: { alice: { handled: true } } } }), '');
});

test('malformed recipient entries leave valid broadcast receipts visible', () => {
  const html = render(true, { meta: { receiver_routed: true, delivery_feedback: {
    missing: null,
    corrupt: ['steer'],
    alice: { mode: 'steer', handled: true },
  } } });
  assert.match(html, /alice.*steer.*team.delivery.handled/);
  assert.doesNotMatch(html, /missing|corrupt/);
});


test('polling caps each cycle, rotates IDs, deduplicates, avoids unchanged notifications and stops on unmount', async () => {
  const originalTimeout = globalThis.setTimeout;
  const originalClear = globalThis.clearTimeout;
  const originalDocument = globalThis.document;
  const timers = new Map();
  let timerId = 0;
  globalThis.setTimeout = callback => { timers.set(++timerId, callback); return timerId; };
  globalThis.clearTimeout = id => timers.delete(id);
  globalThis.document = { visibilityState: 'visible' };
  const requests = [];
  let outcome = 'success';
  globalThis.deliveryRequest = async (_, params) => {
    requests.push(params.message_ids);
    if (outcome === 'error') throw new Error('offline');
    if (outcome === 'missing') return { message_deliveries: [] };
    if (outcome === 'omitted') return {};
    const a = { mode: 'steer', handled: true };
    const b = { handled: false, mode: 'drop' };
    const feedback = requests.length > 3
      ? { bob: b, alice: { handled: true, mode: 'steer' } }
      : { alice: a, bob: b };
    return { message_deliveries: params.message_ids.map(message_id => ({
      message_id, meta: { delivery_feedback: feedback },
    })) };
  };
  let notifications = 0;
  const stops = [];
  const tick = async () => {
    const [id, callback] = timers.entries().next().value;
    timers.delete(id);
    await callback();
  };
  try {
    for (let i = 0; i < 250; i++) stops.push(subscribeDelivery('session', 'team', `m${i}`, () => notifications++));
    stops.push(subscribeDelivery('session', 'team', 'm0', () => notifications++));
    assert.equal(timers.size, 1);
    await tick();
    await tick();
    await tick();
    assert.deepEqual(requests.map(ids => ids.length), [100, 100, 50]);
    assert.equal(new Set(requests.flat()).size, 250);
    const before = notifications;
    await tick();
    assert.equal(notifications, before);
    outcome = 'error';
    await tick();
    assert.ok(notifications > before);
    const firstFailure = notifications;
    await tick(); // Next batch also becomes stale.
    assert.ok(notifications > firstFailure);
    const failed = notifications;
    outcome = 'missing';
    await tick();
    assert.ok(notifications > failed);
    const snapshot = () => getDeliverySnapshot('session', 'team', 'm0');
    assert.equal(snapshot().observation, 'missing');
    assert.deepEqual(snapshot().meta.delivery_feedback.alice, { mode: 'steer', handled: true });
    outcome = 'omitted';
    await tick();
    await tick();
    const missing = notifications;
    await tick();
    assert.equal(notifications, missing);
    assert.equal(snapshot().meta.delivery_feedback.alice.handled, true);
    outcome = 'success';
    await tick();
    assert.ok(notifications > missing);
    await tick();
    await tick();
    assert.equal(snapshot().observation, undefined);
    for (const stop of stops) stop();
    assert.equal(timers.size, 0);
    const stop = subscribeDelivery('session', 'team', 'm0', () => notifications++);
    await tick();
    assert.ok(notifications > before); // Fresh watch has no stale cache.
    stop();
    assert.equal(timers.size, 0);
  } finally {
    for (const stop of stops) stop();
    globalThis.setTimeout = originalTimeout;
    globalThis.clearTimeout = originalClear;
    globalThis.document = originalDocument;
    delete globalThis.deliveryRequest;
  }
});


test('unknown receipt does not imply pending for either message type', () => {
  for (const html of [render(false, { meta: { private_delivery_mode: 'steer' } }), render(true, { meta: { receiver_routed: true, delivery_feedback: { alice: { mode: 'steer' } } } })]) {
    assert.match(html, /team.delivery.unavailable/);
    assert.doesNotMatch(html, /team.delivery.pending/);
  }
});

test('failed refresh marks retained evidence as stale and missing rows remain unknown', () => {
  const html = render(false, { observation: 'error', is_read: true, meta: { private_delivery_mode: 'follow_up' } });
  assert.match(html, /follow_up/);
  assert.match(html, /team.delivery.refreshFailed/);
  assert.equal(render(false, { observation: 'missing', meta: {} }), '');
});
