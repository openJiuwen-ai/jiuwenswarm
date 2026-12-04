import assert from 'node:assert/strict';
import test from 'node:test';
import { JSDOM } from 'jsdom';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';

test('Stop routes by the selected team session when the control plane has one', async (t) => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  dom.window.__JIUWENSWARM_EDITION__ = 'enterprise';
  const browserGlobals = {
    window: dom.window,
    document: dom.window.document,
    localStorage: dom.window.localStorage,
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  const descriptors = new Map();
  for (const [name, value] of Object.entries(browserGlobals)) {
    descriptors.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }

  const root = createRoot(document.getElementById('root'));
  t.after(async () => {
    await act(async () => root.unmount());
    for (const [name, descriptor] of descriptors) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
    dom.window.close();
  });

  const teams = [
    { team_id: 'alpha-id', team_name: 'alpha', team_session_id: 'alpha-owner-session', status: 'running' },
    { team_id: 'beta-id', team_name: 'beta', team_session_id: '', status: 'creating' },
  ];
  const sessions = [
    { session_id: 'alpha-history', team_name: 'alpha', title: 'Alpha history', mode: 'team' },
    { session_id: 'beta-history', team_name: 'beta', title: 'Beta history', mode: 'team' },
  ];
  const stopRequests = [];
  const ok = (data) => Response.json({ ok: true, data });
  t.mock.method(globalThis, 'fetch', async (url, request) => {
    const { pathname } = new URL(url, dom.window.location.href);
    switch (pathname) {
      case '/gateway-api/v1/connection/status': return ok({ agent_ready: true });
      case '/gateway-api/v1/sessions': return ok({ sessions });
      case '/gateway-api/v1/teams': return ok({ teams });
      case '/gateway-api/v1/teams/quota': return ok({ teams: { used: 2, limit: 3, default: 6 } });
      case '/gateway-api/v1/teams/actions/stop': {
        const body = JSON.parse(request.body);
        stopRequests.push({ method: request.method, body, sessionHeader: request.headers['X-Session-Id'] });
        const team = teams.find((candidate) => candidate.team_id === body.team_id);
        team.status = 'stopped';
        return ok({ team, runtime_stopped: true });
      }
      default: throw new Error(`Unexpected HTTP request ${pathname}`);
    }
  });

  const { TeamPanel } = await import('../node_modules/.cache/team-management/TeamPanel.mjs');
  await act(async () => root.render(createElement(TeamPanel)));
  for (const team of teams) {
    const button = document.querySelector(
      `[data-testid="team-panel-stop-button"][data-variant="${team.team_id}"]`,
    );
    assert.ok(button);
    await act(async () => button.click());
  }
  assert.deepEqual(stopRequests, [
    {
      method: 'POST',
      body: { team_id: 'alpha-id', session_id: 'alpha-owner-session' },
      sessionHeader: 'alpha-owner-session',
    },
    { method: 'POST', body: { team_id: 'beta-id' }, sessionHeader: undefined },
  ]);
});
