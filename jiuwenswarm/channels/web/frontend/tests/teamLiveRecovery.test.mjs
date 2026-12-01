import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { createServer } from 'node:http';
import { JSDOM } from 'jsdom';

const fixtures = new Map();
const server = createServer((req, res) => {
  const pathname = new URL(req.url, 'http://localhost').pathname;
  if (req.method === 'POST' && pathname.endsWith('/chat/completions')) {
    const chatFixture = fixtures.get(req.headers['x-session-id']);
    if (chatFixture?.chatRequests) {
      chatFixture.chatRequests.push(req.headers['x-request-id']);
      req.resume();
    }
  }
  const match = pathname.match(/\/sessions\/([^/]+)(\/live)?$/);
  const fixture = match ? fixtures.get(decodeURIComponent(match[1])) : undefined;
  if (fixture && match[2]) {
    res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' });
    res.flushHeaders();
    fixture.peers.add(res);
    fixture.connections += 1;
    req.on('close', () => fixture.peers.delete(res));
    return;
  }
  const reply = () => {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ ok: true, payload: fixture?.metadata() ?? {} }));
  };
  if (fixture) {
    fixture.reads += 1;
    if (fixture.hold) { fixture.reply = reply; return; }
  }
  reply();
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const origin = `http://127.0.0.1:${server.address().port}`;
const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: origin });
for (const [key, value] of Object.entries({
  window: dom.window, document: dom.window.document, localStorage: dom.window.localStorage,
  Event: dom.window.Event, CustomEvent: dom.window.CustomEvent,
  HTMLElement: dom.window.HTMLElement, Element: dom.window.Element,
  IS_REACT_ACT_ENVIRONMENT: true,
})) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
window.__JIUWENSWARM_EDITION__ = 'enterprise';
window.__JIUWEN_WEB_TRANSPORT__ = 'http';
const nativeFetch = globalThis.fetch;
globalThis.fetch = (url, init) => nativeFetch(new URL(String(url), origin), init);
const { act, createElement: h } = await import('react');
const { createRoot } = await import('react-dom/client');
const { useWebSocket, webClient, WebHttpClient, sseFrameToWsEvent, useChatStore, useSessionStore } = await import(
  '../node_modules/.cache/team-live-recovery/runtime.mjs'
);
assert.ok(webClient instanceof WebHttpClient);
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(predicate, label) {
  const deadline = Date.now() + 6000;
  while (!predicate()) {
    if (Date.now() > deadline) throw new Error('timeout: ' + label + ' ' + JSON.stringify(
      [...fixtures].map(([id, value]) => ({ id, connections: value.connections, reads: value.reads, peers: value.peers.size })),
    ));
    await act(async () => pause(15));
  }
}
after(async () => {
  await webClient.disconnect();
  server.closeAllConnections();
  await new Promise(resolve => server.close(resolve));
  globalThis.fetch = nativeFetch;
  dom.window.close();
});

test('SSE lifecycle identity uses the frame header only when the body omits it', () => {
  const frame = { event: 'chat.processing_status', id: 'transport-A', data: JSON.stringify({ execution_id: 'execution-A' }) };
  assert.equal(sseFrameToWsEvent(frame).payload.request_id, 'transport-A');
  const canonical = { request_id: 'control-A', turn_request_id: 'business-A' };
  assert.deepEqual(sseFrameToWsEvent({ ...frame, data: JSON.stringify(canonical) }).payload, canonical);
  for (const body of [{ request_id: 'question-A' }, {}]) {
    assert.deepEqual(sseFrameToWsEvent({ ...frame, event: 'chat.ask_user', data: JSON.stringify(body) }).payload, body);
  }
});

