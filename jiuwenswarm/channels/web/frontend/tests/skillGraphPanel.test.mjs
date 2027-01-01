import assert from 'node:assert/strict';
import test from 'node:test';
import { JSDOM } from 'jsdom';
import { act, createElement, createRef } from 'react';
import { createInstance } from 'i18next';
import { I18nextProvider } from 'react-i18next';

const select = (container, id) => container.querySelector(`[data-testid="${id}"]`);
const nodeIds = (container) => Array.from(
  container.querySelectorAll('[data-testid="skill-graph-panel-node"]'),
  (node) => node.dataset.variant,
).sort();
const retrievalStatus = {
  enabled: false, index_enabled: false, candidate_scale: 'small',
  estimated_candidate_tokens: 0, candidate_budget_tokens: 1024, effective_strategy: 'legacy',
  index_recommended: false, layout: 'flat', index_state: 'missing', build_supported: false,
  build_status: 'disabled', build_progress: 0, build_message: '', build_error: '', build_id: '',
  index_exists: false, indexed_count: 0, searchable_count: 0, profile_scope: 'default',
  profile_session_id: '', profile_model_name: '', pinned_index_revision: '', profile_recovery_error: '',
};

async function setup(t, request) {
  const dom = new JSDOM('<main></main>', { url: 'http://localhost/', pretendToBeVisual: true });
  const { window } = dom;
  class ResizeObserver {
    observe() {}
    disconnect() {}
  }
  class IntersectionObserverStub {
    static instances = [];
    constructor(callback) {
      this.callback = callback;
      this.observed = [];
      this.disconnected = false;
      IntersectionObserverStub.instances.push(this);
    }
    observe(el) { this.observed.push(el); }
    disconnect() { this.disconnected = true; }
    emit(isIntersecting) { this.callback([{ isIntersecting }], this); }
  }
  // 组件 rAF 循环改为手动计数：不真跑帧循环（canvas ctx 已 mock null），只用
  // 调用次数验证 B-L6 的可见性门控（暂停/恢复/卸载断开）。
  const rafQueue = [];
  const cancelCalls = [];
  t.mock.method(window, 'requestAnimationFrame', (callback) => { rafQueue.push(callback); return rafQueue.length; });
  t.mock.method(window, 'cancelAnimationFrame', (handle) => { cancelCalls.push(handle); });
  for (const [name, value] of Object.entries({
    window, document: window.document, IS_REACT_ACT_ENVIRONMENT: true, ResizeObserver,
    IntersectionObserver: IntersectionObserverStub,
  })) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
    t.after(() => {
      if (previous) Object.defineProperty(globalThis, name, previous);
      else delete globalThis[name];
    });
  }
  const { createRoot } = await import('react-dom/client');
  const { SkillGraphTab, useRetrievalIndexBuild, webClient } = await import('../node_modules/.cache/skill-graph-panel/panel.mjs');
  t.mock.method(window.HTMLCanvasElement.prototype, 'getContext', () => null);
  t.mock.method(webClient, 'request', request);

  const i18n = createInstance();
  await i18n.init({ lng: 'en', resources: { en: { translation: {} } } });
  const container = window.document.querySelector('main');
  const root = createRoot(container);
  const messages = [];
  const graphRef = createRef();
  function View({ enabled }) {
    const { startRetrievalIndexBuild } = useRetrievalIndexBuild({
      isConnected: true,
      withSession: (params = {}) => params,
      showMessage: (variant, message) => messages.push([variant, message]),
    });
    return createElement(SkillGraphTab, {
      isActive: true,
      isConnected: true,
      symphonyEnabled: enabled,
      symphonyEnabledDraft: enabled,
      symphonySaving: false,
      skillGraphPanelRef: graphRef,
      onStartRetrievalIndexBuild: startRetrievalIndexBuild,
    });
  }
  return {
    container,
    messages,
    rafQueue,
    cancelCalls,
    IntersectionObserverStub,
    getPanel: () => graphRef.current,
    render: (enabled) => act(async () => {
      root.render(createElement(I18nextProvider, { i18n }, createElement(View, { enabled })));
    }),
    dispose: async () => {
      await act(async () => root.unmount());
      window.close();
    },
  };
}

test('opening the graph with orchestration disabled is quiet and keeps the build controls unavailable', async (t) => {
  const calls = [];
  const app = await setup(t, async (method) => {
    calls.push(method);
    if (method === 'skills.graph.get') throw new Error('Symphony orchestration is disabled');
    return { success: true, enabled: false };
  });
  try {
    await app.render(false);
    assert.deepEqual(calls, []);
    assert.equal(select(app.container, 'skill-graph-panel-error'), null);
    assert.equal(select(app.container, 'skill-graph-panel-action-incremental-build').disabled, true);
    assert.equal(app.getPanel().refresh(), false);
  } finally {
    await app.dispose();
  }
});

