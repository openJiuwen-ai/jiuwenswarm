import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { build } from 'esbuild';
import { JSDOM } from 'jsdom';
import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';

// jsdom 必须在 react-dom 首次加载前挂到全局，否则 React 的事件系统不挂文档监听器。
const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/chat' });
Object.assign(globalThis, {
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  HTMLElement: dom.window.HTMLElement,
  IS_REACT_ACT_ENVIRONMENT: true,
});
// Node < 21 没有全局 navigator，react-dom 在模块加载阶段会直接读取它。
Object.defineProperty(globalThis, 'navigator', { value: dom.window.navigator, configurable: true });
const React = await import('react');
const { act } = React;
const { createRoot } = await import('react-dom/client');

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
    contents: [
      "export { EnterpriseContextSwitcher } from './src/components/SessionSidebar/EnterpriseContextSwitcher';",
      "export { EnterpriseContext } from './src/services/enterpriseContext';",
    ].join('\n'),
    resolveDir: process.cwd(),
    loader: 'tsx',
  },
  bundle: true,
  format: 'esm',
  platform: 'node',
  jsx: 'automatic',
  loader: { '.css': 'empty' },
  external: ['react', 'react/jsx-runtime', 'react-i18next', 'i18next'],
  define: { 'import.meta.env': JSON.stringify({ BASE_URL: '/' }) },
  outfile: 'node_modules/.cache/enterprise-context-switcher/switcher.mjs',
});

const { EnterpriseContextSwitcher, EnterpriseContext } = await import(
  '../node_modules/.cache/enterprise-context-switcher/switcher.mjs'
);

const contextA = {
  bot_id: 'bot-a', group_id: 'group-a', user_id: 'u', cluster_id: 'cluster-a',
  cluster_name: 'Cluster A', group_name: 'Group A', agent_name: 'Agent A',
};
const contextB = {
  bot_id: 'bot-b', group_id: 'group-b', user_id: 'u', cluster_id: 'cluster-b',
  cluster_name: 'Cluster B', group_name: 'Group B', agent_name: 'Agent B',
};
const contextKey = (item) => [item.bot_id, item.group_id, item.user_id, item.cluster_id].join('\u0001');

function contextValue(overrides = {}) {
  return {
    user: { user_id: 'u', display_name: 'User U' },
    contexts: [contextA, contextB],
    selected: contextA,
    contextError: '',
    contextSwitching: false,
    onContextChange: () => {},
    onCustomContextApply: () => {},
    onLogout: () => {},
    ...overrides,
  };
}

async function render(value) {
  const container = document.createElement('div');
  document.body.append(container);
  const root = createRoot(container);
  const rerender = async (next) => {
    await act(async () => {
      root.render(React.createElement(
        EnterpriseContext.Provider,
        { value: next },
        React.createElement(EnterpriseContextSwitcher),
      ));
    });
  };
  await rerender(value);
  return {
    rerender,
    async unmount() {
      await act(() => root.unmount());
      container.remove();
    },
  };
}

function click(element) {
  return act(async () => {
    element.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
  });
}

function setInputValue(input, value) {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  setter.call(input, value);
  input.dispatchEvent(new window.Event('input', { bubbles: true }));
}

function focusOut(input) {
  input.dispatchEvent(new window.Event('focusout', { bubbles: true }));
}

async function openPopover() {
  await click(document.querySelector('[data-testid="session-sidebar-enterprise-context-button"]'));
}

test('context label joins agent, group and cluster', async () => {
  const view = await render(contextValue());
  try {
    await openPopover();
    const input = document.querySelector('[data-testid="session-sidebar-editable-combobox-input"]');
    assert.equal(input.value, 'Agent A | Group A | Cluster A');
  } finally {
    await view.unmount();
  }
});

test('custom mode keeps typed values when parent context state changes', async () => {
  const view = await render(contextValue());
  try {
    await openPopover();
    await click(document.querySelector('[data-testid="session-sidebar-enterprise-context-mode-custom"]'));

    const botInput = document.querySelector('[data-testid="session-sidebar-enterprise-context-bot-id"]');
    const clusterInput = document.querySelector('[data-testid="session-sidebar-enterprise-context-cluster-id"]');
    assert.equal(botInput.value, 'bot-a');
    assert.equal(clusterInput.value, 'cluster-a');

    await act(async () => { setInputValue(botInput, 'bot-typed'); });
    await act(async () => { setInputValue(clusterInput, 'cluster-typed'); });

    // 父级 contextError 变化会重建 enterprise 对象，但不应覆盖用户正在填写的输入。
    await view.rerender(contextValue({ contextError: 'required' }));

    const error = document.querySelector('[data-testid="session-sidebar-enterprise-context-error"]');
    assert.match(error.textContent, /required/);
    assert.equal(
      document.querySelector('[data-testid="session-sidebar-enterprise-context-bot-id"]').value,
      'bot-typed',
    );
    assert.equal(
      document.querySelector('[data-testid="session-sidebar-enterprise-context-cluster-id"]').value,
      'cluster-typed',
    );
  } finally {
    await view.unmount();
  }
});

test('select mode rejects free text and keeps the current selection', async () => {
  const calls = [];
  const view = await render(contextValue({ onContextChange: (key) => calls.push(key) }));
  try {
    await openPopover();
    const input = document.querySelector('[data-testid="session-sidebar-editable-combobox-input"]');
    await act(async () => { setInputValue(input, 'missing agent'); });
    await act(async () => { focusOut(input); });

    assert.deepEqual(calls, []);
    assert.equal(
      document.querySelector('[data-testid="session-sidebar-editable-combobox-input"]').value,
      'Agent A | Group A | Cluster A',
    );
  } finally {
    await view.unmount();
  }
});

test('select mode commits an exact context label', async () => {
  const calls = [];
  const view = await render(contextValue({ onContextChange: (key) => calls.push(key) }));
  try {
    await openPopover();
    const input = document.querySelector('[data-testid="session-sidebar-editable-combobox-input"]');
    await act(async () => { setInputValue(input, 'Agent B | Group B | Cluster B'); });
    await act(async () => { focusOut(input); });

    assert.deepEqual(calls, [contextKey(contextB)]);
  } finally {
    await view.unmount();
  }
});