for (const ownerRequestId of [undefined, 'active-owner']) {
  test(`Management Stop settles a pending Team send (${ownerRequestId ?? 'no active owner'})`, async () => {
    const sessionId = `team-management-stop-${ownerRequestId ?? 'pending'}`;
    const otherSessionId = `${sessionId}-other`;
    const store = useChatStore.getState();
    for (const id of [sessionId, otherSessionId]) {
      store.ensureRuntime(id);
      useSessionStore.getState().ensureRuntime(id);
      useSessionStore.getState().setMode(id, 'team');
    }
    store.setActiveSessionId(sessionId);
    store.addMessage(sessionId, { id: 'history', role: 'assistant', content: 'Saved output', timestamp: new Date().toISOString() });
    store.setProcessing(otherSessionId, true);
    store.addToTaskQueue(otherSessionId, 'Other queued message', []);
    const fixture = { peers: new Set(), connections: 0, reads: 0, chatRequests: [], metadata: () => ({}) };
    fixtures.set(sessionId, fixture);
    const container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);
    let api;
    function Probe() { api = useWebSocket({ activeSessionId: sessionId }); return null; }
    const writeStatus = (body) => {
      const payload = { session_id: sessionId, event_type: 'chat.processing_status', ...body };
      for (const peer of fixture.peers) {
        peer.write(`id: live-subscription\nevent: chat.processing_status\ndata: ${JSON.stringify(payload)}\n\n`);
      }
    };
    const status = async (body) => {
      let received = false;
      const off = webClient.on('chat.processing_status', () => { received = true; });
      try {
        writeStatus(body);
        await until(() => received, 'management Stop status delivery');
      } finally {
        off();
      }
    };
    try {
      await webClient.connect();
      await act(async () => root.render(h(Probe)));
      await until(() => fixture.peers.size === 1, 'management Stop live subscription');
      if (ownerRequestId) await status({ request_id: ownerRequestId, is_processing: true });
      await act(async () => { assert.equal(await api.sendMessage('Pending follow-up', sessionId), true); });
      assert.equal(fixture.chatRequests.length, 1);
      assert.notEqual(fixture.chatRequests[0], ownerRequestId);
      store.setInputValue(sessionId, 'Unsent draft');
      store.addToTaskQueue(sessionId, 'Queued after the pending send', []);
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true);
      const terminal = { is_processing: false, is_complete: true, turn_request_id: ownerRequestId };
      const initialConnections = fixture.connections;
      await status({ ...terminal, reason: 'team_stopped', session_id: otherSessionId });
      for (const peer of fixture.peers) peer.end();
      await until(() => fixture.connections > initialConnections, 'live reconnect after the rejected Stop');
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true, 'a rejected Stop cannot settle on EOF');
      assert.equal(store.getRuntime(otherSessionId).foregroundIsProcessing, true, 'a live frame cannot stop another session');
      assert.equal(store.getRuntime(otherSessionId).taskQueue.length, 1);
      await status(terminal);
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true, 'an ordinary old idle cannot end the send');
      act(() => webClient.injectEvent({ type: 'event', event: 'chat.processing_status', payload: {
        ...terminal, session_id: sessionId, reason: 'team_stopped', request_id: 'not-session-live',
      } }));
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true, 'a non-live frame cannot settle management Stop');
      await status({ ...terminal, reason: 'team_stopped', runtime_event: { replayed: true } });
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true, 'a replay cannot settle management Stop');
      store.setModeSwitchPending(sessionId, true);
      await status({ ...terminal, reason: 'team_stopped' });
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true, 'a pending mode switch keeps its state');
      assert.equal(store.getRuntime(sessionId).queuePaused, false);
      store.setModeSwitchPending(sessionId, false);
      await status({ ...terminal, reason: 'team_stopped' });
      const runtime = store.getRuntime(sessionId);
      assert.equal(runtime.foregroundIsProcessing, false);
      assert.equal(runtime.isThinking, false);
      assert.ok(runtime.interruptSettledEpoch != null);
      assert.equal(runtime.inputValue, 'Unsent draft');
      assert.equal(runtime.queuePaused, true);
      assert.equal(runtime.taskQueue.length, 1);
      assert.equal(runtime.messages.find(message => message.id === 'history')?.content, 'Saved output');
      await status({ request_id: fixture.chatRequests[0], is_processing: true });
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false, 'a delayed start cannot reopen the stopped Team');
      assert.equal(fixture.chatRequests.length, 1, 'Stop does not dispatch the queued prompt');

      let bufferedStop;
      webClient.setPauseBufferHook({ isActive: () => true, onBuffer: event => { bufferedStop = event; } });
      writeStatus({ ...terminal, reason: 'team_stopped' });
      await until(() => bufferedStop, 'management Stop captured from the old live subscription');
      webClient.setPauseBufferHook(null);
      await act(async () => {
        useSessionStore.getState().setMode(sessionId, 'agent');
        store.setProcessing(sessionId, true, { newTurn: true });
        store.setQueuePaused(sessionId, false);
      });
      act(() => webClient.replayBufferedEvent(bufferedStop));
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true, 'the old Team frame cannot settle Agent work');
      assert.equal(store.getRuntime(sessionId).queuePaused, false);
    } finally {
      webClient.setPauseBufferHook(null);
      await act(async () => root.unmount());
      await webClient.disconnect();
      for (const peer of fixture.peers) peer.end();
      container.remove();
      fixtures.delete(sessionId);
      for (const id of [sessionId, otherSessionId]) {
        store.removeRuntime(id);
        useSessionStore.getState().removeRuntime(id);
      }
    }
  });
}

