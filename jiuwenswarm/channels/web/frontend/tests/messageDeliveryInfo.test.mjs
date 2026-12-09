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
      export const webRequest = () => { throw new Error('Unexpected request during view render'); };
      export const useTranslation = () => ({ t: key => key });
    ` }));
  } }],
});
const { MessageDeliveryDetails } = await import('../node_modules/.cache/message-delivery/view.mjs');
const render = (isBroadcast, state) => renderToStaticMarkup(createElement(MessageDeliveryDetails, { event: { isBroadcast }, state }));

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

test('broadcast preserves independent receiver decisions', () => {
  const html = render(true, { meta: { delivery_feedback: {
    alice: { mode: 'steer', handled: true },
    bob: { mode: 'follow_up', handled: false },
    carol: { mode: 'drop', handled: true },
  } } });
  for (const value of ['alice', 'bob', 'carol', 'steer', 'follow_up', 'drop']) assert.ok(html.includes(value));
  assert.match(html, /team.delivery.pending/);
});

test('historical handled broadcasts do not invent steer or drop', () => {
  const html = render(true, { meta: { delivery_feedback: { alice: { handled: true } } } });
  assert.match(html, /team.delivery.unrecorded/);
  assert.doesNotMatch(html, /steer|drop|follow_up/);
});
