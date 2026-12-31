import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';

const appBase = process.env.TEST_APP_BASE ?? '';
const locale = (language) =>
  JSON.parse(readFileSync(new URL(`../src/i18n/locales/${language}.json`, import.meta.url), 'utf8'));

await i18n.use(initReactI18next).init({
  lng: 'en',
  resources: {
    en: { translation: locale('en') },
    zh: { translation: locale('zh') },
  },
  interpolation: { escapeValue: false },
});
await build({
  stdin: {
    contents:
      "export { REQUEST_EXT_FIELDS } from './src/services/runtimeScope'; export { useChatRoute } from './src/multi-session/routing/useChatRoute'; export { EnterpriseEntry } from './src/EnterpriseEntry'; export { EnterpriseContextSwitcher } from './src/components/SessionSidebar/EnterpriseContextSwitcher'; export { useEnterpriseContext } from './src/services/enterpriseContext';",
    resolveDir: process.cwd(),
    loader: 'tsx',
  },
  bundle: true,
  format: 'esm',
  platform: 'node',
  jsx: 'automatic',
  loader: { '.css': 'empty' },
  external: ['react', 'react/jsx-runtime', 'react-i18next', 'i18next', 'lucide-react'],
  define: { 'import.meta.env': JSON.stringify({ BASE_URL: appBase || '/' }) },
  alias: { 'virtual:login-auth-simulate-provider': './src/auth/simulate/available.ts' },
  outfile: 'node_modules/.cache/enterprise/userEntry.mjs',
});
const { REQUEST_EXT_FIELDS, useChatRoute, EnterpriseEntry, EnterpriseContextSwitcher, useEnterpriseContext } = await import('../node_modules/.cache/enterprise/userEntry.mjs');
const context = { user_id: 'u', group_id: 'g', bot_id: 'b', cluster_id: 'cluster' };

async function render(backend, run, enterprise = true, simulate = false, pathname = '/chat/new?user_id=forged') {
  const dom = new JSDOM('<div id="root"></div>', { url: `http://localhost${appBase}${pathname}` });
  const navigations = [];
  const location = new Proxy({}, {
    get(_target, key) {
      return key === 'replace' ? (url) => navigations.push(url) : Reflect.get(dom.window.location, key);
    },
  });
  const browser = new Proxy(dom.window, {
    get(target, key) {
      return key === 'location' ? location : Reflect.get(target, key, target);
    },
  });
  dom.window.__JIUWENSWARM_EDITION__ = enterprise ? 'enterprise' : 'personal';
  dom.window.__JIUWEN_LOGIN_AUTH_SIMULATE__ = String(simulate);
  Object.assign(globalThis, {
    window: browser,
    HTMLElement: dom.window.HTMLElement,
    document: dom.window.document,
    localStorage: dom.window.localStorage,
    sessionStorage: dom.window.sessionStorage,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  localStorage.setItem('openjiuwen_access_token', 'token');
  sessionStorage.setItem('jiuwenclaw_active_cluster', 'cluster');
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push([url, init]);
    const [status, body] = await backend(url, init);
    return new Response(JSON.stringify(body), { status });
  };
  let enterpriseContext;
  let navigation;
  function Probe() {
    const value = useEnterpriseContext();
    enterpriseContext = value;
    navigation = useChatRoute();
    return React.createElement(
      'div',
      { 'data-testid': 'probe' },
      JSON.stringify(value && { user: value.user, selected: value.selected }),
    );
  }
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => {
      root.render(React.createElement(EnterpriseEntry, null, React.createElement(Probe), React.createElement(EnterpriseContextSwitcher)));
    });
    await run(calls, () => enterpriseContext, navigations, navigation);
  } finally {
    await act(() => root.unmount());
    dom.window.close();
  }
}

function success(url) {
  if (url.endsWith('/auth/me')) return [200, { user_id: 'u', display_name: 'User U' }];
  if (url.endsWith('/agent-contexts')) return [200, { code: 200, data: { contexts: [context] } }];
  return [200, { code: 200 }];
}

test('raw Identity user and Manager context win over query; initial active cluster is posted even if cached', async () => {
  await render(success, (calls) => {
    const value = JSON.parse(document.querySelector('[data-testid="probe"]').textContent);
    assert.equal(value.user.user_id, 'u');
    assert.equal(value.selected.user_id, 'u');
    const active = calls.find(([url]) => url.endsWith('/active-cluster'));
    assert.equal(active[1].method, 'POST');
    assert.deepEqual(JSON.parse(active[1].body), { cluster_id: 'cluster' });
    assert.match(window.location.search, /user_id=u/);
  });
});