test('restoring the graph and polling idle or active builds request progress only', async (t) => {
  const statusCalls = [];
  const app = await setup(t, async (method, params, options) => {
    if (method === 'skills.graph.status') statusCalls.push({ params, signal: options.signal });
    if (method === 'skills.retrieval.status') return retrievalStatus;
    return { success: true };
  });
  try {
    await app.render(true);
    assert.ok(statusCalls.some(({ signal }) => signal), 'restore request');
    assert.ok(statusCalls.some(({ signal }) => !signal), 'idle poll');
    const initialCalls = statusCalls.length;
    await act(async () => app.getPanel().startIncrementalBuild());
    assert.ok(statusCalls.length > initialCalls, 'active build poll');
    for (const { params } of statusCalls) assert.deepEqual(params, { progress_only: true });
  } finally {
    await app.dispose();
  }
});

test('a graph build can start when enabling orchestration with retrieval disabled', async (t) => {
  const calls = [];
  const app = await setup(t, async (method) => {
    calls.push(method);
    if (method === 'skills.retrieval.status') {
      return retrievalStatus;
    }
    return { success: true, build_progress: { status: 'running' } };
  });
  try {
    await app.render(false);
    await act(async () => app.getPanel().startIncrementalBuild());
    await app.render(true);
    assert.equal(calls.filter((method) => method === 'skills.graph.build').length, 1);
    assert.ok(calls.includes('skills.graph.status'));
    assert.ok(calls.includes('skills.retrieval.status'));
    assert.ok(!calls.includes('skills.retrieval.index_build'));
    assert.deepEqual(app.messages, []);
  } finally {
    await app.dispose();
  }
});

for (const [button, force] of [['incremental-build', false], ['full-rebuild', true]]) {
  test(`a small inventory skips retrieval when the graph accepts ${button}`, async (t) => {
    const calls = [];
    const app = await setup(t, async (method, params) => {
      calls.push([method, params]);
      if (method === 'skills.retrieval.status') {
        return { ...retrievalStatus, enabled: true, effective_strategy: 'small_full', build_status: 'idle' };
      }
      return { success: true };
    });
    try {
      await app.render(true);
      await act(async () => select(app.container, `skill-graph-panel-action-${button}`).click());
      assert.deepEqual(calls.filter(([method]) => method === 'skills.graph.build'), [['skills.graph.build', { force }]]);
      assert.ok(calls.some(([method]) => method === 'skills.retrieval.status'));
      assert.ok(!calls.some(([method]) => method === 'skills.retrieval.index_build'));
      assert.deepEqual(app.messages, []);
    } finally {
      await app.dispose();
    }
  });
}

test('a supported retrieval build starts when the server did not recommend an index', async (t) => {
  const indexBuildRequests = [];
  const app = await setup(t, async (method, params) => {
    if (method === 'skills.retrieval.status') {
      return {
        ...retrievalStatus,
        enabled: true, candidate_scale: 'large', effective_strategy: 'large_flat',
        build_supported: true, build_status: 'idle',
      };
    }
    if (method === 'skills.retrieval.index_build') {
      indexBuildRequests.push(params);
      return { success: true, build_id: 'build-1' };
    }
    return { success: true, build_progress: { status: 'running' } };
  });
  try {
    await app.render(true);
    await act(async () => app.getPanel().startIncrementalBuild());
    assert.deepEqual(indexBuildRequests, [{ force: false, source: 'web' }]);
    assert.deepEqual(app.messages, [['success', 'skills.retrieval.buildStarted']]);
  } finally {
    await app.dispose();
  }
});

test('a real graph read failure remains visible when orchestration is enabled', async (t) => {
  const app = await setup(t, async (method) => {
    if (method === 'skills.graph.get') throw new Error('graph read failed');
    return { success: true };
  });
  try {
    await app.render(true);
    assert.equal(select(app.container, 'skill-graph-panel-error-text').textContent, 'graph read failed');
  } finally {
    await app.dispose();
  }
});

