import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { I18nextProvider } from 'react-i18next';
import { JSDOM } from 'jsdom';
import { renderToStaticMarkup } from 'react-dom/server';

// Reserved DOM origin only. HTTP is rejected; WebSocket is an in-memory transport, never a network client.
const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'https://permission-answer.invalid', pretendToBeVisual: true });
class MemoryWebSocket {
  static OPEN = 1;
  static instance;
  constructor(url) {
    assert.equal(new URL(url).hostname, 'permission-answer.invalid');
    this.readyState = 0;
    this.requests = [];
    this.listeners = new Map();
    MemoryWebSocket.instance = this;
    queueMicrotask(() => { this.readyState = 1; this.onopen?.(); });
  }
  addEventListener(name, handler) {
    this.listeners.set(name, [...(this.listeners.get(name) ?? []), handler]);
  }
  send(raw) { this.requests.push(JSON.parse(raw)); }
  receive(frame) { this.onmessage?.({ data: JSON.stringify(frame) }); }
  close(code = 1000, reason = '') {
    this.readyState = 3;
    const event = { code, reason, wasClean: true };
    this.onclose?.(event);
    for (const handler of this.listeners.get('close') ?? []) handler(event);
  }
}
for (const [key, value] of Object.entries({
  window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
  localStorage: dom.window.localStorage, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node,
  CustomEvent: dom.window.CustomEvent, IS_REACT_ACT_ENVIRONMENT: true,
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  fetch: () => { throw new Error('Unexpected HTTP request'); }, WebSocket: MemoryWebSocket,
})) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
after(() => dom.window.close());

const { useWebSocket } = await import('../node_modules/.cache/permission-answer-transport/hooks/useWebSocket.js');
const { AuthorizationPrompt, AuthorizationQuestionDetails } = await import('../node_modules/.cache/permission-answer-transport/components/InteractionSlot/AuthorizationPrompt.js');
const { InteractionPrompt } = await import('../node_modules/.cache/permission-answer-transport/components/InteractionSlot/InteractionPrompt.js');
const { InteractionSlot } = await import('../node_modules/.cache/permission-answer-transport/components/InteractionSlot/index.js');
const { ToastStack } = await import('../node_modules/.cache/permission-answer-transport/components/ui/Toast/Toast.js');
const { toast } = await import('../node_modules/.cache/permission-answer-transport/components/ui/Toast/toastStore.js');
const { ToolCallDisplay } = await import('../node_modules/.cache/permission-answer-transport/components/ChatPanel/ToolCallDisplay.js');
const { ToolGroupDisplay } = await import('../node_modules/.cache/permission-answer-transport/components/ChatPanel/ToolGroupDisplay.js');
const { useChatStore, useSessionStore, usePlanStore, useTeamSelectorStore } =
  await import('../node_modules/.cache/permission-answer-transport/stores/index.js');
const { setTeamOrganizationUiEnabled } =
  await import('../node_modules/.cache/permission-answer-transport/features/teamOrganization/featureConfig.js');
const { default: i18n } = await import('../node_modules/.cache/permission-answer-transport/i18n/index.js');
const { webClient } = await import('../node_modules/.cache/permission-answer-transport/services/webClient.js');
const { evaluatePlanToggle, resolveRestoredPlanActive, enforceSwarmflowPlanPrecedence } = await import('../node_modules/.cache/permission-answer-transport/features/planMode/planModeGate.js');
const { InlineQuestionCard } = await import('../node_modules/.cache/permission-answer-transport/components/ChatPanel/InlineQuestionCard.js');
const sessionId = 'permission-transport';

test('only enterprise cards display literal matched rules in both languages', async () => {
  const originalEdition = window.__JIUWENSWARM_EDITION__;
  const originalLanguage = i18n.language;
  const base = { header: 'Permission', question: 'Approve?', options: [] };
  const render = (item) => renderToStaticMarkup(createElement(I18nextProvider, { i18n },
    createElement(AuthorizationQuestionDetails, { questions: [item], requestId: 'rule-display' })));
  try {
    for (const language of ['zh', 'en']) {
      await i18n.changeLanguage(language);
      const rule = 'rules[write]: <script>example</script> `literal`';
      window.__JIUWENSWARM_EDITION__ = 'enterprise';
      const html = render({ ...base, matched_rule: rule });
      assert.match(html, /interaction-slot-matched-rule/);
      assert.ok(html.includes(language === 'zh' ? '匹配规则' : 'Matched rule'));
      assert.match(html, /&lt;script&gt;example&lt;\/script&gt;/);
      assert.doesNotMatch(html, /<script>/);
      assert.doesNotMatch(render(base), /interaction-slot-matched-rule/);
      window.__JIUWENSWARM_EDITION__ = 'personal';
      assert.equal(render({ ...base, matched_rule: rule }), render(base));
    }
  } finally {
    if (originalEdition === undefined) delete window.__JIUWENSWARM_EDITION__;
    else window.__JIUWENSWARM_EDITION__ = originalEdition;
    await i18n.changeLanguage(originalLanguage);
  }
});
const question = (extra = {}) => ({
  header: 'Read permission', question: 'Read protected file?', tool_payload: { file_path: '/protected.txt' },
  options: [{ value: 'allow_once', label: 'Allow once' }, { value: 'reject', label: 'Reject' }], ...extra,
});
const payload = (questions = [question()]) => ({ session_id: sessionId, request_id: 'sdk-request', source: 'permission_interrupt', questions });

async function mounted(run, content = null) {
  useChatStore.getState().ensureRuntime(sessionId);
  useChatStore.getState().setActiveSessionId(sessionId);
  useSessionStore.getState().ensureRuntime(sessionId);
  useSessionStore.getState().setMode(sessionId, 'agent');
  const observed = { results: [], errors: [] };
  function Host() {
    observed.api = useWebSocket({ activeSessionId: sessionId, onError: (error) => observed.errors.push(error) });
    const pending = useChatStore((state) => state.runtimes[sessionId]?.pendingQuestions[0]);
    if (content === InteractionSlot) {
      return createElement(InteractionSlot, { onSubmit: (...args) => observed.api.sendUserAnswer(sessionId, ...args) });
    }
    if (content) return content;
    if (pending?.skill_approval_card) return createElement(InlineQuestionCard, {
      onSubmit: (...args) => observed.api.sendUserAnswer(sessionId, ...args),
    });
    const Prompt = pending?.request_id?.startsWith('symphony_experience_') ? InteractionPrompt : AuthorizationPrompt;
    return pending ? createElement(Prompt, {
      pending,
      onSubmit: async (...args) => {
        const result = await observed.api.sendUserAnswer(sessionId, ...args);
        observed.results.push(result);
        return result;
      },
    }) : null;
  }
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => root.render(createElement(I18nextProvider, { i18n }, createElement('div', null,
      createElement(Host), createElement(ToastStack)))));
    await run({ ...observed, observed, socket: MemoryWebSocket.instance });
  } finally {
    await act(async () => root.unmount());
    toast.closeAll();
    await webClient.disconnect();
    useChatStore.getState().removeRuntime(sessionId);
    useSessionStore.getState().removeRuntime(sessionId);
  }
}
const prompt = () => document.querySelector('[data-testid="interaction-slot-auth-prompt"]');
const deliver = async (socket, value) => act(async () => socket.receive({ type: 'event', event: 'chat.ask_user_question', payload: value }));
const respond = async (socket, request, ok = true) => act(async () => socket.receive({ type: 'res', id: request.id, ok, payload: { accepted: ok } }));
const runtimeAck = async (socket, id) => act(async () => socket.receive({ type: 'event', event: 'runtime.accepted', payload: { request_id: id, accepted: true } }));