test('bootstrap preserves an existing session deep link', async () => {
  await render(success, (_calls, _getContext, navigations) => {
    assert.equal(window.location.pathname, `${appBase}/chat/existing-session`);
    assert.equal(navigations.length, 0);
  }, true, false, '/chat/existing-session');
});

const second = { ...context, bot_id: 'second', cluster_id: 'other' };
const twoAgents = url => url.endsWith('/agent-contexts')
  ? [200, { code: 200, data: { contexts: [context, second] } }]
  : success(url);

for (const replace of [true, false]) {
  test(`session navigation (replace=${replace}) restores the selected Agent on reload`, async () => {
    let link;
    await render(twoAgents, async (_, getContext, _redirects, { navigate }) => {
      assert.equal(getContext().selected.bot_id, second.bot_id);
      await act(() => navigate({ kind: 'chat-session', sessionId: 'history' }, { replace }));
      assert.deepEqual(Object.fromEntries(new URLSearchParams(window.location.search)), second);
      link = window.location.pathname.slice(appBase.length) + window.location.search;
    }, true, false, '/chat/new?bot_id=second&unrelated=discard');
    await render(twoAgents, (_, getContext) => {
      assert.equal(getContext().selected.bot_id, second.bot_id);
      assert.equal(window.location.pathname, `${appBase}/chat/history`);
    }, true, false, link);
  });
}

test('ambiguous or revoked links wait for an explicit Agent before mounting the conversation', async () => {
  for (const query of ['', '?bot_id=revoked', '?bot_id=second&group_id=other']) {
    await render(twoAgents, (calls, getContext, redirects) => {
      assert.equal(getContext(), undefined);
      assert.ok(!calls.some(([url]) => url.endsWith('/active-cluster')));
      assert.deepEqual(redirects, []);
      assert.equal(
        document.querySelector('[data-testid="enterprise-entry-reason"]').textContent,
        i18n.t(query ? 'enterpriseEntry.unavailable' : 'enterpriseEntry.ambiguous'),
      );
      document.querySelector('[data-testid="enterprise-entry-agent"][data-variant="second"]').click();
      const target = new URL(redirects[0], window.location.origin);
      assert.equal(target.pathname, `${appBase}/chat/history`);
      assert.deepEqual(Object.fromEntries(target.searchParams), second);
    }, true, false, '/chat/history' + query);
  }
});

test('the picker localizes only the reserved group and preserves same-name Agent identities', async () => {
  const unassigned = { ...context, group_id: '__none__', group_name: '无组织', agent_name: 'Atlas' };
  const named = { ...context, group_name: '无组织', agent_name: 'Atlas' };
  await render((url) => url.endsWith('/agent-contexts')
    ? [200, { code: 200, data: { contexts: [unassigned, named] } }]
    : success(url), async (calls, _context, redirects) => {
    const agents = document.querySelectorAll('[data-testid="enterprise-entry-agent"]');
    assert.equal(agents.length, 2);
    assert.match(agents[0].textContent, /Atlas \| No organization/);
    assert.match(agents[1].textContent, /Atlas \| 无组织/);
    const requests = calls.length;
    try {
      await act(async () => { await i18n.changeLanguage('zh'); });
      assert.match(agents[0].textContent, /Atlas \| 无组织/);
      assert.equal(document.querySelector('[data-testid="enterprise-entry-reason"]').textContent,
        i18n.t('enterpriseEntry.ambiguous'));
      assert.equal(calls.length, requests);
      agents[1].click();
      assert.deepEqual(Object.fromEntries(new URL(redirects[0], window.location.origin).searchParams), context);
    } finally {
      await act(async () => { await i18n.changeLanguage('en'); });
    }
  }, true, false, '/chat/history?bot_id=b');
});

test('legacy Agent selection preserves allowed launch fields without carrying credentials or a different identity', async () => {
  REQUEST_EXT_FIELDS.push({ name: 'orgCode' }, { name: 'Authorization' });
  try {
    for (const suffix of ['', '&bot_id=revoked', '&cluster_id=revoked']) {
      await render(twoAgents, (_calls, _context, redirects) => {
        document.querySelector('[data-testid="enterprise-entry-agent"][data-variant="second"]').click();
        const target = new URL(redirects[0], window.location.origin);
        assert.deepEqual(Object.fromEntries(target.searchParams), suffix ? second : { ...second, orgCode: '001' });
      }, true, false, '/chat/history?orgCode=001&Authorization=private&unrelated=ignore' + suffix);
    }
  } finally {
    REQUEST_EXT_FIELDS.splice(-2);
  }
});