test('the skill list includes isolated skills while the canvas shows filtered relationships', async (t) => {
  const app = await setup(t, async () => ({
    success: true,
    orchestration_min_edge_confidence: 0.5,
    skills: [{ id: 'upstream' }, { id: 'downstream' }, { id: 'isolated' }],
    graph: {
      edges: [{ source: 'upstream', target: 'downstream', type: 'can_feed', confidence: 0.8 }],
    },
  }));
  const { container } = app;
  const search = 'skill-graph-panel-search-input';
  const slider = 'skill-graph-panel-min-confidence-slider';
  async function changeInput(id, value) {
    const input = select(container, id);
    const { defaultView: window } = container.ownerDocument;
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(input, value);
      input.dispatchEvent(new window.Event('input', { bubbles: true }));
    });
  }
  try {
    await app.render(true);
    assert.deepEqual(nodeIds(container), ['skill:downstream', 'skill:isolated', 'skill:upstream']);
    assert.equal(select(container, 'skill-graph-panel-stats-skill-count').querySelector('strong').textContent, '2');
    assert.equal(select(container, 'skill-graph-panel-stats-edge-count').querySelector('strong').textContent, '1');
    await act(async () => container.querySelector('[data-variant="skill:isolated"]').click());
    assert.equal(select(container, 'skill-graph-panel-detail-title').textContent, 'isolated');
    assert.ok(select(container, 'skill-graph-panel-related-empty'));

    await changeInput(search, 'upstream');
    assert.deepEqual(nodeIds(container), ['skill:upstream']);
    assert.equal(select(container, 'skill-graph-panel-stats-skill-count').querySelector('strong').textContent, '2');
    assert.equal(select(container, 'skill-graph-panel-detail-title'), null);
    await act(async () => container.querySelector('[data-variant="skill:upstream"]').click());
    assert.equal(select(container, 'skill-graph-panel-detail-out-degree').querySelector('strong').textContent, '1');

    await changeInput(slider, '0.9');
    assert.deepEqual(nodeIds(container), ['skill:upstream']);
    assert.ok(select(container, 'skill-graph-panel-empty-filtered'));
    assert.equal(select(container, 'skill-graph-panel-detail-title').textContent, 'upstream');
    assert.equal(select(container, 'skill-graph-panel-detail-out-degree').querySelector('strong').textContent, '0');

    await changeInput(slider, '0.8');
    assert.equal(select(container, 'skill-graph-panel-detail-out-degree').querySelector('strong').textContent, '1');
    await changeInput(search, 'isolated');
    assert.deepEqual(nodeIds(container), ['skill:isolated']);
    assert.ok(select(container, 'skill-graph-panel-empty-filtered'));
  } finally {
    await app.dispose();
  }
});

test('a graph with no relationships lists every skill and shows an empty canvas', async (t) => {
  const nodes = Array.from({ length: 81 }, (_, index) => ({ id: `skill:isolated-${index}` }));
  const app = await setup(t, async () => ({
    success: true,
    graph: { nodes, edges: [] },
  }));
  try {
    await app.render(true);
    assert.deepEqual(nodeIds(app.container), nodes.map((node) => node.id).sort());
    assert.ok(select(app.container, 'skill-graph-panel-empty-filtered'));
    assert.equal(select(app.container, 'skill-graph-panel-empty-graph'), null);
  } finally {
    await app.dispose();
  }
});

test('the render loop pauses when the canvas is hidden and resumes when it becomes visible', async (t) => {
  const app = await setup(t, async () => ({
    success: true,
    orchestration_min_edge_confidence: 0.5,
    skills: [{ id: 'upstream' }, { id: 'downstream' }],
    graph: { edges: [{ source: 'upstream', target: 'downstream', type: 'can_feed', confidence: 0.8 }] },
  }));
  const { IntersectionObserverStub, rafQueue, cancelCalls } = app;
  try {
    await app.render(true);
    assert.equal(IntersectionObserverStub.instances.length, 1, 'one visibility observer is wired');
    const observer = IntersectionObserverStub.instances[0];
    assert.deepEqual(observer.observed, [app.container.querySelector('canvas')], 'observer watches the canvas');
    assert.ok(rafQueue.length >= 1, 'render loop starts while visible');

    observer.emit(false);
    assert.equal(cancelCalls.length, 1, 'leaving the panel stops the rAF loop');
    const afterStop = rafQueue.length;

    observer.emit(false);
    assert.equal(rafQueue.length, afterStop, 'staying hidden does not restart the loop');

    observer.emit(true);
    assert.ok(rafQueue.length > afterStop, 'becoming visible restarts the loop');
  } finally {
    await app.dispose();
  }
});

test('the visibility observer is disconnected when the panel unmounts', async (t) => {
  const app = await setup(t, async () => ({
    success: true,
    orchestration_min_edge_confidence: 0.5,
    skills: [{ id: 'solo' }],
    graph: { edges: [] },
  }));
  await app.render(true);
  const observer = app.IntersectionObserverStub.instances[0];
  assert.ok(observer, 'observer wired while mounted');
  assert.equal(observer.disconnected, false);
  await app.dispose();
  assert.equal(observer.disconnected, true, 'unmount disconnects the observer');
});