for (const [mode, code] of [
  ['agent', 'permission_card_expired'],
  ['team', 'permission_card_expired'],
  ['team', 'team_permission_card_not_found'],
]) {
  test(`a stale ${mode} permission click with ${code} retires only the submitted card`, async () => mounted(async ({ socket, observed }) => {
    useSessionStore.getState().setMode(sessionId, mode);
    const stale = 'previously-answered';
    const next = 'still-pending';
    for (const id of [stale, next]) {
      await deliver(socket, { ...payload([question({ card_id: id })]), request_id: id });
    }
    const runtime = () => useChatStore.getState().getRuntime(sessionId);
    const cardIds = () => runtime().pendingQuestions.map(item => item.request_id);
    const staleError = (rpcId) => act(async () => socket.receive({ type: 'event', event: 'chat.error', payload: {
      session_id: sessionId, request_id: rpcId, code,
      error: code, output_suppressed: true, team_permission_answer_failed: true,
    } }));
    const click = async () => {
      await act(async () => document.querySelector('[data-variant="allow-once"]').click());
      return socket.requests.at(-1);
    };
    await staleError('other-page-rpc');
    assert.deepEqual(cardIds(), [stale, next]);
    const submitted = await click();
    await staleError(submitted.id);
    assert.deepEqual(cardIds(), [next]);
    assert.deepEqual(observed.results, [false]);
    assert.deepEqual(observed.errors, []);
    assert.equal(runtime().messages.some(item => item.content.includes(code)), false);

    // An ordinary delivery failure keeps the next card actionable.
    const failed = await click();
    await act(async () => socket.receive({ type: 'event', event: 'chat.error', payload: {
      session_id: sessionId, request_id: failed.id, code: 'team_permission_delivery_failed', error: 'Delivery failed',
    } }));
    assert.deepEqual(cardIds(), [next]);
    assert.deepEqual(observed.results, [false, false]);
    assert.ok(observed.errors.includes('Delivery failed'));
    const valid = await click();
    await runtimeAck(socket, valid.id);
    assert.deepEqual(cardIds(), []);
    assert.deepEqual(observed.results, [false, false, true]);
  }));
}

async function expireCardWhileProcessing(socket) {
  const cardId = 'old-turn-card';
  await act(async () => useChatStore.getState().setProcessing(sessionId, true));
  await deliver(socket, { ...payload([question({ card_id: cardId })]), request_id: cardId });
  await act(async () => document.querySelector('[data-variant="allow-once"]').click());
  const answer = socket.requests.at(-1);
  await act(async () => socket.receive({ type: 'event', event: 'chat.error', payload: {
    session_id: sessionId, request_id: answer.id, code: 'permission_card_expired',
    error: 'permission_card_expired', output_suppressed: true,
  } }));
  const metadata = socket.requests.at(-1);
  assert.equal(metadata.method, 'session.get_metadata');
  assert.equal(metadata.params.runtime_resume, undefined);
  assert.equal(prompt(), null);
  assert.equal(useChatStore.getState().getRuntime(sessionId).foregroundIsProcessing, true);
  return metadata;
}

for (const [scenario, snapshot, newTurn, remainsBusy] of [
  ['idle Worker', { is_processing: false }, false, false],
  ['active Worker', { is_processing: true, worker_instance: 'active' }, false, true],
  ['pending recovery', { recovery_pending: true, is_processing: false }, false, true],
  ['newer turn', { is_processing: false }, true, true],
]) {
  test(`expired single-agent card reconciles processing for ${scenario}`, async () => mounted(async ({ socket, observed }) => {
    const metadata = await expireCardWhileProcessing(socket);
    if (newTurn) {
      await act(async () => useChatStore.getState().setProcessing(sessionId, true, { newTurn: true }));
    }
    await act(async () => socket.receive({
      type: 'res', id: metadata.id, ok: true, payload: { runtime: snapshot },
    }));
    assert.equal(socket.requests.at(-1), metadata);
    assert.equal(useChatStore.getState().getRuntime(sessionId).foregroundIsProcessing, remainsBusy);
    assert.deepEqual(observed.errors, []);
  }));
}

for (const [scenario, snapshot, newTurn, secondError] of [
  ['idle Worker', { is_processing: false }, false, false],
  ['active Worker', { is_processing: true }, false, false],
  ['pending recovery', { is_processing: false, recovery_pending: true }, false, false],
  ['newer turn', { is_processing: false }, true, false],
  ['another timeout', undefined, false, true],
]) {
  test(`a timed-out expired-card status check retries once for ${scenario}`, async () => mounted(async ({ socket, observed }) => {
    const first = await expireCardWhileProcessing(socket);
    const count = socket.requests.length;
    await act(async () => socket.receive({
      type: 'res', id: first.id, ok: false, code: 'REQUEST_TIMEOUT', error: 'Timed out',
    }));
    assert.equal(socket.requests.length, count + 1);
    const retry = socket.requests.at(-1);
    assert.notEqual(retry.id, first.id);
    assert.equal(retry.method, first.method);
    assert.deepEqual(retry.params, first.params);

    // A timed-out response must not settle the turn while the retry is pending.
    await act(async () => socket.receive({
      type: 'res', id: first.id, ok: true, payload: { runtime: { is_processing: false } },
    }));
    const runtime = () => useChatStore.getState().getRuntime(sessionId);
    assert.equal(runtime().foregroundIsProcessing, true);
    if (newTurn) {
      await act(async () => useChatStore.getState().setProcessing(sessionId, true, { newTurn: true }));
    }
    await act(async () => socket.receive(secondError
      ? { type: 'res', id: retry.id, ok: false, code: 'REQUEST_TIMEOUT', error: 'Timed out' }
      : { type: 'res', id: retry.id, ok: true, payload: { runtime: snapshot } }));
    assert.equal(socket.requests.length, count + 1);
    assert.equal(runtime().foregroundIsProcessing, scenario !== 'idle Worker');
    assert.equal(prompt(), null);
    assert.deepEqual(observed.results, [false]);
    assert.deepEqual(observed.errors, []);
  }));
}

for (const [scenario, code, newTurn] of [
  ['a permanent error', 'PERMISSION_DENIED', false],
  ['a timeout after the turn changed', 'REQUEST_TIMEOUT', true],
]) {
  test(`an expired-card status check does not retry after ${scenario}`, async () => mounted(async ({ socket, observed }) => {
    const metadata = await expireCardWhileProcessing(socket);
    const count = socket.requests.length;
    if (newTurn) {
      await act(async () => useChatStore.getState().setProcessing(sessionId, true, { newTurn: true }));
    }
    await act(async () => socket.receive({ type: 'res', id: metadata.id, ok: false, code, error: scenario }));
    assert.equal(socket.requests.length, count);
    assert.equal(useChatStore.getState().getRuntime(sessionId).foregroundIsProcessing, true);
    assert.deepEqual(observed.errors, []);
  }));
}