for (const scenario of [
  'new-execution', 'mixed-executions', 'worker-changed', 'pending-then-running', 'same-execution', 'old-child',
  'observer', 'missing-identity', 'pending-budget', 'pause-during-query', 'terminal-during-query',
  'live-closed-during-query',
  'observer-owner', 'legacy-start', 'legacy-new-execution', 'observer-canonical',
  'sse-header-only', 'sse-header-new-task', 'execution-only-old', 'execution-only-new-task',
  'ancestry-only-old', 'ancestry-only-new-task',
  'pruned-A-new-child', 'retained-A-new-child', 'pruned-A-new-root', 'pruned-A-old-child', 'pruned-A-new-grandchild',
]) {
  test(`Team live recovery: ${scenario}`, async () => {
    const sessionId = 'team-live-' + scenario;
    const store = useChatStore.getState();
    store.ensureRuntime(sessionId);
    store.setActiveSessionId(sessionId);
    useSessionStore.getState().ensureRuntime(sessionId);
    useSessionStore.getState().setMode(sessionId, 'team');
    store.addMessage(sessionId, { id: 'user', role: 'user', content: 'Previous task', timestamp: new Date().toISOString() });
    const execution = { session_id: sessionId, execution_id: 'execution-B', request_id: 'round-B', state: 'running' };
    const prunedOwner = scenario.startsWith('pruned-A-') || scenario.startsWith('retained-A-');
    if (prunedOwner && !scenario.endsWith('new-root')) Object.assign(execution, {
      request_id: 'control-B', root_request_id: 'round-B',
      parent_execution_id: scenario.endsWith('grandchild') ? 'pruned-middle-B' : 'pruned-parent-B',
    });
    if (scenario === 'pruned-A-old-child') Object.assign(execution, {
      execution_id: 'old-child-A', request_id: 'control-A', root_request_id: 'round-A', parent_execution_id: 'execution-A',
    });
    if (scenario === 'same-execution') Object.assign(execution, { execution_id: 'execution-A', request_id: 'round-A' });
    if (scenario === 'old-child') execution.root_request_id = 'round-A';
    if (scenario === 'observer') execution.team = { observation_only: true };
    const legacy = scenario.startsWith('legacy-');
    const observerOwner = scenario === 'observer-owner' || scenario === 'observer-canonical';
    const ownerProbe = legacy || observerOwner;
    const headerOnly = scenario.startsWith('sse-header-');
    const lineageProbe = headerOnly || scenario.startsWith('execution-only-') || scenario.startsWith('ancestry-only-');
    const oldChild = { ...execution, execution_id: 'old-child-A', request_id: 'old-child',
      root_request_id: 'round-A', parent_execution_id: 'execution-A' };
    const old = { ...execution, execution_id: 'execution-A', request_id: 'round-A' };
    const observer = { ...execution, execution_id: 'observer-execution', request_id: 'observer-A',
      team: { observation_only: true } };
    if (scenario === 'observer-owner' || scenario === 'legacy-start') Object.assign(execution, old);
    if (lineageProbe && !scenario.endsWith('new-task')) Object.assign(execution, oldChild);
    const fixture = {
      peers: new Set(), connections: 0, reads: 0, reply: null,
      hold: scenario.endsWith('during-query'),
      metadata: () => ({
        session_id: sessionId, mode: 'team', is_processing: true, status: 'processing',
        runtime: {
          worker_instance: scenario === 'worker-changed' ? 'replacement' : 'worker', cursor: 4,
          is_processing: true,
          dispatches: prunedOwner ? [
            { request_id: 'round-A', execution_id: 'execution-A', phase: 'completed' },
            ...(scenario === 'pruned-A-old-child' ? [] : [{ request_id: 'round-B',
              execution_id: scenario.endsWith('new-root') ? 'execution-B' : 'pruned-parent-B', phase: 'handler_returned' }]),
          ] : lineageProbe && !scenario.startsWith('ancestry-only-')
            ? [{ request_id: 'round-A', execution_id: 'execution-A' }]
            : ownerProbe ? [{ request_id: 'round-A', execution_id: 'execution-A' },
            { request_id: 'observer-A', execution_id: 'observer-execution' }] : [],
          recovery_pending: scenario === 'pending-budget' || (scenario === 'pending-then-running' && fixture.reads < 3),
          executions: scenario === 'missing-identity' ? [] : [
            ...(scenario === 'retained-A-new-child' ? [{ ...old, state: 'succeeded',
              root_request_id: 'round-A', parent_execution_id: undefined }] : []),
            ...(lineageProbe && scenario.endsWith('new-task') ? [oldChild] : []),
            ...(ownerProbe ? [observer, old] : []),
            ...(scenario === 'mixed-executions' ? [
              { ...execution, execution_id: 'goal-observer', request_id: 'goal-observer', work_kind: 'goal_attach' },
              { ...execution, execution_id: 'team-observer', request_id: 'team-observer', team: { observation_only: true } },
            ] : []), execution,
          ],
        },
      }),
    };
    fixtures.set(sessionId, fixture);
    const container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);
    function Probe() { useWebSocket({ activeSessionId: sessionId }); return null; }
    const snapshots = [];
    const off = webClient.on('runtime.snapshot', ({ payload }) => snapshots.push(payload));
    const status = (requestId, busy, sequence) => {
      for (const peer of fixture.peers) peer.write(`${headerOnly ? 'id: ' + requestId + '\n' : ''}event: chat.processing_status\ndata: ${JSON.stringify({
        session_id: sessionId, event_type: 'chat.processing_status',
        request_id: lineageProbe && requestId === 'round-A' ? undefined
          : requestId === 'round-A' && (observerOwner || (legacy && !busy)) ? 'observer-A' : requestId,
        execution_id: requestId === 'round-A'
          ? legacy && busy ? undefined : ownerProbe ? 'observer-execution' : 'execution-A' : 'execution-B',
        ...(scenario === 'observer-canonical' && requestId === 'round-A' ? { turn_request_id: 'round-A' } : {}),
        is_processing: busy, is_complete: !busy, runtime_event: { worker_instance: 'worker', sequence },
      })}\n\n`);
    };
    try {
      await webClient.connect();
      await act(async () => root.render(h(Probe)));
      await until(() => fixture.peers.size === 1, 'live subscription');
      await act(async () => pause(35));
      await until(() => fixture.peers.size === 1, 'settled live subscription');
      const initialConnections = fixture.connections;
      status('round-A', true, 1);
      await until(() => store.getRuntime(sessionId).foregroundIsProcessing, 'A starts');
      status('round-A', false, 2);
      await until(() => !store.getRuntime(sessionId).foregroundIsProcessing, 'A completes');
      const settledEpoch = store.getRuntime(sessionId).interruptSettledEpoch;
      for (const peer of fixture.peers) peer.end();
      await until(() => fixture.peers.size === 0, 'live stream ends');
      // B starts while no live subscriber exists. The control connection stays ready.
      if (execution.execution_id === 'execution-B') status('round-B', true, 3);
      assert.equal(webClient.getState(), 'ready');
      await until(() => fixture.connections > initialConnections && fixture.reads >= 1, 'independent live recovery query');
      if (fixture.hold) {
        if (scenario === 'pause-during-query') {
          act(() => store.markInterruptSettled(sessionId));
          assert.notEqual(store.getRuntime(sessionId).interruptSettledEpoch, settledEpoch);
        } else if (scenario === 'terminal-during-query') {
          status('round-B', true, 3);
          await until(() => store.getRuntime(sessionId).foregroundIsProcessing, 'B starts before reply');
          status('round-B', false, 4);
          await until(() => !store.getRuntime(sessionId).foregroundIsProcessing, 'B completes before reply');
        } else {
          webClient.closeSessionLive();
        }
        fixture.reply();
      }
      const resumes = ['new-execution', 'mixed-executions', 'worker-changed', 'pending-then-running',
        'legacy-new-execution', 'observer-canonical'].includes(scenario) || (lineageProbe && scenario.endsWith('new-task')) ||
        (prunedOwner && scenario !== 'pruned-A-old-child');
      if (scenario !== 'live-closed-during-query') {
        const count = scenario.startsWith('pending-') ? 3 : 1;
        await until(() => snapshots.length >= count, 'snapshot delivery');
      } else {
        await act(async () => pause(40));
        assert.equal(snapshots.length, 0, 'closed live subscription owns and aborts its recovery');
      }
      assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, resumes);
      assert.equal(webClient.getState(), 'ready', 'SSE recovery does not reconnect the control channel');
      if (resumes) {
        assert.equal(store.getRuntime(sessionId).activeExecutionId, 'execution-B');
        assert.equal(store.getRuntime(sessionId).interruptSettledEpoch, null);
      } else if (ownerProbe || lineageProbe || prunedOwner) {
        assert.equal(store.getRuntime(sessionId).turnRevision, 1, 'cleanup cannot create a new turn');
        assert.equal(store.getRuntime(sessionId).interruptSettledEpoch, settledEpoch);
      }
      if (scenario === 'new-execution' || scenario === 'legacy-new-execution' || scenario === 'observer-canonical' ||
        (lineageProbe && scenario.endsWith('new-task')) || (prunedOwner && resumes)) {
        status('round-A', false, 5);
        await act(async () => pause(30));
        assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, true, 'old A terminal cannot end recovered B');
        status('round-B', false, 6);
        await until(() => !store.getRuntime(sessionId).foregroundIsProcessing, 'recovered B completes');
        Object.assign(execution, { execution_id: 'execution-A', request_id: 'round-A' });
        await act(async () => webClient.request('session.get_metadata', { session_id: sessionId }));
        assert.equal(store.getRuntime(sessionId).foregroundIsProcessing, false, 'previously settled A never revives');
      }
      if (scenario === 'pending-budget') {
        await act(async () => pause(380));
        assert.equal(fixture.reads, 3, 'pending recovery has a bounded read budget');
      }
    } finally {
      off();
      await act(async () => root.unmount());
      await webClient.disconnect();
      for (const peer of fixture.peers) peer.end();
      container.remove();
      fixtures.delete(sessionId);
      store.removeRuntime(sessionId);
    }
  });
}