test('personal navigation still writes just the session path', async () => {
  await render(success, async (_, _context, _redirects, { navigate }) => {
    await act(() => navigate({ kind: 'chat-session', sessionId: 'history' }));
    assert.equal(window.location.search, '');
  }, false);
});

test('Agent context carries the selected template skill-publish flag', async () => {
  const flagged = { ...context, allow_skill_publish: true };
  await render((url) => url.endsWith('/agent-contexts')
    ? [200, { code: 200, data: { contexts: [flagged] } }]
    : success(url), (_calls, getContext) => {
    assert.equal(getContext().selected.allow_skill_publish, true);
  });
});

test('only the reserved organization name follows the interface language', async () => {
  const unassigned = { ...context, group_id: '__none__', group_name: '无组织' };
  const realGroup = { ...context, group_name: '无组织' };
  await render((url) => url.endsWith('/agent-contexts')
    ? [200, { code: 200, data: { contexts: [unassigned, realGroup] } }]
    : success(url), async (calls, getContext) => {
    const requests = calls.length;
    try {
      for (const [language, expected] of [['en', 'No organization'], ['zh', '无组织'], ['en', 'No organization']]) {
        await act(async () => { await i18n.changeLanguage(language); });
        const { selected, contexts } = getContext();
        assert.equal(selected, contexts[0]);
        assert.equal(selected.group_id, '__none__');
        assert.equal(selected.group_name, expected);
        assert.equal(contexts[1].group_name, '无组织');
      }
      assert.equal(calls.length, requests);
    } finally {
      await act(async () => { await i18n.changeLanguage('en'); });
    }
  });
});

for (const pathname of ['/chat/existing-session?bot_id=b', '/chat/new']) {
  test(`Agent switch from ${pathname} opens a new conversation with the target identity`, async () => {
    const target = { user_id: 'u', group_id: 'g2', bot_id: 'b2', cluster_id: 'cluster2' };
    await render((url) => url.endsWith('/agent-contexts')
      ? [200, { code: 200, data: { contexts: [context, target] } }]
      : success(url), async (calls, getContext, navigations) => {
      await act(async () => {
        getContext().onContextChange(['b2', 'g2', 'u', 'cluster2'].join('\u0001'));
      });
      assert.equal(navigations.length, 1);
      const destination = new URL(navigations[0], 'http://localhost');
      assert.equal(destination.pathname, `${appBase}/chat/new`);
      for (const [key, value] of Object.entries(target)) assert.equal(destination.searchParams.get(key), value);
      assert.equal(destination.searchParams.get('debug_context'), null);
      const active = calls.filter(([url]) => url.endsWith('/active-cluster')).at(-1);
      assert.deepEqual(JSON.parse(active[1].body), { cluster_id: 'cluster2' });
    }, true, false, pathname);
  });
}

test('failed Agent switch preserves the current conversation and exposes the error', async () => {
  const target = { user_id: 'u', group_id: 'g2', bot_id: 'b2', cluster_id: 'cluster2' };
  await render((url, init) => {
    if (url.endsWith('/agent-contexts')) return [200, { code: 200, data: { contexts: [context, target] } }];
    if (url.endsWith('/active-cluster') && JSON.parse(init.body).cluster_id === 'cluster2') return [503, {}];
    return success(url);
  }, async (_calls, getContext, navigations) => {
    await act(async () => {
      getContext().onContextChange(['b2', 'g2', 'u', 'cluster2'].join('\u0001'));
    });
    assert.equal(navigations.length, 0);
    assert.equal(window.location.pathname, `${appBase}/chat/existing-session`);
    assert.ok(getContext().contextError);
    assert.equal(getContext().contextSwitching, false);
  }, true, false, '/chat/existing-session?bot_id=b');
});

test('custom context requires all four identity fields', async () => {
  await render(success, async (_calls, getContext, navigations) => {
    await act(async () => {
      getContext().onCustomContextApply({ botId: 'b', groupId: '', userId: 'u', clusterId: 'cluster' });
    });
    assert.equal(navigations.length, 0);
    assert.equal(
      getContext().contextError,
      'bot_id, group_id, user_id and cluster_id are required',
    );
  }, true, false, '/chat/existing-session');
});