test('an expiration receipt keeps a newer interrupt using the same card alias', async () => mounted(async ({ socket, observed }) => {
  const card = { ...payload([question({ card_id: 'same-card' })]), request_id: 'same-card' };
  await deliver(socket, { ...card, interrupt_id: 'old-interrupt' });
  await act(async () => document.querySelector('[data-variant="allow-once"]').click());
  const submitted = socket.requests.at(-1);
  await act(async () => useChatStore.getState().enqueuePendingQuestion(sessionId, {
    ...card, interruptId: 'replacement-interrupt',
  }));
  await act(async () => socket.receive({ type: 'event', event: 'chat.error', payload: {
    session_id: sessionId, request_id: submitted.id, code: 'permission_card_expired',
    error: 'permission_card_expired', output_suppressed: true,
  } }));
  const pending = useChatStore.getState().getRuntime(sessionId).pendingQuestions;
  assert.deepEqual(pending.map(item => item.interruptId), ['replacement-interrupt']);
  assert.deepEqual(observed.results, [false]);
  assert.deepEqual(observed.errors, []);
}));

for (const callId of ['call_A', 'c'.repeat(129), 'c'.repeat(512)]) {
  test(`equal call identity (${callId.length}) preserves submission and exact ACK matching`, async () => mounted(async ({ socket, observed }) => {
    await deliver(socket, { ...payload([question({ card_id: callId })]), request_id: callId });
    assert.ok(prompt());
    await act(async () => document.querySelector('[data-variant="allow-once"]').click());
    const outbound = socket.requests.at(-1);
    assert.equal(outbound.params.request_id, callId);
    assert.equal(outbound.params.answers[0].card_id, callId);
    await respond(socket, outbound);
    assert.deepEqual(observed.results, []);
    await runtimeAck(socket, 'foreign-rpc');
    assert.deepEqual(observed.results, []);
    await runtimeAck(socket, outbound.id);
    assert.deepEqual(observed.results, [true]);
    assert.equal(prompt(), null);
  }));
}
const assertPlanToggleAllowed = (allowed) => {
  for (const next of [false, true]) assert.equal(evaluatePlanToggle(sessionId, next).ok, allowed);
};

const probeSkillApprovalCard = {
  kind: 'skill_approval', schema_version: 1, skill_name: 'probe', source: 'builtin',
  version: '1', trust: 'builtin', permissions_hash: 'hash', agent_scope_id: 'main',
  diff: { widened: ['write_file: ask → allow'], tightened: [], rejected: [] },
  actions: ['approve_once', 'approve_session', 'continue_without_overlay'],
};

for (const kind of ['skill', 'tool']) {
  test(`expired enterprise manual ${kind} answer retires only the submitted pause`, async () => {
    const originalEdition = window.__JIUWENSWARM_EDITION__;
    window.__JIUWENSWARM_EDITION__ = 'enterprise';
    try {
      await mounted(async ({ socket, observed }) => {
        const first = { ...payload(), interrupt_id: 'intr_old' };
        if (kind === 'skill') first.skill_approval_card = probeSkillApprovalCard;
        await deliver(socket, first);
        await deliver(socket, { ...payload(), request_id: 'new-call', interrupt_id: 'intr_new' });
        const selector = kind === 'skill'
          ? '[data-testid="chat-panel-skill-approval-continue_without_overlay"]'
          : '[data-variant="allow-once"]';
        await act(async () => document.querySelector(selector).click());
        const answer = socket.requests.findLast(item => item.method === 'chat.send');
        assert.equal(answer.params.interrupt_id, 'intr_old');
        assert.equal(answer.params.answers[0].card_id, undefined);
        await act(async () => socket.receive({ type: 'event', event: 'chat.error', payload: {
          session_id: sessionId, request_id: answer.id, code: 'permission_card_expired',
          error: 'permission_card_expired', output_suppressed: true,
        } }));
        const pending = useChatStore.getState().getRuntime(sessionId).pendingQuestions;
        assert.deepEqual(pending.map(item => item.interruptId), ['intr_new']);
        assert.deepEqual(observed.errors, []);
      });
    } finally {
      if (originalEdition === undefined) delete window.__JIUWENSWARM_EDITION__;
      else window.__JIUWENSWARM_EDITION__ = originalEdition;
    }
  });
}

for (const action of ['approve_once', 'approve_session', 'continue_without_overlay']) {
  test(`Skill approval ${action}: live payload → card → existing answer transport`, async () => mounted(async ({ socket }) => {
    await deliver(socket, { ...payload(), skill_approval_card: probeSkillApprovalCard, interrupt_id: 'intr_skill' });
    assert.ok(document.querySelector('[data-testid="chat-panel-skill-approval-card"]'));
    assert.equal(prompt(), null, 'Skill gate must not render a second ordinary permission card');
    await act(async () => document.querySelector(`[data-testid="chat-panel-skill-approval-${action}"]`).click());
    const request = socket.requests.findLast((item) => item.method === 'chat.send');
    assert.equal(request.params.answers[0].action, action);
    assert.equal(request.params.interrupt_id, 'intr_skill');
    assert.equal(request.params.source, 'permission_interrupt');
    await respond(socket, request);
    assert.equal(document.querySelector('[data-testid="chat-panel-skill-approval-card"]'), null);
  }));
}

for (const [scenario, detailType, listType, hasPrebuiltBadge] of [
  ['array detail with valid list', ['prebuilt'], 'prebuilt', true],
  ['missing detail with object in list', undefined, { type: 'prebuilt' }, false],
  ['numeric detail with array in list', 42, ['prebuilt'], false],
]) {
  test(`Enterprise skill approval handles ${scenario}`, async () => {
    const originalEdition = window.__JIUWENSWARM_EDITION__;
    window.__JIUWENSWARM_EDITION__ = 'enterprise';
    try {
      await mounted(async ({ socket }) => {
        await deliver(socket, { ...payload(), skill_approval_card: probeSkillApprovalCard, interrupt_id: 'intr_skill' });
        const detail = socket.requests.findLast(item => item.method === 'skills.get');
        assert.equal(detail.params.name, probeSkillApprovalCard.skill_name);
        assert.equal(detail.params.session_id, sessionId);
        await act(async () => socket.receive({ type: 'res', id: detail.id, ok: true, payload: { source_type: detailType } }));

        const list = socket.requests.findLast(item => item.method === 'skills.list');
        assert.equal(list.params.session_id, sessionId);
        await act(async () => socket.receive({ type: 'res', id: list.id, ok: true, payload: {
          skills: [
            { name: 'other-skill', source_type: 'builtin' },
            { name: probeSkillApprovalCard.skill_name, source_type: listType },
          ],
        } }));
        const badge = document.querySelector('[data-testid="chat-panel-skill-approval-trust-badge"]');
        assert.equal(badge?.textContent, hasPrebuiltBadge ? i18n.t('chatUi.skillApproval.trustPrebuilt') : undefined);
        assert.equal(prompt(), null);
        await act(async () => document.querySelector('[data-testid="chat-panel-skill-approval-approve_once"]').click());
        const answer = socket.requests.findLast(item => item.method === 'chat.send');
        assert.equal(answer.params.answers[0].action, 'approve_once');
        await respond(socket, answer);
        assert.equal(document.querySelector('[data-testid="chat-panel-skill-approval-card"]'), null);
      });
    } finally {
      if (originalEdition === undefined) delete window.__JIUWENSWARM_EDITION__;
      else window.__JIUWENSWARM_EDITION__ = originalEdition;
    }
  });
}

