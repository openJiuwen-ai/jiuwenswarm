import assert from 'node:assert/strict';
import test from 'node:test';

import { isLocalDesktop } from '../node_modules/.cache/desktop-e14/edition.mjs';
import { getWebTransport } from '../node_modules/.cache/desktop-e14/utils/env.mjs';
import { desktopSessionTarget } from '../node_modules/.cache/desktop-e14/multi-session/state/desktopSession.mjs';

test('local desktop mode forces WebSocket transport and stamps desktop session targets', () => {
  const originalWindow = globalThis.window;
  try {
    globalThis.window = {
      __JIUWEN_WEB_TRANSPORT__: 'http',
      __JIUWENSWARM_EDITION__: 'enterprise',
    };
    const agentRuntime = {
      mode: 'agent',
      agentSelectionIntent: { kind: 'select', id: 'demo-expert', runtimeTemplateId: 'custom-engine' },
    };
    const teamRuntime = {
      mode: 'team',
      agentGroupSelectionIntent: { kind: 'select', id: 'expert-team-1' },
    };

    assert.equal(isLocalDesktop(), false);
    assert.equal(getWebTransport(), 'http');
    assert.deepEqual(desktopSessionTarget(agentRuntime), {});
    assert.deepEqual(desktopSessionTarget(teamRuntime), {});

    globalThis.window.__WORKSWARM_HYBRID_LOCAL__ = true;
    assert.equal(isLocalDesktop(), true);
    assert.equal(getWebTransport(), 'websocket');
    assert.deepEqual(desktopSessionTarget(agentRuntime), { desktop_engine: 'custom-engine' });
    assert.deepEqual(desktopSessionTarget(teamRuntime), { desktop_expert_group: 'expert-team-1' });
    assert.deepEqual(
      desktopSessionTarget({ mode: 'agent', agentSelectionIntent: { kind: 'clear' } }),
      {},
    );
    assert.deepEqual(desktopSessionTarget(null), {});

    globalThis.window.__WORKSWARM_HYBRID_LOCAL__ = false;
    assert.equal(isLocalDesktop(), false);
    assert.equal(getWebTransport(), 'http');
    assert.deepEqual(desktopSessionTarget(teamRuntime), {});
  } finally {
    globalThis.window = originalWindow;
  }
});
