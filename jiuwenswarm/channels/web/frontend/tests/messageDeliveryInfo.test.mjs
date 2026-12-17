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
const render = (isBroadcast, state) => renderToStaticMarkup(createElement(MessageDeliveryDetails, { event: { isBroadcast }, state }));

test('private replies to the user show to_user even without a stored mode', () => {
  const event = { type: 'team.message.p2p', fromMember: 'alice', toMember: 'user' };
  const html = renderToStaticMarkup(createElement(MessageDeliveryDetails, { event, state: { meta: {} } }));
  assert.match(html, /team.delivery.requested: to_user/);
  assert.doesNotMatch(html, /noExplicitMode/);
  assert.doesNotMatch(render(false, { meta: {} }), /to_user/);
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

test('notification and default delivery labels are independent of receipt status', () => {
  for (const source of ['system', 'default']) {
    const html = render(false, { meta: { delivery_source: source }, is_read: false });
    assert.ok(html.includes('team.delivery.' + source));
    assert.match(html, /team.delivery.pending/);
  }
  assert.match(render(false, { meta: { template: 'task_assigned' } }), /team.delivery.system/);
});

test('broadcast preserves independent receiver decisions', () => {
  const html = render(true, { meta: { delivery_feedback: {
    alice: { mode: 'steer', handled: true },
    bob: { mode: 'follow_up', handled: false },
    carol: { mode: 'drop', handled: true },
    dana: { mode: 'legacy', handled: false },
  } } });
  for (const value of ['alice', 'bob', 'carol', 'steer', 'follow_up', 'drop']) assert.ok(html.includes(value));
  assert.match(html, /dana: team.delivery.modes.legacy · team.delivery.pending/);
  assert.match(html, /team.delivery.pending/);
});

test('historical handled broadcasts do not invent steer or drop', () => {
  const html = render(true, { meta: { delivery_feedback: { alice: { handled: true } } } });
  assert.match(html, /team.delivery.unrecorded/);
  assert.doesNotMatch(html, /steer|drop|follow_up/);
});

test('malformed recipient entries leave valid broadcast receipts visible', () => {
  const html = render(true, { meta: { delivery_feedback: {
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


test('missing private mode is distinct from loading and does not invent a mode', () => {
  const loading = render(false);
  assert.match(loading, /team.delivery.loading/);
  assert.doesNotMatch(loading, /team.delivery.noExplicitMode/);
  const recorded = render(false, { meta: {}, is_read: true });
  assert.match(recorded, /team.delivery.noExplicitMode/);
  assert.match(recorded, /team.delivery.handled/);
  assert.doesNotMatch(recorded, /steer|follow_up|Jev/);
});

test('unknown receipt does not imply pending for either message type', () => {
  for (const html of [render(false, { meta: {} }), render(true, { meta: { delivery_feedback: { alice: { mode: 'steer' } } } })]) {
    assert.match(html, /team.delivery.unavailable/);
    assert.doesNotMatch(html, /team.delivery.pending/);
  }
});

test('failed refresh marks retained evidence as stale and missing rows remain unknown', () => {
  const html = render(false, { observation: 'error', is_read: true, meta: { private_delivery_mode: 'follow_up' } });
  assert.match(html, /follow_up/);
  assert.match(html, /team.delivery.refreshFailed/);
  assert.match(render(false, { observation: 'missing', meta: {} }), /team.delivery.missingRecord/);
});