for (const count of [1, 2]) for (const action of ['allow-once', 'reject']) {
  test(`legacy ${count}-question ${action}: actual event → prompt → hook → res consumes pending`, async () => mounted(async ({ socket, observed }) => {
    await deliver(socket, payload(Array.from({ length: count }, () => question())));
    assertPlanToggleAllowed(false);
    assert.ok(prompt(), 'legacy permission must be displayed');
    const header = document.querySelector('[data-testid="interaction-slot-auth-bar"]');
    assert.equal(header.tagName, 'BUTTON');
    assert.equal(header.type, 'button');
    assert.equal(header.getAttribute('aria-expanded'), 'false');
    const decision = document.querySelector(`[data-variant="${action}"]`);
    assert.equal(decision.tagName, 'BUTTON');
    assert.equal(decision.closest('[aria-expanded]'), null, 'a decision is independent of the disclosure');
    assert.equal(header.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]'), null);
    await act(async () => header.click());
    assert.equal(prompt().querySelector('[data-testid="chat-panel-auto-reviewer-details"]'), null);
    assert.match(prompt().textContent, /\/protected\.txt/);
    assert.equal(header.getAttribute('aria-expanded'), 'true');
    await act(async () => decision.click());
    const request = socket.requests.at(-1);
    assert.equal(request.method, 'chat.send');
    assert.equal(request.params.request_id, 'sdk-request');
    assert.deepEqual(request.params.answers, Array.from({ length: count }, () => ({ question: 'Read protected file?', selected_options: [action === 'reject' ? 'reject' : 'allow_once'] })));
    assert.ok(prompt(), 'not consumed before acceptance');
    await respond(socket, request);
    assert.deepEqual(observed.results, [true]);
    assert.equal(prompt(), null);
    assertPlanToggleAllowed(true);
    assert.deepEqual(observed.errors, []);
  }));
}

test('child Skill approval answers its Future, not a new chat turn', async () => mounted(async ({ socket }) => {
  const card = {
    kind: 'skill_approval', schema_version: 1, skill_name: 'child-probe', source: 'installed',
    trust: 'other', permissions_hash: 'hash', agent_scope_id: 'child-1',
    diff: { widened: ['write_file: ask → allow'], tightened: [], rejected: [] },
    actions: ['approve_once', 'continue_without_overlay'],
  };
  await deliver(socket, { ...payload(), request_id: 'subagent_skill_load_1',
    source: 'subagent_skill_load', skill_approval_card: card });
  assert.equal(document.querySelector('[data-testid="chat-panel-skill-approval-approve_session"]'), null);
  await act(async () => document.querySelector('[data-testid="chat-panel-skill-approval-approve_once"]').click());
  const request = socket.requests.findLast((item) => item.method === 'chat.user_answer');
  assert.equal(request.params.source, 'subagent_skill_load');
  assert.equal(request.params.answers[0].action, 'approve_once');
  assert.equal(socket.requests.some((item) => item.method === 'chat.send'), false);
  await respond(socket, request);
  assert.equal(document.querySelector('[data-testid="chat-panel-skill-approval-card"]'), null);
}));

for (const [button, value] of [['allow-once', 'allow_once'], ['reject', 'reject']]) {
  test(`child tool approval sends ${value} to its waiting request`, async () => mounted(async ({ socket }) => {
    const requestId = 'subagent_tool_permission_1';
    await deliver(socket, { ...payload(), request_id: requestId, source: 'subagent_tool_permission' });
    await act(async () => document.querySelector(`[data-variant="${button}"]`).click());
    const request = socket.requests.at(-1);
    assert.equal(request.method, 'chat.user_answer');
    assert.equal(request.params.request_id, requestId);
    assert.equal(request.params.source, 'subagent_tool_permission');
    assert.deepEqual(request.params.answers[0].selected_options, [value]);
    await respond(socket, request);
    assert.equal(prompt(), null);
  }));
}

test('child expiry consumes only the matching request and source', async () => mounted(async ({ socket }) => {
  await deliver(socket, { ...payload(), request_id: 'subagent_tool_permission_1', source: 'subagent_tool_permission' });
  const expiry = { type: 'event', event: 'chat.ask_user_question_expired', payload: {
    session_id: sessionId, request_id: 'subagent_tool_permission_1', source: 'subagent_skill_load', reason: 'timeout',
  } };
  await act(async () => socket.receive(expiry));
  assert.equal(useChatStore.getState().getRuntime(sessionId).pendingQuestions.length, 1);
  await act(async () => socket.receive({ ...expiry, payload: { ...expiry.payload, source: 'subagent_tool_permission' } }));
  assert.equal(useChatStore.getState().getRuntime(sessionId).pendingQuestions.length, 0);
}));

const automatic = {
  reviewer_status: 'approved', final_reviewer_status: 'approved', decision_source: 'auto_reviewer',
  risk_level: 'low', evidence_summary: 'Creates the requested summary.',
};
const manual = {
  reviewer_status: 'manual', decision_source: 'auto_reviewer', risk_level: 'medium',
  manual_reason_summary: 'Review the target file.', user_review_hint: 'Check the content before allowing.',
};

for (const language of ['zh', 'en']) {
  test(`${language}: Smart review stays in expanded details and awaits its exact runtime ack`, async () => {
    const previousLanguage = i18n.language;
    await i18n.changeLanguage(language);
    try {
      await mounted(async ({ socket, observed }) => {
        await deliver(socket, payload([question({ card_id: 'exact-card', reviewer_metadata: manual })]));
        assert.equal(prompt().dataset.cardIds, 'exact-card');
        const header = document.querySelector('[data-testid="interaction-slot-auth-bar"]');
        assert.equal(header.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]'), null);
        assert.equal(prompt().querySelector('[data-testid="chat-panel-auto-reviewer-details"]'), null);
        await act(async () => header.click());
        const details = prompt().querySelector('[data-testid="chat-panel-auto-reviewer-details"]');
        assert.ok(details);
        assert.equal(header.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]'), null);
        assert.equal(details.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]').textContent,
          language === 'zh' ? '需要人工审批' : 'Manual review required');
        assert.match(details.textContent, /Review the target file/);
        assert.match(details.textContent, /Check the content before allowing/);
        await act(async () => document.querySelector('[data-variant="allow-once"]').click());
        const request = socket.requests.at(-1);
        assert.deepEqual(request.params.answers, [{ question: 'Read protected file?', selected_options: ['allow_once'], card_id: 'exact-card' }]);
        assert.equal(header.getAttribute('aria-expanded'), 'true', 'action buttons do not collapse the prompt');
        await respond(socket, request);
        await runtimeAck(socket, 'foreign');
        assert.deepEqual(observed.results, []);
        assert.ok(prompt());
        await runtimeAck(socket, request.id);
        assert.deepEqual(observed.results, [true]);
        assert.equal(prompt(), null);
      });
    } finally {
      await i18n.changeLanguage(previousLanguage);
    }
  });
}

test('legacy caller cards are stripped, and blind or foreign permission answers send nothing', async () => mounted(async ({ socket, observed }) => {
  const answers = [{ selected_options: ['allow_once'], card_id: 'forged' }];
  assert.equal(await observed.api.sendUserAnswer(sessionId, 'sdk-request', answers, 'permission_interrupt'), false);
  await deliver(socket, payload());
  assert.equal(await observed.api.sendUserAnswer(sessionId, 'foreign', answers, 'permission_interrupt'), false);
  assert.equal(socket.requests.length, 0);
  let result;
  await act(async () => { result = observed.api.sendUserAnswer(sessionId, 'sdk-request', answers, 'permission_interrupt'); });
  const request = socket.requests.at(-1);
  assert.deepEqual(request.params.answers, [{ selected_options: ['allow_once'] }]);
  await respond(socket, request);
  assert.equal(await result, true);
}));