test('Identity outage does not turn URL identity into a logged-in user', async () => {
  await render(
    () => [503, {}],
    () => {
      assert.equal(document.querySelector('[data-testid="probe"]'), null);
      assert.ok(document.querySelector('[data-testid="enterprise-entry-retry"]'));
      assert.ok(document.querySelector('[data-testid="enterprise-entry-login"]'));
    },
  );
});

test('no authorized context shows the original grant hint', async () => {
  await render(
    (url) => (url.endsWith('/agent-contexts') ? [200, { code: 200, data: { contexts: [] } }] : success(url)),
    () => {
      assert.equal(document.querySelector('[data-testid="probe"]'), null);
      assert.equal(document.querySelector('[data-testid="enterprise-entry-search"]'), null);
      assert.equal(document.querySelector('[data-testid="enterprise-entry-reason"]'), null);
      assert.match(
        document.querySelector('[data-testid="enterprise-entry-status"]').textContent,
        /grant access in the Manager console/i,
      );
      assert.match(
        document.querySelector('[data-testid="enterprise-entry-title"]').textContent,
        /No Agent Available/i,
      );
    },
  );
});

test('personal edition renders without Identity or Manager calls', async () => {
  await render(
    () => {
      throw new Error('enterprise request');
    },
    (calls) => {
      assert.ok(document.querySelector('[data-testid="probe"]'));
      assert.equal(calls.length, 0);
    },
    false,
  );
});

test('dev-stable simulated enterprise login needs neither Identity nor Manager', async () => {
  await render(
    () => { throw new Error('unexpected authentication dependency'); },
    (calls) => {
      const value = JSON.parse(document.querySelector('[data-testid="probe"]').textContent);
      assert.equal(value.selected.user_id, 'forged');
      assert.equal(calls.length, 0);
    },
    true,
    true,
  );
});

test('reopening the Agent picker in an existing chat discovers a new grant without switching sessions', async () => {
  const added = { ...context, bot_id: 'new-bot', agent_name: 'New Agent' };
  let contexts = [context];
  let available = true;
  await render(url => {
    if (!url.endsWith('/agent-contexts')) return success(url);
    return available ? [200, { code: 200, data: { contexts } }] : [503, { message: 'Unavailable' }];
  }, async (calls, getContext, navigations) => {
    const click = testId => act(async () => document.querySelector(`[data-testid="${testId}"]`).click());
    const toggle = () => click('session-sidebar-editable-combobox-toggle');
    const labels = () => [...document.querySelectorAll('[role="option"]')].map(node => node.textContent);
    await click('session-sidebar-enterprise-context-button');
    await toggle();
    assert.equal(labels().length, 1);
    await toggle();
    contexts = [context, added];
    await toggle();
    assert.ok(labels().some(label => label.includes('New Agent')), JSON.stringify(labels()));
    assert.equal(getContext().selected.bot_id, context.bot_id);
    assert.equal(window.location.pathname, `${appBase}/chat/existing-session`);
    assert.equal(calls.filter(([url]) => url.endsWith('/active-cluster')).length, 1);
    assert.deepEqual(navigations, []);
    await toggle();
    available = false;
    await toggle();
    assert.ok(labels().some(label => label.includes('New Agent')));
    await act(async () => document.querySelectorAll('[role="option"]')[1].click());
    assert.equal(navigations.length, 1);
    assert.equal(new URL(navigations[0], window.location.origin).searchParams.get('bot_id'), added.bot_id);
  }, true, false, '/chat/existing-session');
});

test('a late reply from a closed Agent picker cannot replace the newly opened list', async () => {
  let finishFirstOpen;
  let requests = 0;
  const added = { ...context, bot_id: 'late-grant' };
  await render(url => {
    if (!url.endsWith('/agent-contexts')) return success(url);
    requests += 1;
    if (requests === 2) return new Promise(resolve => { finishFirstOpen = () => resolve(success(url)); });
    if (requests === 3) return [200, { code: 200, data: { contexts: [context, added] } }];
    return success(url);
  }, async (_calls, getContext) => {
    const click = testId => act(async () => document.querySelector(`[data-testid="${testId}"]`).click());
    await click('session-sidebar-enterprise-context-button');
    const toggle = () => click('session-sidebar-editable-combobox-toggle');
    await toggle();
    await toggle();
    await toggle();
    assert.equal(getContext().contexts.length, 2);
    await act(async () => { finishFirstOpen(); });
    assert.equal(getContext().contexts[1].bot_id, added.bot_id);
    assert.equal(getContext().selected.bot_id, context.bot_id);
  });
});