test('invalid or mixed Smart frames never display a legacy prompt', async () => mounted(async ({ socket }) => {
  for (const questions of [[question({ card_id: null })], [question({ card_id: '' })], [question({ card_id: 1 })],
    [question({ card_id: 'x'.repeat(513) })], [question(), question({ card_id: 'smart' })],
    [question({ card_id: 'a' }), question({ card_id: 'b' })], []]) {
    await deliver(socket, payload(questions));
    assert.equal(prompt(), null);
    assert.deepEqual(useChatStore.getState().getRuntime(sessionId).pendingQuestions, []);
  }
  assert.equal(socket.requests.length, 0);
}));

test('plan toggle retains processing, paused and ordinary ask guards', async () => mounted(async () => {
  assertPlanToggleAllowed(true);
  for (const setter of ['setProcessing', 'setPaused']) {
    await act(async () => useChatStore.getState()[setter](sessionId, true));
    assertPlanToggleAllowed(false);
    await act(async () => useChatStore.getState()[setter](sessionId, false));
    assertPlanToggleAllowed(true);
  }
  const ordinary = { ...payload(), source: 'ask_user', request_id: 'ordinary-question' };
  await act(async () => useChatStore.getState().enqueuePendingQuestion(sessionId, ordinary));
  assertPlanToggleAllowed(false);
  await act(async () => useChatStore.getState().consumePendingQuestion(sessionId, ordinary));
  assertPlanToggleAllowed(true);
}));

test('plan toggle waits for both cards and preserves a failed answer', async () => mounted(async ({ socket, observed }) => {
  await deliver(socket, payload([question({ card_id: 'first-card' })]));
  await deliver(socket, { ...payload([question({ card_id: 'second-card' })]), request_id: 'second-request' });
  const queueLength = () => useChatStore.getState().getRuntime(sessionId).pendingQuestions.length;
  assert.equal(queueLength(), 2);
  assertPlanToggleAllowed(false);
  await act(async () => document.querySelector('[data-variant="allow-once"]').click());
  await respond(socket, socket.requests.at(-1), false);
  assert.deepEqual(observed.results, [false]);
  assert.equal(queueLength(), 2);
  assertPlanToggleAllowed(false);
  for (const remaining of [1, 0]) {
    await act(async () => document.querySelector('[data-variant="allow-once"]').click());
    const request = socket.requests.at(-1);
    await respond(socket, request);
    assertPlanToggleAllowed(false);
    await runtimeAck(socket, request.id);
    assert.equal(queueLength(), remaining);
    assertPlanToggleAllowed(remaining === 0);
  }
  assert.deepEqual(observed.results, [false, true, true]);
}));

const toolCall = { id: 'write-1', name: 'write_file', arguments: { file_path: 'notes/summary.md' }, reviewer: automatic };
const toolResult = { toolCallId: 'write-1', toolName: 'write_file', result: 'File written.', success: true, reviewer: automatic };

for (const [name, props] of [['tool call', { toolCall }], ['tool result', { toolResult }]]) {
  test(`${name} shows approval only in expanded details`, async () => mounted(async ({ socket }) => {
    const header = document.querySelector('[data-testid="chat-panel-tool-call-card-header"]');
    assert.equal(header.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]'), null);
    assert.equal(document.querySelector('[data-testid="chat-panel-auto-reviewer-details"]'), null);
    await act(async () => header.click());
    assert.equal(header.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]'), null);
    assert.equal(document.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]').dataset.variant, 'approved');
    await act(async () => header.click());
    assert.equal(document.querySelector('[data-testid="chat-panel-auto-reviewer-details"]'), null);
    assert.equal(socket.requests.length, 0, 'expansion does not submit permission answers');
  }, createElement(ToolCallDisplay, props)));
}

test('tool group separates approval details from execution completion', async () => mounted(async ({ socket }) => {
  const header = document.querySelector('[data-testid="chat-panel-tool-tree-header"]');
  assert.equal(header.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]'), null);
  await act(async () => header.click());
  assert.equal(header.getAttribute('aria-expanded'), 'true');
  assert.equal(header.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]'), null);
  const details = document.querySelector('[data-testid="chat-panel-tool-execution-details"]');
  assert.equal(details.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]').dataset.variant, 'approved');
  assert.equal(details.querySelector('[data-testid="chat-panel-tool-execution-details-badge"]').dataset.variant, 'success');
  assert.equal(socket.requests.length, 0);
}, createElement(ToolGroupDisplay, {
  showAvatar: false,
  executions: [{ toolCallId: 'write-1', toolCall, result: toolResult, status: 'completed' }],
})));

test('multi-item review keeps the count and each item status out of the prompt header', async () => mounted(async () => {
  const header = document.querySelector('[data-testid="interaction-slot-auth-bar"]');
  assert.equal(document.querySelector('[data-testid="interaction-slot-auth-count"]').textContent, '(2)');
  assert.equal(header.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]'), null);
  await act(async () => header.click());
  const details = document.querySelectorAll('[data-testid="chat-panel-auto-reviewer-details"]');
  assert.equal(details.length, 2);
  assert.deepEqual([...details].map(item => item.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]').dataset.variant),
    ['manual', 'approved']);
  assert.equal(header.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]'), null);
}, createElement(AuthorizationPrompt, {
  pending: payload([question({ reviewer_metadata: manual }), question({ reviewer_metadata: automatic })]),
  onSubmit: async () => true,
})));


for (const answerFrom of ['a', 'b']) {
  test(`expert question is shared only with owner and can be answered from ${answerFrom}`, async () => mounted(async ({ socket }) => {
    setTeamOrganizationUiEnabled(true);
    const teams = [{ team_id: 'a', is_owner: true }, { team_id: 'b', display_name: 'Architecture' }, { team_id: 'c' }];
    const select = (selectedTeamId) => act(async () => {
      useTeamSelectorStore.setState({ runtimes: { [sessionId]: { teams, selectedTeamId } } });
    });
    const card = () => document.querySelector('[data-testid="interaction-slot-ix-question"]');
    try {
      useSessionStore.getState().setMode(sessionId, 'team');
      await select('a');
      await deliver(socket, { ...payload([question({ question: 'Cache?', options: [{ label: 'Redis', value: 'redis' }] })]),
        source: 'ask_user_interrupt', request_id: 'shared-ask-' + answerFrom, interrupt_id: 'intr-b', team_id: 'b' });
      assert.equal(card().textContent, 'Cache?');
      assert.match(document.querySelector('[data-testid="interaction-slot-ix-title-text"]').textContent, /Architecture/);
      await select('c');
      assert.equal(card(), null);
      await select('b');
      assert.equal(card().textContent, 'Cache?');
      await select(answerFrom);
      await act(async () => document.querySelector('.ix-option').click());
      await act(async () => document.querySelector('[data-testid="chat-panel-inline-question-submit"]').click());
      const req = socket.requests.at(-1);
      assert.equal(req.params.target_team_id, 'b');
      assert.equal(req.params.interrupt_id, 'intr-b');
      await respond(socket, req);
      assert.equal(card(), null);
      await select(answerFrom === 'a' ? 'b' : 'a');
      assert.equal(card(), null);
    } finally {
      await act(async () => {
        setTeamOrganizationUiEnabled(false);
        useTeamSelectorStore.getState().removeRuntime(sessionId);
      });
    }
  }, InteractionSlot));
}

test('expert expiry clears the shared card without removing a matching request from another team', async () => mounted(async ({ socket }) => {
  setTeamOrganizationUiEnabled(true);
  const teams = [{ team_id: 'a', is_owner: true }, { team_id: 'b' }, { team_id: 'c' }];
  const ask = { ...payload(), source: 'ask_user_interrupt', request_id: 'same-id', interrupt_id: 'intr' };
  const pending = team => useChatStore.getState().getTeamRuntime(sessionId, team).pendingQuestions.length;
  const expire = (team_id, interrupt_id) => act(async () => socket.receive({
    type: 'event', event: 'chat.ask_user_question_expired', payload: { ...ask, team_id, interrupt_id },
  }));
  try {
    useSessionStore.getState().setMode(sessionId, 'team');
    useTeamSelectorStore.setState({ runtimes: { [sessionId]: { teams, selectedTeamId: 'a' } } });
    for (const team_id of ['b', 'c']) await deliver(socket, { ...ask, team_id });
    await expire('b', 'older');
    assert.deepEqual([pending('b'), pending('c')], [1, 1]);
    await expire('b', 'intr');
    assert.deepEqual([pending('b'), pending('c')], [0, 1]);
    assert.ok(document.querySelector('[data-testid="interaction-slot-ix-question"]'));
    await expire('c', 'intr');
    assert.equal(document.querySelector('[data-testid="interaction-slot-ix-question"]'), null);
  } finally {
    setTeamOrganizationUiEnabled(false);
    useTeamSelectorStore.getState().removeRuntime(sessionId);
  }
}, InteractionSlot));

test('plan body and approval stay together on live delivery and team list restore', async () => mounted(async ({ socket }) => {
  setTeamOrganizationUiEnabled(true);
  const request = webClient.request;
  const chat = useChatStore.getState();
  const teams = [{ team_id: 'a', is_owner: true }, { team_id: 'b' }, { team_id: 'c' }];
  const plan = { ...payload(), source: 'confirm_interrupt', request_id: 'shared-plan',
    plan_approval_kind: 'plan_approval', plan_language: 'en' };
  const plans = runtime => runtime.messages.filter(m => m.id === 'plan-shared-plan').map(m => m.content);
  try {
    useSessionStore.getState().setMode(sessionId, 'team');
    useTeamSelectorStore.setState({ runtimes: { [sessionId]: { teams, selectedTeamId: 'a' } } });
    for (const team_id of ['b', 'c']) {
      await deliver(socket, { ...plan, team_id, plan_content: team_id });
      assert.deepEqual(plans(chat.getTeamRuntime(sessionId, team_id)), [team_id]);
    }
    const live = chat.getTeamRuntime(sessionId, 'b').pendingQuestions[0];
    assert.equal(live.planApprovalKind, 'plan_approval');
    assert.equal(live.planLanguage, 'en');
    assert.equal(live.planContent, 'b');
    chat.clearPendingQuestions(sessionId + '::b');
    webClient.request = async () => ({ teams: [teams[0], { ...teams[1], pending_question: { ...plan, plan_content: 'b' } }] });
    await act(async () => useTeamSelectorStore.getState().fetchTeams(sessionId));
    assert.deepEqual(chat.getTeamRuntime(sessionId, 'b').pendingQuestions, [live]);
    assert.deepEqual(plans(chat.getTeamRuntime(sessionId, 'b')), ['b']);
    assert.deepEqual(plans(chat.getRuntime(sessionId)), []);
  } finally {
    webClient.request = request;
    setTeamOrganizationUiEnabled(false);
    useTeamSelectorStore.getState().removeRuntime(sessionId);
  }
}));

test('answering a live expert question preserves other teams and sends the correct interrupt', async () => mounted(async ({ socket, observed }) => {
  setTeamOrganizationUiEnabled(true);
  const chat = useChatStore.getState();
  try {
    useSessionStore.getState().setMode(sessionId, 'team');
    const teams = [{ team_id: 'a', is_owner: true }, { team_id: 'b' }, { team_id: 'c' }];
    useTeamSelectorStore.setState({ runtimes: { [sessionId]: { teams, selectedTeamId: 'b' } } });
    for (const team of ['c', 'b']) {
      await deliver(socket, { ...payload(), source: 'ask_user_interrupt', team_id: team,
        request_id: 'ask-' + team, interrupt_id: 'intr-' + team });
    }
    assert.equal(chat.getRuntime(sessionId).pendingQuestions.length, 0);
    let result;
    await act(async () => {
      result = observed.api.sendUserAnswer(sessionId, 'ask-b', [
        { question: 'Cache?', selected_options: ['Redis'] },
      ], 'ask_user_interrupt');
    });
    const req = socket.requests.at(-1);
    assert.equal(req.params.target_team_id, 'b');
    assert.equal(req.params.interrupt_id, 'intr-b');
    await respond(socket, req);
    assert.equal(await result, true);
    assert.equal(chat.getTeamRuntime(sessionId, 'b').pendingQuestions.length, 0);
    assert.equal(chat.getTeamRuntime(sessionId, 'c').pendingQuestions[0].request_id, 'ask-c');
  } finally {
    setTeamOrganizationUiEnabled(false);
    useTeamSelectorStore.getState().removeRuntime(sessionId);
  }
}));

test('permission answers preserve a collaboration group after the experimental switch is off', async () => mounted(async ({ observed, socket }) => {
  const selection = { type: 'model_group', id: 'mgp-permission' };
  useSessionStore.getState().setSelectedModelSelection(sessionId, selection);
  await act(async () => socket.receive({ type: 'event', event: 'chat.ask_user_question', payload: payload() }));
  let result;
  await act(async () => { result = observed.api.sendUserAnswer(sessionId, 'sdk-request', [
    { question: 'Read protected file?', selected_options: ['allow_once'] },
  ], 'permission_interrupt'); });
  const request = socket.requests.at(-1);
  assert.equal(request.method, 'chat.send');
  assert.deepEqual(request.params.model_selection, selection);
  assert.equal(request.params.moa_enabled, undefined);
  await act(async () => socket.receive({ type: 'res', id: request.id, ok: true, payload: { accepted: true } }));
  assert.equal(await result, true);
}));

test('a permission answer echoes the event interrupt_id beside the unchanged request_id', async () => mounted(async ({ socket, observed }) => {
  await deliver(socket, { ...payload(), interrupt_id: 'intr_1', kind: 'permission' });
  const pending = useChatStore.getState().getRuntime(sessionId).pendingQuestions[0];
  assert.equal(pending.interruptId, 'intr_1');
  await act(async () => document.querySelector('[data-variant="allow-once"]').click());
  const request = socket.requests.at(-1);
  assert.equal(request.method, 'chat.send');
  assert.equal(request.params.interrupt_id, 'intr_1');
  assert.equal(request.params.request_id, 'sdk-request');
  await respond(socket, request);
  assert.deepEqual(observed.results, [true]);
}));

for (const [label, extra] of [['no', {}], ['an empty', { interrupt_id: '' }]]) {
  test(`an event with ${label} interrupt_id answers without the key`, async () => mounted(async ({ socket }) => {
    await deliver(socket, { ...payload(), ...extra });
    await act(async () => document.querySelector('[data-variant="allow-once"]').click());
    const request = socket.requests.at(-1);
    assert.equal(request.method, 'chat.send');
    assert.equal('interrupt_id' in request.params, false);
    await respond(socket, request);
  }));
}

test('a chat.user_answer echoes the event interrupt_id', async () => mounted(async ({ socket, observed }) => {
  await deliver(socket, {
    session_id: sessionId, request_id: 'other-request', interrupt_id: 'intr_2', kind: 'ask_user',
    source: 'skill_evolution_approval',
    questions: [{ header: 'Q', question: 'Continue?', options: [{ label: 'Yes' }] }],
  });
  let result;
  await act(async () => { result = observed.api.sendUserAnswer(sessionId, 'other-request', [
    { question: 'Continue?', selected_options: ['Yes'] },
  ]); });
  const request = socket.requests.at(-1);
  assert.equal(request.method, 'chat.user_answer');
  assert.equal(request.params.interrupt_id, 'intr_2');
  assert.equal(request.params.request_id, 'other-request');
  await respond(socket, request);
  assert.equal(await result, true);
  assert.deepEqual(useChatStore.getState().getRuntime(sessionId).pendingQuestions, []);
}, createElement('div')));

const skillPackageQuestion = {
  header: '发现可复用的技能包',
  question: '**技能包名称**\nexcel-to-word-report',
  options: [{ label: '创建技能包', value: 'install' }, { label: '暂不创建', value: 'defer' }],
};
const skillPackagePayload = {
  session_id: sessionId, request_id: 'symphony_experience_tool_conflict',
  source: 'skill_evolution_approval',
  evolution_meta: { rail_kind: 'symphony_experience', recipe_id: 'recipe-conflict', recipe_version: 1 },
  questions: [skillPackageQuestion],
};
const createPackageButton = () => document.querySelector('[data-testid="interaction-slot-skill-package-create-button"]');
const deferPackageButton = () => document.querySelector('[data-testid="interaction-slot-skill-package-defer-button"]');
const packageError = () => document.querySelector('[data-testid="interaction-slot-skill-package-error"]:not(.ui-toast--closing)');
const packageReceipt = async (socket, receipt) => act(async () => socket.receive({
  type: 'res', id: socket.requests.at(-1).id, ok: true, payload: receipt,
}));

for (const language of ['zh', 'en']) {
  test(`a name conflict is visible in ${language}, preserves the card, and allows deferral`, async () => {
    await i18n.changeLanguage(language);
    await mounted(async ({ socket, observed }) => {
      await deliver(socket, skillPackagePayload);
      await act(async () => createPackageButton().click());
      assert.equal(socket.requests.at(-1).method, 'chat.user_answer');
      assert.equal(createPackageButton().disabled, true);
      await packageReceipt(socket, { accepted: true, session_id: sessionId, request_id: skillPackagePayload.request_id });
      assert.deepEqual(observed.results, [], 'the Gateway admission ACK is not an installation result');
      assert.equal(createPackageButton().disabled, true);
      await act(async () => socket.receive({
        type: 'res', id: 'another-request', ok: true,
        payload: { accepted: true, resolved: true, installed: true },
      }));
      assert.deepEqual(observed.results, [], 'only the same RPC can settle this submission');
      await packageReceipt(socket, { accepted: false, resolved: false, installed: false, reason: 'skill_already_exists' });
      assert.deepEqual(observed.results, [false]);
      assert.equal(createPackageButton().disabled, false);
      assert.equal(deferPackageButton().disabled, false);
      assert.match(packageError().textContent, language === 'zh' ? /同名.*未覆盖/ : /same name.*not overwritten/);
      assert.equal(useChatStore.getState().getRuntime(sessionId).pendingQuestions.length, 1);
      await act(async () => deferPackageButton().click());
      assert.deepEqual(socket.requests.at(-1).params.answers[0].selected_options, ['defer']);
      await packageReceipt(socket, { accepted: true, resolved: true, installed: false, deferred: true });
      assert.deepEqual(observed.results, [false, true]);
      assert.equal(createPackageButton(), null);
      assert.deepEqual(useChatStore.getState().getRuntime(sessionId).pendingQuestions, []);
    });
  });
}

test('a missing final installation receipt times out without dismissing the card', async () => mounted(async ({ socket, observed }) => {
  const originalSetTimeout = window.setTimeout;
  let expireRequest;
  window.setTimeout = function (callback, delay, ...args) {
    const timer = originalSetTimeout.call(this, callback, delay, ...args);
    if (delay === 120000) expireRequest = () => { window.clearTimeout(timer); callback(...args); };
    return timer;
  };
  try {
    await i18n.changeLanguage('zh');
    await deliver(socket, skillPackagePayload);
    await act(async () => createPackageButton().click());
    assert.equal(typeof expireRequest, 'function', 'installation review has its own bounded deadline');
    await packageReceipt(socket, { accepted: true });
    assert.deepEqual(observed.results, []);
    await act(async () => expireRequest());
    assert.deepEqual(observed.results, [false]);
    assert.equal(createPackageButton().disabled, false);
    assert.match(packageError().textContent, /暂未确认.*检查技能列表/);
    assert.equal(useChatStore.getState().getRuntime(sessionId).pendingQuestions.length, 1);
  } finally {
    window.setTimeout = originalSetTimeout;
  }
}));

test('disconnect while awaiting the installation receipt keeps the card actionable', async () => mounted(async ({ socket, observed }) => {
  await i18n.changeLanguage('en');
  await deliver(socket, skillPackagePayload);
  await act(async () => createPackageButton().click());
  await packageReceipt(socket, { accepted: true });
  await act(async () => socket.close());
  assert.deepEqual(observed.results, [false]);
  assert.equal(createPackageButton().disabled, false);
  assert.equal(deferPackageButton().disabled, false);
  assert.match(packageError().textContent, /not yet confirmed.*Check My Skills/);
  assert.equal(useChatStore.getState().getRuntime(sessionId).pendingQuestions.length, 1);
}));

test('a matching chat.error ends the installation wait without accepting the card', async () => mounted(async ({ socket, observed }) => {
  await i18n.changeLanguage('zh');
  await deliver(socket, skillPackagePayload);
  await act(async () => createPackageButton().click());
  const request = socket.requests.at(-1);
  await packageReceipt(socket, { accepted: true });
  await runtimeAck(socket, request.id);
  await act(async () => socket.receive({
    type: 'event', event: 'chat.error',
    payload: { request_id: 'another-rpc', error: 'unrelated failure', code: 'INTERNAL_ERROR' },
  }));
  assert.deepEqual(observed.results, [], 'neither admission nor another request settles this answer');
  assert.equal(createPackageButton().disabled, true);
  await act(async () => socket.receive({
    type: 'event', event: 'chat.error',
    payload: { request_id: request.id, error: 'answer failed', code: 'INTERNAL_ERROR' },
  }));
  assert.deepEqual(observed.results, [false], 'the final error must not wait for the 120-second timeout');
  assert.equal(createPackageButton().disabled, false);
  assert.equal(deferPackageButton().disabled, false);
  assert.ok(packageError());
  assert.equal(useChatStore.getState().getRuntime(sessionId).pendingQuestions.length, 1);
  await act(async () => createPackageButton().click());
  await packageReceipt(socket, { accepted: true, resolved: true, installed: true });
  assert.deepEqual(observed.results, [false, true]);
  assert.equal(createPackageButton(), null);
}));

for (const receipt of [
  { accepted: false, resolved: false, installed: false, reason: 'install_failed' },
  { accepted: true, resolved: true, installed: false, reason: 'install_failed' },
  { accepted: false, resolved: false, reason: 'members_changed_reconfirm' },
]) {
  test(`failed installation (${JSON.stringify(receipt)}) stays retryable`, async () => {
    await i18n.changeLanguage('zh');
    await mounted(async ({ socket, observed }) => {
      await deliver(socket, skillPackagePayload);
      await act(async () => createPackageButton().click());
      await packageReceipt(socket, { ...receipt, details: ['sensitive internal path'] });
      assert.deepEqual(observed.results, [false]);
      assert.match(packageError().textContent, /创建技能包失败/);
      assert.doesNotMatch(packageError().textContent, /sensitive internal path/);
      await act(async () => createPackageButton().click());
      assert.equal(socket.requests.at(-1).params.request_id, skillPackagePayload.request_id);
      await packageReceipt(socket, { accepted: true, resolved: true, installed: true, newly_installed: true });
      assert.deepEqual(observed.results, [false, true]);
      assert.equal(createPackageButton(), null);
    });
  });
}

// ── #6361：集群会话建队后计划开关只读 ──────────────────────────────────────
// 集群的计划能力由建队时的 mode 决定（config_specs.py 按 is_team_plan_mode 挂
// leader 的 plan rails），且运行期 plan 状态同步显式跳过集群（plan.py 的
// `if resolved.is_team: return`）。建队后拨动开关改不了队伍行为，只会绕过动态
// 工作流的会话冻结锁，故建队后双向只读；单 agent 的 plan rails 常挂、每轮同步，
// 行为不变。
const teamLockSession = 'plan-gate-team-lock';
const setupPlanSession = ({ sessionId: sid, mode, messageCount }) => {
  const store = useSessionStore.getState();
  store.ensureRuntime(sid);
  store.setMode(sid, mode);
  store.setSessions([{ session_id: sid, title: sid, message_count: messageCount }]);
  useChatStore.getState().ensureRuntime(sid);
};
const cleanupPlanSession = (sid) => {
  useSessionStore.getState().setSessions([]);
  useSessionStore.getState().removeRuntime(sid);
  useChatStore.getState().removeRuntime(sid);
};
const planReasons = (sid) => [true, false].map((next) => evaluatePlanToggle(sid, next));

test('#6361 built team locks the plan toggle in both directions', () => {
  try {
    setupPlanSession({ sessionId: teamLockSession, mode: 'team', messageCount: 2 });
    for (const decision of planReasons(teamLockSession)) {
      assert.equal(decision.ok, false);
      assert.equal(decision.reason, 'plan.toolbarUnavailableTeamLocked');
    }
  } finally {
    cleanupPlanSession(teamLockSession);
  }
});

test('#6361 loaded messages alone also lock a team session', () => {
  try {
    setupPlanSession({ sessionId: teamLockSession, mode: 'team', messageCount: 0 });
    for (const decision of planReasons(teamLockSession)) assert.equal(decision.ok, true);
    useChatStore.getState().addMessage(teamLockSession, { id: 'm1', role: 'user', content: 'hi' });
    for (const decision of planReasons(teamLockSession)) {
      assert.equal(decision.reason, 'plan.toolbarUnavailableTeamLocked');
    }
  } finally {
    cleanupPlanSession(teamLockSession);
  }
});

test('#6361 new-conversation team draft stays switchable', () => {
  try {
    setupPlanSession({ sessionId: 'new', mode: 'team', messageCount: 3 });
    for (const decision of planReasons('new')) assert.equal(decision.ok, true);
  } finally {
    cleanupPlanSession('new');
  }
});

test('enterprise team plan lock follows team row existence, not message count', () => {
  const previousEdition = window.__JIUWENSWARM_EDITION__;
  try {
    window.__JIUWENSWARM_EDITION__ = 'enterprise';
    // 有历史但还没建队：仍可切换。
    setupPlanSession({ sessionId: teamLockSession, mode: 'team', messageCount: 2 });
    for (const decision of planReasons(teamLockSession)) assert.equal(decision.ok, true);
    // 团队行已存在（会话绑定 team_name）：双向锁定。
    useSessionStore.getState().setSessions([{
      session_id: teamLockSession,
      title: teamLockSession,
      message_count: 2,
      team_name: 'team-x',
    }]);
    for (const decision of planReasons(teamLockSession)) {
      assert.equal(decision.ok, false);
      assert.equal(decision.reason, 'plan.toolbarUnavailableTeamLocked');
    }
  } finally {
    window.__JIUWENSWARM_EDITION__ = previousEdition;
    cleanupPlanSession(teamLockSession);
  }
});

test('#6361 single-agent sessions keep toggling plan across rounds', () => {
  try {
    setupPlanSession({ sessionId: teamLockSession, mode: 'agent', messageCount: 9 });
    for (const decision of planReasons(teamLockSession)) assert.equal(decision.ok, true);
  } finally {
    cleanupPlanSession(teamLockSession);
  }
});

test('#6361 the team lock outranks busy so the hint never promises a later retry', () => {
  try {
    setupPlanSession({ sessionId: teamLockSession, mode: 'team', messageCount: 2 });
    useChatStore.getState().setProcessing(teamLockSession, true);
    for (const decision of planReasons(teamLockSession)) {
      assert.equal(decision.ok, false);
      assert.equal(decision.reason, 'plan.toolbarUnavailableTeamLocked');
    }
  } finally {
    cleanupPlanSession(teamLockSession);
  }
});

test('#6361 busy still owns the hint on sessions the team lock does not cover', () => {
  try {
    setupPlanSession({ sessionId: teamLockSession, mode: 'agent', messageCount: 2 });
    useChatStore.getState().setProcessing(teamLockSession, true);
    assert.equal(evaluatePlanToggle(teamLockSession, true).reason, 'plan.toolbarUnavailableProcessing');
    assert.equal(evaluatePlanToggle(teamLockSession, false).reason, 'plan.closeTagDisabled');
  } finally {
    cleanupPlanSession(teamLockSession);
  }
});

test('#6361 restored plan toggle yields to swarmflow', () => {
  // 恢复链路是 session.plan_status 的 in_plan；动态工作流是建队时冻结并落盘的
  // 会话级配置，两者都声明时以它为准，修复前误开过计划的脏会话因此不再两个开关同亮。
  assert.equal(resolveRestoredPlanActive(true, false), true);
  assert.equal(resolveRestoredPlanActive(true, true), false);
  assert.equal(resolveRestoredPlanActive(false, false), false);
  assert.equal(resolveRestoredPlanActive(undefined, false), false);
});

test('#6361 enabling swarmflow on restore extinguishes an already-lit plan tag', () => {
  // handleRestoreSession 先按 metadata.mode 点亮计划标签，swarmflow 配置要等
  // loadSessionMetadata 回来才 hydrate——所以「不点亮」的守卫管不了这条链路，
  // 必须在 swarmflow 置真的那一刻把计划灭掉，顺序才不影响结论。
  try {
    setupPlanSession({ sessionId: teamLockSession, mode: 'team', messageCount: 2 });
    usePlanStore.getState().setActive(teamLockSession, true);
    assert.equal(usePlanStore.getState().isActive(teamLockSession), true);

    assert.equal(enforceSwarmflowPlanPrecedence(teamLockSession), false, '未开动态工作流时不插手');
    assert.equal(usePlanStore.getState().isActive(teamLockSession), true);

    useSessionStore.getState().setSwarmflowActive(teamLockSession, true);
    assert.equal(enforceSwarmflowPlanPrecedence(teamLockSession), true);
    assert.equal(usePlanStore.getState().isActive(teamLockSession), false, '动态工作流开 → 计划必须灭');
  } finally {
    usePlanStore.getState().removeRuntime(teamLockSession);
    cleanupPlanSession(teamLockSession);
  }
});
