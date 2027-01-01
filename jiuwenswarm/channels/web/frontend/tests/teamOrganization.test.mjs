import test, { after } from 'node:test';
import { dedupeSessionMetadataRequest, metadataRequestKey } from '../src/services/sessionMetadataDedup.ts';

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import ts from 'typescript';
import { loadCallback } from './loadProductionCallback.mjs';
import { JSDOM } from 'jsdom';
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
const previousWindow = globalThis.window;
const previousDocument = globalThis.document;
const bootstrapDom = new JSDOM('', { url: 'http://localhost' });
globalThis.window = bootstrapDom.window;
globalThis.document = bootstrapDom.window.document;
after(() => {
  globalThis.window = previousWindow;
  globalThis.document = previousDocument;
  bootstrapDom.window.close();
});

await build({
  stdin: {
    contents: readFileSync(new URL('./fixtures/teamOrganizationExports.ts', import.meta.url), 'utf8') + `
export { ProcessListCard } from '../../src/components/teamArea/ProcessListCard';
export { buildProcessItems } from '../../src/components/teamArea/shared';
export { normalizeToolResultPayload } from '../../src/features/tool-events/toolEventNormalizer';
export { humanMemberDeliveries } from '../../src/features/humanMemberDeliveries';
export { AgentDetailModal } from '../../src/components/teamArea/AgentDetailModal';

export { memberToolResultFields, resolveMemberToolOwner, mergeRestoredExecutionEvents, upsertTeamMemberExecutionEvent } from '../../src/features/teamMemberExecutionMerge';
`,
    resolveDir: fileURLToPath(new URL('./fixtures/', import.meta.url)),
    sourcefile: 'teamOrganizationExports.ts',
    loader: 'ts',
  },
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  jsx: 'automatic',
  define: { 'import.meta.env': '{}' },
  loader: { '.svg': 'dataurl', '.png': 'dataurl', '.css': 'empty' },
  outfile: 'node_modules/.cache/team-organization/organization.mjs',
  plugins: [{
    name: 'svg-test',
    setup(builder) {
      builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'svg-test' }));
      builder.onLoad({ filter: /.*/, namespace: 'svg-test' }, () => ({
        contents: "export default 'svg';",
        loader: 'js',
      }));
    },
  }],
});

const {
  readComposerText,
  setTeamOrganizationUiEnabled,
  isTeamOrganizationUiEnabled,
  selectedExpertTeamId,
  directExpertRequest, maySnapshotRelightProcessing, shouldKeepLocalCronProcessing, isTeamAgentMode,
  expertTeamId,
  sendExpertMessage,
  organizationOwnerStopTarget,
  isOrganizationProcessing,
  useOrganizationProcessing,
  clearOrganizationRequests,
  startExpertRequest,
  finishExpertRequest,
  reconcileOrganizationRequests,
  organizationProcessingRevision,
  organizationOwnerStateRevision,
  useOrganizationConversationKey,
  isReachableTeamMemberStatus,
  useOrganizationEvents,
  useChatStore,
  useSessionStore,
  useTeamSelectorStore,
  applyTeamSnapshotToSession,
  webClient,
  OrgInfoPanel,
  OrganizationTeamsList,
  buildOrganizationTaskTree,
  TeamSelector,
  resolveOrganizationTeamIdentity,
  resolveOrganizationTeamLabel,
  useTeamOrganizationUiEnabled,
  useSettingsConfig,
  SettingsServicesProvider,
  parseHistoryJsonFileToPreviewMessages,
  parseOrganizationHistoryPanelRecords,
  restoreOrganizationGroupHistory,
  loadTeamHistoryPanelState,
  mergeUniqueMessages,
  toOwnerTeamMessage,
  setOrganizationOwnerStopped,
  isOrganizationOwnerStopped,
  expertProcessingSnapshot,
  MemberToolEventProjector,
  ProcessListCard,
  AgentDetailModal,
  buildProcessItems,
  memberToolResultFields,
  resolveMemberToolOwner,
  normalizeToolResultPayload,
  humanMemberDeliveries,
} = await import('../node_modules/.cache/team-organization/organization.mjs');

test('child member tools populate isolated process panels without duplicating Owner or Leader events', async () => {
  seed();
  const originalRuntimes = useSessionStore.getState().runtimes;
  useSessionStore.setState({ runtimes: { session: originalRuntimes.session } });
  setTeamOrganizationUiEnabled(true);
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const originals = { on: webClient.on, getState: webClient.getState, onStateChange: webClient.onStateChange };
  const callbacks = new Map();
  webClient.on = (event, callback) => { callbacks.set(event, callback); return () => callbacks.delete(event); };
  webClient.getState = () => 'disconnected';
  webClient.onStateChange = () => () => {};
  const root = createRoot(document.getElementById('root'));
  function Probe() {
    useOrganizationEvents();
    const events = useSessionStore((store) => store.runtimes['session::expert']?.teamMemberExecutionEvents);
    const items = buildProcessItems('solution_architect', [], [], [], events ?? [], (key) => key);
    return React.createElement(React.Fragment, null,
      React.createElement(ProcessListCard, { items, expandedIds: new Set(items.map(item => item.id)) }),
      React.createElement(AgentDetailModal, {
        agentName: 'solution_architect',
        state: { activeKey: 'activity', sections: [{ key: 'activity', label: 'Activity', icon: '', accent: 'blue', activity: [] }] },
        callRecordsSource: { sessionId: 'session::expert', memberId: 'solution_architect' },
        onClose() {},
      }),
    );
  }
  const payload = (team, member, id) => ({
    session_id: 'session', team_id: team, member_name: member, role: 'teammate',
    source: 'org_expert_background', request_id: 'round', timestamp: 1_700_000_000,
    tool_call: { id, name: 'claim_task', arguments: { task_id: 'task' } },
  });
  const emit = (event, value) => callbacks.get(event)({ payload: value });
  try {
    await act(async () => root.render(React.createElement(Probe)));
    const reviewFrame = (member, metadata) => ({
      ...payload('expert', member, 'shared-id'), tool_call: undefined,
      tool_name: 'claim_task', tool_call_id: 'shared-id', reviewer_metadata: metadata,
    });
    const waiting = { reviewer_status: 'manual', decision_source: 'auto_reviewer' };
    const denied = { final_reviewer_status: 'denied', decision_source: 'manual_approval' };
    await act(async () => emit('chat.tool_update', reviewFrame('solution_architect', waiting)));
    assert.equal(document.querySelectorAll('[data-testid="team-area-process-item"]').length, 0);
    assert.equal(document.querySelector('[data-testid="team-area-swarmflow-detail-modal-call-records-count"]').textContent, '0');
    await act(async () => {
      emit('chat.tool_call', payload('expert', 'solution_architect', 'shared-id'));
      emit('chat.tool_call', payload('expert', 'solution_architect', 'shared-id'));
      emit('chat.tool_call', payload('other-child', 'researcher', 'shared-id'));
      emit('chat.tool_call', payload('expert', 'reviewer', 'review-id'));
      for (const team of ['expert', 'other-child']) {
        emit('chat.tool_result', {
          ...payload(team, undefined, 'shared-id'), role: undefined, tool_call: undefined,
          tool_name: 'claim_task', tool_call_id: 'shared-id', result: 'claimed', success: true,
        });
      }
      emit('chat.tool_result', {
        ...reviewFrame('solution_architect', denied), result: 'denied', success: false,
      });
      emit('chat.tool_update', reviewFrame('solution_architect', waiting));
      emit('chat.tool_result', { ...reviewFrame('solution_architect', waiting), status: 'pending' });
      emit('chat.tool_call', { ...payload('expert', 'team_leader', 'leader-id'), role: 'leader' });
      emit('chat.tool_call', { ...payload('owner', 'owner-member', 'owner-id'), source: 'org_root_background' });
      emit('chat.tool_result', {
        ...payload('unselected', undefined, 'shared-id'), tool_call: undefined,
        tool_name: 'claim_task', tool_call_id: 'shared-id', result: 'unknown member',
      });
    });
    const runtimes = useSessionStore.getState().runtimes;
    const events = runtimes['session::expert'].teamMemberExecutionEvents;
    assert.equal(events.length, 3);
    assert.deepEqual(events.map(event => [event.member_id, event.kind]).sort(), [
      ['solution_architect', 'tool_call'], ['reviewer', 'tool_call'], ['solution_architect', 'tool_result'],
    ].sort());
    assert.equal(events[0].timestamp, 1_700_000_000_000);
    const call = events.find(event => event.member_id === 'solution_architect' && event.kind === 'tool_call');
    const result = events.find(event => event.kind === 'tool_result');
    assert.equal(call.tool_call_id, result.tool_call_id);
    assert.equal(result.tool_result.result, 'denied');
    assert.equal(result.tool_result.reviewer.decision_source, 'manual_approval');
    assert.equal(result.tool_result.success, false);
    assert.equal(result.tool_result.pending, undefined);
    const cards = document.querySelectorAll('[data-testid="chat-panel-auto-reviewer-details"]');
    assert.equal(cards.length, 1);
    assert.equal(cards[0].querySelector('[data-testid="chat-panel-auto-reviewer-badge"]').getAttribute('data-variant'), 'denied');
    const modal = document.querySelector('[data-testid="team-area-swarmflow-detail-modal"]');
    await act(async () => modal.querySelector('[data-testid="team-area-swarmflow-detail-modal-call-records-header"]').click());
    await act(async () => modal.querySelector('[data-testid="team-area-process-item-toggle"]').click());
    assert.equal(modal.querySelector('[data-testid="chat-panel-auto-reviewer-badge"]').getAttribute('data-variant'), 'denied');
    assert.deepEqual(runtimes['session::other-child'].teamMemberExecutionEvents.map(event => event.member_id),
      ['researcher', 'researcher']);
    assert.equal(runtimes.session.teamMemberExecutionEvents.length, 0);
    assert.equal(runtimes['session::unselected'], undefined);
    assert.ok(useChatStore.getState().runtimes['session::expert'].toolExecutions.get('leader-id'));
    await act(async () => setTeamOrganizationUiEnabled(false));
    assert.equal(callbacks.has('chat.tool_call'), false);
  } finally {
    await act(async () => root.unmount());
    useSessionStore.setState({ runtimes: originalRuntimes });
    setTeamOrganizationUiEnabled(false);
    Object.assign(webClient, originals);
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});

test('ordinary Team result callback merges review transitions that share the generic dedup key', () => {
  const source = ts.createSourceFile('useWebSocket.ts',
    readFileSync(new URL('../src/hooks/useWebSocket.ts', import.meta.url), 'utf8'), ts.ScriptTarget.Latest, true);
  let callback;
  function visit(node) {
    if (ts.isCallExpression(node) && node.expression.getText(source) === 'webClient.on'
        && node.arguments[0]?.text === 'chat.tool_result') {
      callback = node.arguments[1].getText(source);
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.ok(callback);
  const bindings = {
    useSessionStore,
    normalizeToolResultPayload,
    isEnterprise: () => false,
    shouldIgnoreBackgroundTurn: () => false,
    memberToolResultFields,
    resolveMemberToolOwner,
    resolveEventSessionId: (payload) => payload.session_id,
    shouldDropDuplicatedEvent: () => true,
    memberEventTimestampMs: (payload) => payload.timestamp,
    stableEventId: (...parts) => JSON.stringify(parts),
    stringifyCompact: String,
    isRecord: (value) => Boolean(value && typeof value === 'object'),
    isReplayedFrame: () => true,
    t: (key) => key,
  };
  const { outputText } = ts.transpileModule(`const callback = ${callback};`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None },
  });
  const onResult = new Function(...Object.keys(bindings), `${outputText}\nreturn callback;`)(...Object.values(bindings));

  const store = useSessionStore.getState();
  const session = 'approval-dedupe';
  store.ensureRuntime(session);
  useSessionStore.setState((state) => ({
    runtimes: { ...state.runtimes, [session]: { ...state.runtimes[session], mode: 'team' } },
  }));
  const send = (member_name, extras) => onResult({ payload: {
    session_id: session, member_name, role: 'teammate', request_id: 'round', timestamp: 1_700_000_000_000,
    tool_call_id: 'same-id', tool_name: 'bash', ...extras,
  } });
  const waiting = { status: 'pending', success: true, reviewer_metadata: { reviewer_status: 'manual' } };
  send('worker', waiting);
  send('worker', { success: false, reviewer_metadata: { final_reviewer_status: 'denied', decision_source: 'manual_approval' } });
  send('worker', waiting);
  send('worker', { success: true });
  send('second', { success: true, reviewer_metadata: { final_reviewer_status: 'approved', decision_source: 'auto_reviewer' } });
  const rows = store.getRuntime(session).teamMemberExecutionEvents;
  assert.equal(rows.length, 2);
  const worker = rows.find(item => item.member_id === 'worker');
  assert.equal(worker.tool_result.reviewer.final_reviewer_status, 'denied');
  assert.equal(worker.tool_result.success, false);
  assert.equal(worker.tool_result.pending, undefined);
  assert.equal(rows.find(item => item.member_id === 'second').tool_result.success, true);
  assert.equal(resolveMemberToolOwner(rows, { request_id: 'round' }, 'same-id'), undefined);
  assert.equal(resolveMemberToolOwner(rows, { role: 'leader' }, 'same-id'), undefined);
});

test('normalized Team results still project confirmed deliveries to human members', () => {
  const call = {
    kind: 'tool_call', member_id: 'writer', tool_name: 'send_message', tool_call_id: 'msg-call',
    tool_arguments: { targets: ['reader', 'designer'], content: 'Review report' },
  };
  const raw_output = { data: { type: 'multicast', delivered: ['reader'] } };
  const payload = { tool_name: 'send_message', tool_call_id: 'msg-call', success: false, raw_output };
  const result = {
    kind: 'tool_result', member_id: 'writer', tool_call_id: 'msg-call', timestamp: 1_700_000_000_000,
    tool_output: raw_output, ...memberToolResultFields(payload, normalizeToolResultPayload(payload)),
  };
  const participants = ['reader', 'designer'].map(member_id => ({ member_id, mode: 'human' }));
  const confirmed = humanMemberDeliveries([call, result], participants);
  assert.equal(confirmed.length, 1);
  assert.equal(JSON.parse(confirmed[0].content.slice('team.event:'.length)).event.to_member, 'reader');
  assert.deepEqual(humanMemberDeliveries([call, {
    ...result, tool_result: { ...result.tool_result, pending: true },
  }], participants), []);
});

test('history restores member tools by Team and preserves legacy behavior when organization UI is disabled', () => {
  seed();
  const records = ['owner', 'expert', 'another-child'].flatMap((team, index) => {
    const common = {
      session_id: 'session', mode: 'team', team_id: team, member_name: 'same-member', role: 'teammate',
      source: team === 'owner' ? 'org_root_background' : 'org_expert_background', timestamp: 1_700_000_000_000 + index,
    };
    return [
      { ...common, event_type: 'chat.tool_call', tool_call: { id: 'same-call', name: 'view_task', arguments: {} } },
      { ...common, event_type: 'chat.tool_result', tool_call_id: 'same-call', tool_name: 'view_task', result: team },
    ];
  });
  setTeamOrganizationUiEnabled(true);
  try {
    const state = parseOrganizationHistoryPanelRecords(records, 'session');
    assert.equal(state.executionEvents.length, 2);
    assert.equal(state.executionEvents[1].content, 'owner');
    assert.equal(state.organizationExecutionEvents.expert.length, 2);
    assert.equal(state.organizationExecutionEvents.expert[1].content, 'expert');
    assert.equal(state.organizationExecutionEvents['another-child'][1].content, 'another-child');
    setTeamOrganizationUiEnabled(false);
    const legacy = parseOrganizationHistoryPanelRecords(records, 'session');
    assert.equal(legacy.executionEvents.length, 6);
    assert.equal(legacy.organizationExecutionEvents, undefined);
  } finally {
    setTeamOrganizationUiEnabled(false);
  }
});

test('stopping Owner makes it idle while child execution and reconnect snapshots remain independent', () => {
  seed();
  const chat = useChatStore.getState();
  startExpertRequest('session::expert', 'child-round', 'org_expert_background');
  assert.equal(chat.getRuntime('session').isProcessing, true);
  const oldRevision = organizationProcessingRevision('session');
  setOrganizationOwnerStopped('session', true);
  assert.equal(chat.getRuntime('session').isProcessing, false);
  assert.equal(chat.getRuntime('session::expert').isProcessing, true);
  startExpertRequest('session', 'late-owner-round', 'org_root_delivery');
  // A late child event cannot relight the stopped Owner's Stop button.
  startExpertRequest('session::expert', 'child-finalize', 'org_expert_background');
  assert.equal(chat.getRuntime('session').isProcessing, false);
  reconcileOrganizationRequests('session', 'owner', [], oldRevision, [], false);
  assert.equal(isOrganizationOwnerStopped('session'), true);
  reconcileOrganizationRequests('session', 'owner', [
    { team_id: 'expert', request_id: 'child-round', source: 'org_expert_background' },
  ], organizationProcessingRevision('session'), [], true);
  assert.equal(chat.getRuntime('session').isProcessing, false);
  assert.equal(chat.getRuntime('session::expert').isProcessing, true);
  setOrganizationOwnerStopped('session', false);
  assert.equal(isOrganizationProcessing('session'), true);
  clearOrganizationRequests('session');
  assert.equal(isOrganizationOwnerStopped('session'), false);
});

test('Owner history roster excludes expert and Summary members even when those Teams are no longer listed', () => {
  seed();
  // Uninstalled/stopped child Teams may be missing from the current selector roster.
  useTeamSelectorStore.setState({ runtimes: {
    session: { teams: [{ team_id: 'owner', is_owner: true }], selectedTeamId: 'owner' },
  } });
  const memberRecord = (team, member, source) => ({
    session_id: 'session', mode: 'team', event_type: 'chat.tool_call', team_id: team, source,
    role: 'teammate', member_name: member, timestamp: 1_700_000_000_000,
    tool_call: { id: `call-${member}`, name: 'view_task', arguments: {} },
  });
  const records = [
    memberRecord('owner', 'owner-member', 'org_root_background'),
    memberRecord('removed-expert', 'solution_architect', 'org_expert_background'),
    memberRecord('removed-summary', 'source-integrator', 'org_summary_background'),
    memberRecord('removed-summary', 'delivery-drafter', 'org_summary_background'),
  ];
  setTeamOrganizationUiEnabled(true);
  try {
    const state = parseOrganizationHistoryPanelRecords(records, 'session');
    assert.deepEqual(state.members.map(member => member.member_id), ['owner-member']);
    assert.equal(state.organizationExecutionEvents['removed-expert'].length, 1);
    assert.equal(state.organizationExecutionEvents['removed-summary'].length, 2);
    setTeamOrganizationUiEnabled(false);
    assert.equal(parseOrganizationHistoryPanelRecords(records, 'session').members.length, 4);
  } finally {
    setTeamOrganizationUiEnabled(false);
  }
});

test('child shutdown does not remove a same-named Owner member during history restore', () => {
  seed();
  const ownerRecord = {
    session_id: 'session', mode: 'team', event_type: 'chat.tool_call', team_id: 'owner',
    source: 'org_root_background', role: 'teammate', member_name: 'shared-member', timestamp: 1_700_000_000_000,
    tool_call: { id: 'owner-call', name: 'view_task', arguments: {} },
  };
  const shutdown = {
    session_id: 'session', mode: 'team', event_type: 'team.member', team_id: 'expert',
    source: 'org_expert_background', timestamp: 1_700_000_001_000,
    event: { type: 'team.member.shutdown', member_id: 'shared-member', target_status: 'shut_down' },
  };
  setTeamOrganizationUiEnabled(true);
  try {
    const ownerOnly = parseOrganizationHistoryPanelRecords([ownerRecord], 'session');
    const mixed = parseOrganizationHistoryPanelRecords([ownerRecord, shutdown], 'session');
    assert.deepEqual(mixed.members, ownerOnly.members);
    assert.deepEqual(mixed.members.map(member => member.member_id), ['shared-member']);
    assert.deepEqual(mixed.executionEvents, ownerOnly.executionEvents);
    setTeamOrganizationUiEnabled(false);
    assert.deepEqual(parseOrganizationHistoryPanelRecords([ownerRecord, shutdown], 'session').members, []);
  } finally {
    setTeamOrganizationUiEnabled(false);
  }
});

function seed() {
  clearOrganizationRequests('session');
  setTeamOrganizationUiEnabled(false);
  useChatStore.getState().ensureRuntime('session');
  useSessionStore.getState().ensureRuntime('session');
  useSessionStore.getState().setTeamMembers('session', [{ member_id: 'owner-member', id: 'owner', timestamp: 1 }]);
  useTeamSelectorStore.setState({
    runtimes: {
      session: {
        selectedTeamId: 'expert',
        teams: [
          { team_id: 'owner', is_owner: true },
          { team_id: 'expert', is_owner: false },
        ],
      },
    },
  });
}


for (const scenario of [
  { name: 'expert team', mode: 'team', enabled: true, teamId: 'expert', intent: 'cancel' },
  { name: 'owner foreground', mode: 'team', enabled: true, teamId: 'owner', intent: 'cancel' },
  { name: 'owner team', mode: 'team', enabled: true, teamId: 'owner', intent: 'cancel' },
  { name: 'disabled organization UI', mode: 'team', enabled: false, teamId: 'expert', intent: 'pause' },
  { name: 'agent', mode: 'agent', enabled: false, teamId: 'owner', intent: 'cancel' },
]) {
  test(`composer Stop sends the supported intent for ${scenario.name}`, async () => {
    seed();
    setTeamOrganizationUiEnabled(scenario.enabled);
    useSessionStore.getState().setMode('session', scenario.mode);
    useTeamSelectorStore.setState((state) => ({
      runtimes: { session: { ...state.runtimes.session, selectedTeamId: scenario.teamId,
        teams: state.runtimes.session.teams.map((team) => ({ ...team, organization_id: 'org' })) } },
    }));
    if (scenario.name === 'expert team') startExpertRequest('session::expert', 'expert-turn');
    if (scenario.name === 'owner team') startExpertRequest('session', 'background', 'org_root_background');
    if (scenario.name === 'owner foreground') useChatStore.getState().setProcessing('session', true);
    const calls = [];
    const pending = [];
    const originalRequest = webClient.request;
    const dom = new JSDOM('<div id="root"></div>');
    const previousWindow = globalThis.window;
    const previousDocument = globalThis.document;
    globalThis.window = dom.window;
    globalThis.document = dom.window.document;
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    webClient.request = async (method, params) => {
      calls.push({ method, params });
      // Match AgentServer: targeted expert cancellation only accepts cancel.
      assert.equal(params.target_team_id ? params.intent === 'cancel' : true, true);
      return { success: true };
    };
    const fail = (error) => assert.fail(error);
    const interrupt = loadCallback('hooks/useWebSocket.ts', 'interrupt', {
      pauseSettleGuardRef: { current: new Set() },
      selectedExpertTeamId, directExpertRequest,
      organizationOwnerStopTarget,
      setOrganizationOwnerStopped,
      isOrganizationOwnerStopped,
      useChatStore,
      closeActiveTeamLeaderMessages() {},
      sendExpertMessage,
      request: loadCallback('hooks/useWebSocket.ts', 'request', { webClient }),
      useSessionStore,
      getSessionWorkContext: () => ({}),
      resolveOutgoingMode: (_sessionId, mode) => mode,
      onErrorRef: { current: fail },
      t: (key) => key,
    });
    const controls = Object.fromEntries(['pause', 'cancel'].map((intent) => {
      const callback = loadCallback('hooks/useWebSocket.ts', intent, {
        interrupt, useChatStore,
        organizationOwnerStopTarget,
        useSubagentStore: { getState: () => ({ markRunningSubagentsCancelled() {} }) },
        onErrorRef: { current: fail },
        t: (key) => key,
      });
      return [intent, (sessionId) => {
        const task = callback(sessionId);
        pending.push(task);
        return task;
      }];
    }));
    const onCancel = loadCallback('App.tsx', 'handleCancel', {
      sessionIdRef: { current: 'session' },
      NEW_CONVERSATION_ID: 'new',
      useGoalStore: { getState: () => ({ runtimes: {} }) },
      useChatStore,
      mode: scenario.mode,
      organizationOwnerStopTarget,
      cancelAgentConversation: loadCallback('App.tsx', 'cancelAgentConversation', {
        useChatStore, useSessionStore, cancel: controls.cancel, useGoalStore: { getState: () => ({ runtimes: {} }) },
      }),
      ...controls,
    });
    const onClick = loadCallback('components/ChatPanel/InputArea.tsx', 'handleSendButtonClick', {
      landingSubmitting: false,
      showStop: true,
      onCancel,
      handleSubmit: () => assert.fail('Stop must not send a new message'),
    });
    const root = createRoot(document.getElementById('root'));
    try {
      await act(async () => root.render(React.createElement('button', { onClick }, 'Stop')));
      await act(async () => {
        document.querySelector('button').click();
        await Promise.all(pending);
      });
      assert.equal(calls.length, 1);
      assert.equal(calls[0].method, 'chat.interrupt');
      assert.equal(calls[0].params.session_id, 'session');
      assert.equal(calls[0].params.intent, scenario.intent);
      if (scenario.name === 'expert team') assert.equal(calls[0].params.turn_request_id, 'expert-turn');
      assert.equal(calls[0].params.mode, scenario.mode);
      assert.equal(
        calls[0].params.target_team_id,
        scenario.enabled && scenario.mode === 'team' ? scenario.teamId : undefined,
      );
      if (scenario.enabled && scenario.teamId === 'owner') {
        assert.equal(calls[0].params.organization_owner_stop, true);
        assert.equal(calls[0].params.organization_stop, undefined);
      }
    } finally {
      await act(async () => root.unmount());
      webClient.request = originalRequest;
      dom.window.close();
      globalThis.window = previousWindow;
      globalThis.document = previousDocument;
      delete globalThis.IS_REACT_ACT_ENVIRONMENT;
      setTeamOrganizationUiEnabled(false);
    }
  });
}

for (const source of ['org_expert_background', 'org_summary_background', 'org_root_background', 'org_root_delivery']) {
  test(`background lifecycle stays busy across Team selection: ${source}`, async () => {
    seed();
    clearOrganizationRequests('session');
    useChatStore.getState().setProcessing('session', false);
    const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
    globalThis.window = dom.window;
    globalThis.document = dom.window.document;
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    const listeners = new Map();
    const original = webClient.on;
    webClient.on = (event, handler) => { listeners.set(event, handler); return () => listeners.delete(event); };
    const root = createRoot(document.getElementById('root'));
    function Probe() {
      useOrganizationEvents();
      const key = useOrganizationConversationKey('session');
      const teamBusy = useChatStore((state) => state.runtimes[key]?.isProcessing ?? false);
      const organizationBusy = useOrganizationProcessing('session');
      return React.createElement('output', null, `${key}:${key === 'session' ? organizationBusy || teamBusy : teamBusy}`);
    }
    const emit = (event, requestId, extra = {}) => listeners.get(event)({ payload: {
      session_id: 'session', team_id: 'expert', source, request_id: requestId, ...extra,
    } });
    const select = (team) => useTeamSelectorStore.setState((state) => ({ runtimes: {
      ...state.runtimes, session: { ...state.runtimes.session, selectedTeamId: team },
    } }));
    try {
      await act(async () => { setTeamOrganizationUiEnabled(true); root.render(React.createElement(Probe)); });
      await act(async () => emit('chat.processing_status', 'background-a', { is_processing: true }));
      assert.equal(document.querySelector('output').textContent, 'session::expert:true');
      await act(async () => select('owner'));
      assert.equal(document.querySelector('output').textContent, 'session:true');
      assert.equal(organizationOwnerStopTarget('session'), 'owner');
      assert.equal(useChatStore.getState().getRuntime('session').isProcessing, true);
      await act(async () => {
        emit('chat.processing_status', 'background-b', { is_processing: true });
        emit('org.turn_completed', 'background-a');
        emit('chat.processing_status', 'background-a', { is_processing: false });
      });
      assert.equal(isOrganizationProcessing('session'), true);
      await act(async () => select('expert'));
      assert.equal(document.querySelector('output').textContent, 'session::expert:true');
      // Every matching error releases its request, including member and legacy frames.
      await act(async () => emit('chat.error', 'background-b', { role: 'teammate', error: 'member failed' }));
      assert.equal(useChatStore.getState().getRuntime('session::expert').isProcessing, false);
      await act(async () => emit('chat.processing_status', 'background-b', { is_processing: false }));
      assert.equal(document.querySelector('output').textContent, 'session::expert:false');
      assert.equal(isOrganizationProcessing('session'), false);
      // Owner background work uses the Owner key and also settles correctly.
      await act(async () => {
        select('owner');
        emit('chat.processing_status', 'owner-round', { team_id: 'owner', source: 'org_root_background', is_processing: true });
      });
      assert.equal(document.querySelector('output').textContent, 'session:true');
      await act(async () => emit('chat.processing_status', 'owner-round', {
        team_id: 'owner', source: 'org_root_background', is_processing: false,
      }));
      assert.equal(document.querySelector('output').textContent, 'session:false');
    } finally {
      await act(async () => root.unmount());
      clearOrganizationRequests('session');
      setTeamOrganizationUiEnabled(false);
      webClient.on = original;
      dom.window.close();
      delete globalThis.window;
      delete globalThis.document;
    }
  });
}

test('authoritative Team list restores active rounds and rejects a snapshot racing a new send', async () => {
  seed();
  clearOrganizationRequests('session');
  setTeamOrganizationUiEnabled(true);
  const original = webClient.request;
  const teams = useTeamSelectorStore.getState().runtimes.session.teams;
  const runtimes = { ...useChatStore.getState().runtimes };
  delete runtimes['session::expert'];
  useChatStore.setState({ runtimes });
  try {
    webClient.request = async () => ({ teams, organization_requests: [
      { team_id: 'expert', request_id: 'recovered', source: 'org_expert_background' },
      { team_id: 'owner', request_id: 'root', source: 'org_root_delivery' },
    ] });
    await useTeamSelectorStore.getState().fetchTeams('session');
    assert.equal(isOrganizationProcessing('session'), true);
    assert.equal(useChatStore.getState().getRuntime('session::expert').isProcessing, true);
    let finish;
    webClient.request = () => new Promise((resolve) => { finish = resolve; });
    const pending = useTeamSelectorStore.getState().fetchTeams('session');
    startExpertRequest('session::expert', 'newer');
    finish({ teams, organization_requests: [] });
    await pending;
    assert.equal(useChatStore.getState().getRuntime('session::expert').isProcessing, true);
    webClient.request = async () => ({ teams, organization_requests: [], expert_requests: [] });
    await useTeamSelectorStore.getState().fetchTeams('session');
    assert.equal(isOrganizationProcessing('session'), false);
    assert.equal(useChatStore.getState().getRuntime('session::expert').isProcessing, false);
    // A direct question to an expert must not make an idle Owner look active.
    startExpertRequest('session::expert', 'direct');
    assert.equal(isOrganizationProcessing('session'), false);
  } finally {
    clearOrganizationRequests('session');
    setTeamOrganizationUiEnabled(false);
    webClient.request = original;
  }
});

test('organization composer preserves Send for a follow-up draft', () => {
  const source = ts.createSourceFile('InputArea.tsx', readFileSync(
    new URL('../src/components/ChatPanel/InputArea.tsx', import.meta.url), 'utf8',
  ), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  let expression;
  let runningWork;
  function visit(node) {
    if (ts.isVariableDeclaration(node) && node.name.getText(source) === 'showStop') expression = node.initializer.getText(source);
    if (ts.isVariableDeclaration(node) && node.name.getText(source) === 'hasRunningWork') {
      runningWork = node.initializer.getText(source);
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.ok(expression);
  const bindings = {
    landingSubmitting: false, isProcessing: true, isPaused: false, isTeamMode: true,
    ownerOrganizationIsProcessing: false, organizationEnabled: true, hasDraft: true, hasPendingQuestion: false,
  };
  const evaluate = (overrides) => {
    const values = { ...bindings, ...overrides };
    const body = `const hasRunningWork = ${runningWork}; return ${expression};`;
    return new Function(...Object.keys(values), body)(...Object.values(values));
  };
  assert.equal(evaluate({}), false);
  assert.equal(evaluate({ hasPendingQuestion: true }), true);
  assert.equal(evaluate({ hasDraft: false }), true);
  assert.equal(evaluate({ isProcessing: false }), false);
  assert.equal(evaluate({ organizationEnabled: false }), false);
  assert.equal(evaluate({ isTeamMode: false }), false);
  assert.equal(evaluate({ isPaused: true, hasDraft: false }), false);
  assert.equal(evaluate({ isPaused: true, hasDraft: false, ownerOrganizationIsProcessing: true }), true);
});

test('missing/false config cannot select an expert, enabling makes selection explicit', () => {
  seed();
  assert.equal(isTeamOrganizationUiEnabled(), false);
  assert.equal(selectedExpertTeamId('session'), null);
  setTeamOrganizationUiEnabled('true');
  assert.equal(selectedExpertTeamId('session'), 'expert');
  setTeamOrganizationUiEnabled('false');
  assert.equal(selectedExpertTeamId('session'), null);
});

test('root background routing uses Team identity only when the organization UI is enabled', () => {
  seed();
  const expert = { team_id: 'expert', source: 'org_root_background' };
  assert.equal(expertTeamId(expert, 'session'), null);
  setTeamOrganizationUiEnabled(true);
  assert.equal(expertTeamId(expert, 'session'), 'expert');
  assert.equal(expertTeamId({ team_id: 'owner', source: 'org_root_delivery' }, 'session'), null);
  assert.equal(expertTeamId({ content: 'normal chat' }, 'session'), null);
  setTeamOrganizationUiEnabled(false);
  assert.equal(expertTeamId(expert, 'session'), null);
});

test('expert processing survives ACKs and selection changes, and settles only matching requests', async () => {
  seed();
  const chat = useChatStore.getState();
  chat.setProcessing('session', false);
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const listeners = new Map();
  const originalOn = webClient.on;
  const originalRequest = webClient.request;
  webClient.on = (event, handler) => {
    listeners.set(event, handler);
    return () => listeners.delete(event);
  };
  let sequence = 0;
  let fail = false;
  const calls = [];
  webClient.request = async (method, params, options) => {
    calls.push({ method, params });
    options.onRequestId(`direct-${++sequence}`);
    if (fail) throw new Error('send failed');
    return { accepted: true };
  };
  function Probe() { useOrganizationEvents(); return null; }
  const root = createRoot(document.getElementById('root'));
  const emit = (event, id, extra = {}) => listeners.get(event)({ payload: {
    session_id: 'session', team_id: 'expert', source: 'org_expert_direct', request_id: id, ...extra,
  } });
  const select = (teamId) => useTeamSelectorStore.setState((state) => ({
    runtimes: { ...state.runtimes, session: { ...state.runtimes.session, selectedTeamId: teamId } },
  }));
  const busy = (key = 'session::expert') => chat.getRuntime(key)?.isProcessing;
  try {
    await act(async () => {
      setTeamOrganizationUiEnabled(true);
      root.render(React.createElement(Probe));
    });
    assert.equal(await sendExpertMessage('first question', 'session'), true);
    assert.equal(busy(), true);
    assert.equal(busy('session'), false);
    emit('chat.processing_status', 'direct-1', { is_processing: true });
    select('owner');
    emit('chat.delta', 'direct-1', { content: 'partial reply' });
    emit('chat.processing_status', 'direct-1', { is_processing: false });
    assert.equal(busy(), false);
    assert.equal(busy('session'), false);
    assert.equal(chat.getRuntime('session::expert').messages.at(-1).isStreaming, false);
    assert.equal(calls[0].params.target_team_id, 'expert');

    // Two requests for the same expert can finish in either order.
    select('expert');
    await sendExpertMessage('second question', 'session');
    await sendExpertMessage('third question', 'session');
    emit('chat.processing_status', 'direct-3', { is_processing: false });
    assert.equal(busy(), true);
    emit('org.turn_completed', 'direct-1');
    emit('chat.error', 'direct-1', { error: 'late error' });
    assert.equal(busy(), true);
    emit('org.turn_completed', 'background-turn');
    assert.equal(busy(), true);
    emit('chat.error', 'direct-2', { error: 'execution failed' });
    assert.equal(busy(), false);
    assert.equal(chat.getRuntime('session::expert').messages.at(-1).content, 'execution failed');

    // Other teams and the owner keep their own running state.
    chat.setProcessing('session', true);
    chat.ensureTeamRuntime('session', 'other');
    emit('chat.processing_status', 'other-request', { team_id: 'other', is_processing: true });
    await sendExpertMessage('fourth question', 'session');
    emit('chat.processing_status', 'direct-4', { is_processing: false });
    assert.equal(busy(), false);
    assert.equal(busy('session::other'), true);
    assert.equal(busy('session'), true);
    emit('chat.processing_status', 'other-request', { team_id: 'other', is_processing: false });
    assert.equal(busy('session::other'), false);

    fail = true;
    await assert.rejects(sendExpertMessage('failed send', 'session'), /send failed/);
    assert.equal(busy(), false);
    assert.equal(busy('session'), true);
    chat.setProcessing('session', false);
  } finally {
    await act(async () => root.unmount());
    setTeamOrganizationUiEnabled(false);
    webClient.on = originalOn;
    webClient.request = originalRequest;
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});

for (const { endedWhileOffline, organizationSnapshot } of [true, false].flatMap((endedWhileOffline) =>
  [true, false].map((organizationSnapshot) => ({ endedWhileOffline, organizationSnapshot })))) {
  test(`expert reconnect reconciles ACKed requests, ended offline=${endedWhileOffline}, organization snapshot=${organizationSnapshot}`, async () => {
    seed();
    const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
    globalThis.window = dom.window;
    globalThis.document = dom.window.document;
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    const originals = { on: webClient.on, request: webClient.request, getState: webClient.getState, onStateChange: webClient.onStateChange };
    const listeners = new Map();
    let state = 'ready';
    let stateChanged;
    let tick;
    let serverRequests = [];
    let sequence = 0;
    let delayedSnapshot;
    webClient.on = (event, handler) => { listeners.set(event, handler); return () => listeners.delete(event); };
    webClient.getState = () => state;
    webClient.onStateChange = (handler) => { stateChanged = handler; return () => { stateChanged = undefined; }; };
    dom.window.setInterval = (callback) => { tick = callback; return 1; };
    dom.window.clearInterval = () => {};
    webClient.request = async (method, params, options) => {
      if (method === 'team.list') {
        if (delayedSnapshot) return new Promise((resolve) => { delayedSnapshot.resolve = resolve; });
        return organizationSnapshot ? {
          expert_requests: [],
          teams: useTeamSelectorStore.getState().runtimes.session.teams,
          organization_requests: serverRequests.map((item) => ({ ...item, source: 'org_expert_background' })),
        } : { expert_requests: serverRequests };
      }
      options.onRequestId(`reconnect-${++sequence}`);
      return { accepted: true };
    };
    function Probe() { useOrganizationEvents(); return null; }
    const root = createRoot(document.getElementById('root'));
    const busy = () => useChatStore.getState().getRuntime('session::expert').isProcessing;
    const emit = (event, extra = {}) => listeners.get(event)({ payload: {
      session_id: 'session', team_id: 'expert', source: 'org_expert_direct', ...extra,
    } });
    try {
      await act(async () => { setTeamOrganizationUiEnabled(true); root.render(React.createElement(Probe)); });
      await sendExpertMessage('accepted before disconnect', 'session');
      assert.equal(busy(), true);
      state = 'reconnecting';
      stateChanged(state);
      assert.equal(busy(), false);
      serverRequests = endedWhileOffline ? [] : [{ team_id: 'expert', request_id: 'reconnect-1' }];
      await act(async () => { state = 'ready'; stateChanged(state); });
      assert.equal(busy(), !endedWhileOffline);
      assert.equal(isOrganizationProcessing('session'), organizationSnapshot && !endedWhileOffline);
      // If it was still running, a lost terminal is repaired by the periodic query.
      serverRequests = [];
      await act(async () => tick());
      assert.equal(busy(), false);
      await sendExpertMessage('new question after reconnect', 'session');
      emit('chat.processing_status', { request_id: 'reconnect-1', is_processing: false });
      assert.equal(busy(), true);
      emit('chat.interrupt_result', { success: true, cancelled_request_ids: ['reconnect-2'] });
      assert.equal(busy(), false);

      assert.equal(isOrganizationProcessing('session'), false);

      // A snapshot started before a new send must not clear the newer request.
      await sendExpertMessage('third question', 'session');
      delayedSnapshot = {};
      tick();
      await sendExpertMessage('fourth question', 'session');
      await act(async () => delayedSnapshot.resolve({ expert_requests: [] }));
      assert.equal(busy(), true);
      delayedSnapshot = undefined;
      await act(async () => tick());
      assert.equal(busy(), false);
      await sendExpertMessage('close session', 'session');
      listeners.get('session.deleted')({ payload: { session_id: 'session' } });
      assert.equal(busy(), false);
    } finally {
      await act(async () => root.unmount());
      setTeamOrganizationUiEnabled(false);
      Object.assign(webClient, originals);
      dom.window.close();
      delete globalThis.window;
      delete globalThis.document;
    }
  });
}

test('organization chunks group by gateway request ID and leave Owner messages untouched', async () => {
  seed();
  useChatStore.getState().ensureTeamRuntime('session', 'expert');
  useChatStore.getState().replaceHistoryMessages('session::expert', []);
  const ownerMessages = useChatStore.getState().getRuntime('session').messages;
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const listeners = new Map();
  const original = webClient.on;
  webClient.on = (name, handler) => {
    listeners.set(name, handler);
    return () => listeners.delete(name);
  };
  function Probe() { useOrganizationEvents(); return null; }
  const root = createRoot(document.getElementById('root'));
  const emit = (event, requestId, content) => listeners.get(event)({ payload: {
    session_id: 'session', team_id: 'expert', source: 'org_root_background',
    member_name: 'team_leader', request_id: requestId, content,
  } });
  try {
    await act(async () => {
      setTeamOrganizationUiEnabled(true);
      root.render(React.createElement(Probe));
    });
    await act(async () => {
      emit('chat.reasoning', 'round-a', '先核对');
      emit('chat.reasoning', 'round-a', '来源。');
      emit('chat.delta', 'round-a', '**处理');
      emit('chat.delta', 'round-b', '另一个请求');
      emit('chat.delta', 'round-a', '结论**：完成。');
      emit('chat.final', 'round-a', '**处理结论**：完成。');
      emit('chat.final', 'round-b', '另一个请求');
    });
    const messages = useChatStore.getState().getRuntime('session::expert').messages;
    assert.deepEqual(messages.map((message) => message.content), ['**处理结论**：完成。', '另一个请求']);
    assert.ok(messages.every((message) => message.isStreaming === false));
    const reasoning = useChatStore.getState().getRuntime('session::expert').reasoningSegments;
    assert.equal(reasoning.at(-1).text, '先核对来源。');
    assert.equal(reasoning.at(-1).closed, true);
    assert.deepEqual(useChatStore.getState().getRuntime('session').messages, ownerMessages);
    await act(async () => setTeamOrganizationUiEnabled(false));
    assert.equal(listeners.size, 0);
  } finally {
    await act(async () => root.unmount());
    setTeamOrganizationUiEnabled(false);
    webClient.on = original;
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});

async function withOrganizationPanel(request, run, { enabled = true } = {}) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost', pretendToBeVisual: true });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const originalRequest = webClient.request;
  const originalOn = webClient.on;
  const listeners = new Map();
  const calls = [];
  webClient.request = async (method, params) => {
    calls.push({ method, params });
    return request(method, params);
  };
  webClient.on = (event, handler) => {
    listeners.set(event, handler);
    return () => listeners.delete(event);
  };
  useTeamSelectorStore.setState({ runtimes: {} });
  useChatStore.getState().setActiveSessionId('session');
  setTeamOrganizationUiEnabled(enabled);
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => root.render(React.createElement(OrgInfoPanel)));
    await run({ calls, listeners, root, dom });
  } finally {
    await act(async () => root.unmount());
    setTeamOrganizationUiEnabled(false);
    webClient.request = originalRequest;
    webClient.on = originalOn;
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
}

const ownerList = { teams: [{ team_id: 'owner', is_owner: true }], default_team_id: 'owner' };
const boundSnapshot = { organization: { organization_id: 'org', display_name: 'Bound organization' }, tasks: [] };

test('organization tree attaches out-of-order grandchildren and counts each task once', () => {
  const tree = buildOrganizationTaskTree([
    { task_id: 'grandchild', parent_task_id: 'child', status: 'COMPLETED' },
    { task_id: 'root', status: 'IN_PROGRESS' },
    { task_id: 'child', parent_task_id: 'root', status: 'COMPLETED' },
    { task_id: 'orphan', parent_task_id: 'missing' },
  ]);
  assert.deepEqual(tree.map((node) => node.key), ['root', 'orphan']);
  assert.equal(tree[0].children[0].children[0].key, 'grandchild');
  assert.equal(tree[0].completed, 2);
  assert.equal(tree[0].total, 3);
});

test('organization tree preserves cyclic and self-parented tasks without recursive loops', () => {
  const tree = buildOrganizationTaskTree([
    { task_id: 'a', parent_task_id: 'b' }, { task_id: 'b', parent_task_id: 'a' },
    { task_id: 'self', parent_task_id: 'self' }, { task_id: 'blank', parent_task_id: ' ' },
  ]);
  assert.deepEqual(tree.map((node) => node.key), ['a', 'b', 'self', 'blank']);
  assert.ok(tree.every((node) => node.total === 1));
});

test('organization grouping preserves descendants of tasks folded into a different branch', () => {
  const task = (task_id, team_id, parent_task_id) => ({ task_id, parent_task_id, assignment: { team_id } });
  const [root] = buildOrganizationTaskTree([
    task('root', 'owner'), task('A', 'X', 'root'), task('B', 'Y', 'root'),
    task('D', 'X', 'B'), task('E', 'Z', 'D'),
  ], new Map());
  const [a, b] = root.children;
  const [d] = a.inlineTasks;
  assert.equal(d.task.parent_task_id, 'B');
  assert.equal(d.children[0].task.parent_task_id, 'D');
  assert.equal(d.children[0].key, 'E');
  assert.deepEqual(b.children, []);
  assert.equal(root.total, 5);
});

test('organization details show nested tasks, resolved ownership and actionable failure information', async () => {
  const team = { team_id: 'owner', is_owner: true, display_name: 'Analysis Team', execution_model_name: 'test-model' };
  await withOrganizationPanel(
    (method) => method === 'team.list' ? { teams: [team], default_team_id: 'owner' }
      : method === 'agent_groups.list' ? { agentGroups: [] } : {
        organization: { ...boundSnapshot.organization, owner_team_id: 'owner', leaders: [
          { team_id: 'owner', leader_member_name: 'Research Lead', capabilities: ['analysis'] },
        ] },
        tasks: [
          { task_id: 'root', title: 'Feasibility report', status: 'IN_PROGRESS', aggregation_mode: 'SUMMARY_TEAM',
            assignment: { team_id: 'owner' } },
          { task_id: 'child', parent_task_id: 'root', title: 'Review architecture', status: 'FAILED',
            description: 'Check component boundaries', assignment: { team_id: 'owner', assigned_by_team_id: 'owner' },
            failure_code: 'SOURCE_FAILED', required_capabilities: ['analysis'], updated_at: 1793430000 },
          { task_id: 'grandchild', parent_task_id: 'child', title: 'Inspect modules', status: 'COMPLETED' },
        ],
      },
    async () => {
      const root = document.querySelector('[data-task-id="root"]');
      assert.equal(root.querySelector('[data-task-id="child"]'), null);
      assert.equal(root.querySelector('[data-testid="team-area-org-task-children"][data-variant="root"]'), null);
      assert.equal(document.querySelector('[data-testid="team-area-org-task-progress"][data-variant="root"]').textContent.trim(), '1/3');
      const detail = root.querySelector('[data-testid="team-area-org-info-task-details"][data-variant="root"]');
      const child = detail.querySelector('[data-testid="team-area-org-info-inline-task"][data-variant="child"]');
      assert.ok(child.querySelector('[data-task-id="grandchild"]'));
      assert.equal(detail.open, false);
      await act(async () => { detail.querySelector('summary').click(); });
      assert.equal(detail.open, true);
      assert.match(detail.textContent, /Analysis Team/);
      assert.match(child.textContent, /Review architecture/);
      assert.match(child.textContent, /Check component boundaries/);
      assert.doesNotMatch(detail.textContent, /所需能力/);
      assert.doesNotMatch(detail.textContent, /analysis/);
      assert.match(child.textContent, /依赖任务失败/);
      assert.match(document.querySelector('[data-testid="team-area-org-info-teams"]').textContent, /Research Lead/);
      assert.match(document.querySelector('[data-testid="team-area-org-info-teams"]').textContent, /test-model/);
      assert.equal(document.querySelector('[data-testid="team-area-organization-teams"]'), null);
      assert.equal(document.querySelector('[data-testid="team-area-org-info-title"]'), null);
      const toggle = document.querySelector('[data-testid="team-area-org-task-toggle"][data-variant="root"]');
      assert.match(toggle.textContent, /Analysis Team/);
      assert.doesNotMatch(toggle.textContent, /主团/);
      try {
        await act(async () => setOrganizationOwnerStopped('session', true));
        assert.equal(root.dataset.taskStatus, 'OWNER_STOPPED');
        assert.match(toggle.textContent, /已停止/);
        assert.match(child.textContent, /失败/);
        assert.ok(document.querySelector('[data-testid="team-area-org-info-team-state"][data-variant="stopped"]'));
      } finally {
        await act(async () => clearOrganizationRequests('session'));
      }
      assert.equal(root.dataset.taskStatus, 'IN_PROGRESS');
      await act(async () => toggle.click());
      assert.equal(root.open, false);
    },
  );
});

test('Summary Team and its task appear below the Owner and root task in organization panels', async () => {
  // Same relationships as web_1a1a58aaf21_cbda90ef0f13: the Summary Task has no parent.
  const teams = [
    { team_id: 'org-summary-org', display_name: 'Organization Summary Team' },
    { team_id: 'expert', display_name: 'Technical Team' },
    { team_id: 'owner', is_owner: true, display_name: 'Business Team', agent_group_name: 'business' },
  ];
  const duplicate = { team_id: 'duplicate-business', display_name: 'Legacy Business Team', agent_group_name: 'business' };
  const tasks = [
    { task_id: 'summary-task', title: 'Official summary', task_type: 'organization.summary', parent_task_id: null, root_task_id: 'root',
      status: 'COMPLETED', assignment: { team_id: 'org-summary-org' } },
    { task_id: 'root', root_task_id: 'root', status: 'COMPLETED', assignment: { team_id: 'owner' } },
    { task_id: 'technical-task', title: 'Assess technical risk', parent_task_id: 'root',
      status: 'COMPLETED', assignment: { team_id: 'expert' } },
    { task_id: 'business-task', parent_task_id: 'root', status: 'COMPLETED', assignment: { team_id: 'owner' } },
    { task_id: 'abandoned-summary', title: 'Abandoned summary attempt', parent_task_id: 'root',
      status: 'FAILED', required_capabilities: ['summary'], assignment: { team_id: 'owner' } },
    { task_id: 'misrouted-summary', title: 'Summary routed to technical team', parent_task_id: 'root',
      status: 'COMPLETED', required_capabilities: ['summary'], assignment: { team_id: 'expert' } },
  ];
  await withOrganizationPanel(
    (method) => method === 'team.list' ? { teams: [...teams, duplicate], default_team_id: 'owner' }
      : method === 'org.snapshot' ? { organization: { organization_id: 'org', owner_team_id: 'owner', leaders: [...teams, duplicate, {}] }, tasks }
        : method === 'agent_groups.list' ? { agentGroups: [] } : { members: [], tasks: [] },
    async ({ root }) => {
      const rootTask = document.querySelector('[data-task-id="root"]');
      const summaryTask = document.querySelector('[data-task-id="summary-task"]');
      assert.equal(rootTask.dataset.variant, 'root');
      assert.equal(summaryTask.dataset.variant, 'sub');
      const taskBranches = rootTask.querySelector('[data-testid="team-area-org-task-children"][data-variant="root"]');
      assert.ok(taskBranches.contains(summaryTask));
      assert.equal(taskBranches.children.length, 2);
      const technical = taskBranches.querySelector('[data-task-id="technical-task"]');
      assert.equal(technical.querySelector('[data-testid="team-area-org-task-title"]').textContent, 'Technical Team');
      assert.match(technical.querySelector('[data-testid="team-area-org-info-task-details"]').textContent, /Assess technical risk/);
      assert.match(technical.querySelector('[data-testid="team-area-org-info-inline-task"][data-variant="misrouted-summary"]').textContent,
        /Summary routed to technical team/);
      assert.match(summaryTask.querySelector('[data-testid="team-area-org-task-toggle"]').textContent, /汇总团队/);
      assert.ok(rootTask.querySelector('[data-testid="team-area-org-info-inline-task"][data-variant="business-task"]'));
      assert.equal(document.querySelectorAll('[data-testid="team-area-org-info-task-row"][data-variant="root"]').length, 1);
      assert.equal(document.querySelector('[data-testid="team-area-org-task-progress"][data-variant="root"]').textContent.trim(), '5/6');
      const subteams = document.querySelector('[data-testid="team-area-org-info-subteams"][data-variant="owner"]');
      assert.equal(subteams.parentElement.firstElementChild.dataset.variant, 'owner');
      const summaryRow = subteams.querySelector('[data-testid="team-area-org-team-toggle"][data-variant="org-summary-org"]');
      assert.match(summaryRow.textContent, /汇总团队/);
      assert.ok(subteams.querySelector('[data-testid="team-area-org-team-toggle"][data-variant="expert"]'));
      assert.equal(subteams.querySelectorAll('[data-testid="team-area-org-team-toggle"]').length, 2);
      assert.equal(subteams.querySelector('[data-testid="team-area-org-team-toggle"][data-variant="owner"]'), null);
      assert.equal(subteams.querySelector('[data-testid="team-area-org-team-toggle"][data-variant="duplicate-business"]'), null);
      for (const variant of ['compact', 'cards']) {
        await act(async () => root.render(React.createElement(OrganizationTeamsList, { groups: [], variant })));
        const branch = document.querySelector('[data-testid="team-area-organization-team-branch"][data-variant="owner"]');
        assert.equal(branch.firstElementChild.dataset.variant, 'owner');
        const children = branch.querySelector('[data-testid="team-area-organization-subteams"]');
        assert.equal(children.querySelectorAll('[data-testid="team-area-organization-team"]').length, 2);
        await act(async () => useTeamSelectorStore.getState().selectTeam('session', 'duplicate-business'));
        assert.equal(useTeamSelectorStore.getState().runtimes.session.selectedTeamId, 'duplicate-business');
        assert.equal(branch.querySelector('[data-testid="team-area-organization-team"][data-variant="owner"]').getAttribute('aria-pressed'), 'true');
        const summary = children.querySelector('[data-testid="team-area-organization-team"][data-variant="org-summary-org"]');
        await act(async () => summary.click());
        assert.equal(useTeamSelectorStore.getState().runtimes.session.selectedTeamId, 'org-summary-org');
      }
      assert.equal(tasks[0].parent_task_id, null);
    },
  );
});

test('summary display nesting preserves missing roots, explicit parents and cycle safety', () => {
  const tree = buildOrganizationTaskTree([
    { task_id: 'root' },
    { task_id: 'other' },
    { task_id: 'summary', task_type: 'organization.summary', root_task_id: 'root', parent_task_id: 'other' },
    { task_id: 'missing', task_type: 'organization.summary', root_task_id: 'absent' },
    { task_id: 'ordinary', root_task_id: 'root' },
    { task_id: 'self', task_type: 'organization.summary', root_task_id: 'self' },
    { task_id: 'cycle-a', task_type: 'organization.summary', root_task_id: 'cycle-b' },
    { task_id: 'cycle-b', parent_task_id: 'cycle-a' },
  ]);
  assert.deepEqual(tree.map((node) => node.key), ['root', 'other', 'missing', 'ordinary', 'self', 'cycle-a', 'cycle-b']);
  assert.deepEqual(tree[1].children.map((node) => node.key), ['summary']);
});

test('organization roster shows every expert and summary Team and navigates isolated conversations', async () => {
  const teams = [
    { team_id: 'owner', is_owner: true, display_name: 'Owner' },
    ...['expert-a', 'expert-b', 'expert-c', 'expert-d', 'summary'].map((team_id) => ({
      team_id, is_owner: false, display_name: team_id,
    })),
  ];
  function Conversation() {
    const key = useOrganizationConversationKey(useChatStore((state) => state.activeSessionId));
    return React.createElement('output', { id: 'conversation-key' }, key);
  }
  await withOrganizationPanel(
    (method) => method === 'team.list' ? { teams, default_team_id: 'owner' }
      : method === 'org.snapshot' ? boundSnapshot : { members: [], tasks: [] },
    async ({ root, calls }) => {
      await act(async () => root.render(React.createElement(React.Fragment, null,
        React.createElement(OrganizationTeamsList, { groups: [] }), React.createElement(Conversation))));
      assert.equal(document.querySelectorAll('[data-testid="team-area-organization-team"]').length, 6);
      for (const teamId of ['expert-a', 'summary', 'owner']) {
        await act(async () => document.querySelector(`[data-testid="team-area-organization-team"][data-variant="${teamId}"]`).click());
        assert.equal(useTeamSelectorStore.getState().runtimes.session.selectedTeamId, teamId);
        assert.equal(document.getElementById('conversation-key').textContent,
          teamId === 'owner' ? 'session' : `session::${teamId}`);
        assert.equal(document.querySelector(`[data-testid="team-area-organization-team"][data-variant="${teamId}"]`).getAttribute('aria-pressed'), 'true');
        assert.ok(calls.some((call) => call.method === 'team.snapshot' && call.params.team_name === teamId));
      }
      await act(async () => useTeamSelectorStore.setState((state) => ({ runtimes: {
        ...state.runtimes, other: { teams: [{ team_id: 'other-owner', is_owner: true }], loaded: true },
      } })));
      await act(async () => useChatStore.getState().setActiveSessionId('other'));
      assert.equal(document.querySelectorAll('[data-testid="team-area-organization-team"]').length, 1);
      assert.equal(document.querySelector('[data-testid="team-area-organization-team"]').dataset.variant, 'other-owner');
      await act(async () => setTeamOrganizationUiEnabled(false));
      assert.equal(document.querySelector('[data-testid="team-area-organization-teams"]'), null);
    },
  );
});

test('uninstalled organization experts remain visible and selectable for history with unavailable status', async () => {
  const teams = [
    { team_id: 'owner', is_owner: true, organization_id: 'org', state: 'paused' },
    { team_id: 'expert', is_owner: false, organization_id: 'org', state: 'configured', available: false,
      unavailable_reason: 'AGENT_GROUP_NOT_INSTALLED', display_name: 'Removed Expert' },
  ];
  await withOrganizationPanel(
    (method) => method === 'team.list' ? { teams, default_team_id: 'owner' }
      : method === 'org.snapshot' ? { organization: { ...boundSnapshot.organization, leaders: [{ team_id: 'expert', available: false }] }, tasks: [] }
      : method === 'agent_groups.list' ? { agentGroups: [] } : { members: [], tasks: [] },
    async ({ root }) => {
      assert.ok(document.querySelector('[data-testid="team-area-org-info-team-unavailable"]'));
      await act(async () => root.render(React.createElement(TeamSelector, { sessionId: 'session' })));
      await act(async () => document.querySelector('[data-testid="chat-panel-team-select-trigger"]').click());
      const option = document.querySelector('[data-testid="chat-panel-team-select-option"][data-team-id="expert"]');
      assert.ok(option.querySelector('[data-testid="chat-panel-team-select-option-unavailable"]'));
      assert.equal(option.disabled, false);
      await act(async () => option.click());
      assert.equal(useTeamSelectorStore.getState().runtimes.session.selectedTeamId, 'expert');
      assert.ok(document.querySelector('[data-testid="chat-panel-team-select-unavailable"]'));
    },
  );
});

test('organization details omit banner and Team navigation; compact roster retains animated navigation', async () => {
  await withOrganizationPanel(
    (method) => method === 'team.list' ? {
      teams: [
        { team_id: 'owner', is_owner: true, state: 'paused' },
        { team_id: 'expert', state: 'running' },
        { team_id: 'summary', state: 'configured' },
      ], default_team_id: 'owner',
    } : method === 'org.snapshot' ? {
      organization: { ...boundSnapshot.organization, owner_team_id: 'owner' },
      tasks: [{ task_id: 'root', title: 'Report', status: 'IN_PROGRESS' }],
    } : { members: [], tasks: [] },
    async ({ root }) => {
      assert.equal(document.querySelector('[data-testid="team-area-org-info-title"]'), null);
      assert.equal(document.querySelector('[data-testid="team-area-organization-teams"]'), null);
      assert.equal(document.querySelector('[data-testid="team-area-org-info-details"]').open, false);
      assert.equal(document.querySelector('[data-testid="team-area-org-info-task-details"]').open, false);
      await act(async () => {
        useChatStore.getState().ensureTeamRuntime('session', 'expert');
        useChatStore.getState().setProcessing('session::expert', true);
      });
      await act(async () => root.render(React.createElement(OrganizationTeamsList, { groups: [] })));
      assert.ok(document.querySelector('[data-testid="team-area-organization-team"][data-variant="expert"]').classList.contains('organization-team--running'));
      const summary = document.querySelector('[data-testid="team-area-organization-team"][data-variant="summary"]');
      await act(async () => summary.click());
      assert.equal(useTeamSelectorStore.getState().runtimes.session.selectedTeamId, 'summary');
      assert.equal(summary.getAttribute('aria-pressed'), 'true');
      await act(async () => useChatStore.getState().setProcessing('session::expert', false));
    },
  );
});

test('composer rejects new input for an unavailable selected team without affecting Owner or disabled organization UI', () => {
  const source = ts.createSourceFile('InputArea.tsx', readFileSync(
    new URL('../src/components/ChatPanel/InputArea.tsx', import.meta.url), 'utf8',
  ), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  let selector;
  let disabled;
  function visit(node) {
    if (ts.isVariableDeclaration(node)) {
      if (node.name.getText(source) === 'organizationTeamUnavailable') selector = node.initializer.arguments[0].getText(source);
      if (node.name.getText(source) === 'composerDisabled') disabled = node.initializer.getText(source);
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.ok(selector && disabled);
  const evaluate = (enabled, teamId) => {
    const fn = new Function('organizationEnabled', 'activeSessionId', `return (${selector});`)(enabled, 'session');
    return fn({ runtimes: { session: { selectedTeamId: teamId, teams: [
      { team_id: 'owner', available: true }, { team_id: 'expert', available: false },
    ] } } });
  };
  assert.equal(evaluate(true, 'expert'), true);
  assert.equal(evaluate(true, 'owner'), false);
  assert.equal(evaluate(false, 'expert'), false);
  const bindings = { agentGroupUnavailable: false, organizationTeamUnavailable: true, isCompactRunning: false,
    hasPendingQuestion: false, hasRunningAgent: false, landingSubmitting: false };
  Object.assign(bindings, { submittingSessions: new Set(), activeSessionId: 'session', NEW_CONVERSATION_ID: 'new' });
  const isDisabled = () => new Function(...Object.keys(bindings), `return ${disabled};`)(...Object.values(bindings));
  assert.equal(isDisabled(), true);
  bindings.organizationTeamUnavailable = false;
  assert.equal(isDisabled(), false);
  bindings.submittingSessions.add('another-session');
  assert.equal(isDisabled(), false, 'another conversation handoff does not lock this composer');
  bindings.submittingSessions.add('session');
  assert.equal(isDisabled(), true, 'this conversation keeps its payload locked during handoff');
});

test('settings load and save immediately gate the Team selector; failed saves preserve the flag', async () => {
  let settings;
  let failSave = false;
  let config = {};
  function Probe() {
    settings = useSettingsConfig();
    const enabled = useTeamOrganizationUiEnabled();
    return enabled ? React.createElement(TeamSelector, { sessionId: 'session' }) : null;
  }
  await withOrganizationPanel(
    (method, params) => {
      if (method === 'config.get') return { ...config };
      if (method === 'config.save_all') {
        if (failSave) throw new Error('save failed');
        config = { ...config, ...params.config };
        return { success: true };
      }
      return method === 'team.list' ? ownerList : boundSnapshot;
    },
    async ({ root }) => {
      await act(async () =>
        root.render(
          React.createElement(
            SettingsServicesProvider,
            {
              isConnected: true,
              connectionState: 'connected',
              request: webClient.request,
            },
            React.createElement(Probe),
          ),
        ),
      );
      assert.equal(isTeamOrganizationUiEnabled(), false);
      assert.equal(document.querySelector('[data-testid="chat-panel-team-select-trigger"]'), null);
      await act(async () => settings.save({ team_organization_ui_enabled: 'true' }, 'enable'));
      assert.ok(document.querySelector('[data-testid="chat-panel-team-select-trigger"]'));
      failSave = true;
      await act(async () =>
        assert.rejects(settings.save({ team_organization_ui_enabled: 'false' }, 'disable'), /save failed/),
      );
      assert.equal(isTeamOrganizationUiEnabled(), true);
      failSave = false;
      await act(async () => settings.save({ team_organization_ui_enabled: 'false' }, 'disable'));
      assert.equal(document.querySelector('[data-testid="chat-panel-team-select-trigger"]'), null);
    },
  );
});

test('TeamSelector belongs to the persistent toolbar, not an attachment portal', () => {
  const source = ts.createSourceFile(
    'InputArea.tsx',
    readFileSync(new URL('../src/components/ChatPanel/InputArea.tsx', import.meta.url), 'utf8'),
    ts.ScriptTarget.Latest,
    true,
    ts.ScriptKind.TSX,
  );
  let found = 0;
  function visit(node) {
    if (ts.isJsxSelfClosingElement(node) && node.tagName.getText(source) === 'TeamSelector') {
      found += 1;
      for (let ancestor = node.parent; ancestor; ancestor = ancestor.parent) {
        assert.equal(ts.isCallExpression(ancestor) && ancestor.expression.getText(source) === 'createPortal', false);
      }
      assert.match(node.parent.parent.getText(source), /isTeamMode && organizationUiEnabled/);
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.equal(found, 1);
});

test('switching to the owner from the organization card replaces its roster and reopening refreshes it', async () => {
  const teams = [
    { team_id: 'owner', is_owner: true, state: 'paused' },
    { team_id: 'expert', is_owner: false, state: 'running' },
  ];
  const replies = [];
  const previous = useSessionStore.getState().runtimes;
  const renderTeams = () => React.createElement(React.Fragment, null,
    React.createElement(OrganizationTeamsList, { groups: [] }),
    React.createElement(TeamSelector, { sessionId: 'session', groups: [] }),
  );
  try {
    await withOrganizationPanel((method, params) => {
      if (method === 'team.list') return { teams, default_team_id: 'expert' };
      if (method === 'team.snapshot' && params.team_name === 'owner') {
        return new Promise(resolve => replies.push(resolve));
      }
      return { members: [], tasks: [] };
    }, async ({ root }) => {
      const store = useSessionStore.getState();
      store.ensureRuntime('session');
      store.setTeamMembers('session', [{ id: 'old', member_id: 'stale', status: 'ready', timestamp: 1 }]);
      await act(async () => root.render(renderTeams()));
      assert.equal(useTeamSelectorStore.getState().runtimes.session.selectedTeamId, 'expert');
      await act(async () => document.querySelector('[data-testid="team-area-organization-team"][data-variant="owner"]').click());
      const switching = replies.splice(0);
      await act(async () => switching.forEach(reply => reply({
        members_source: 'db', members: [{ member_id: 'current', status: 'ready' }],
      })));
      assert.deepEqual(store.getRuntime('session').teamMembers.map(member => member.member_id), ['current']);
      assert.equal(switching.length, 1);

      await act(async () => root.render(null));
      await act(async () => root.render(renderTeams()));
      assert.equal(replies.length, 1);
      await act(async () => replies.shift()({
        members_source: 'db', members: [{ member_id: 'added', status: 'ready' }],
      }));
      assert.deepEqual(store.getRuntime('session').teamMembers.map(member => member.member_id).sort(), ['added', 'current']);
    });
  } finally {
    useSessionStore.setState({ runtimes: previous });
  }
});

test('a mounted selector reloads the same owner when it reappears after an empty team list', async () => {
  let teams = ownerList.teams;
  let memberId = 'before-stop';
  const snapshots = [];
  const previous = useSessionStore.getState().runtimes;
  try {
    await withOrganizationPanel((method, params) => {
      if (method === 'team.list') return { teams, default_team_id: teams[0]?.team_id };
      if (method === 'team.snapshot') {
        snapshots.push(params.team_name);
        return { members_source: 'live', members: [{ member_id: memberId, status: 'ready' }] };
      }
      return { tasks: [] };
    }, async ({ root, dom }) => {
      await act(async () => root.render(React.createElement(TeamSelector, { sessionId: 'session', groups: [] })));
      const memberIds = () => useSessionStore.getState().getRuntime('session').teamMembers.map(member => member.member_id);
      const refresh = () => act(async () => document.dispatchEvent(new dom.window.Event('visibilitychange')));
      assert.deepEqual(memberIds(), ['before-stop']);
      teams = [];
      await refresh();
      assert.equal(useTeamSelectorStore.getState().runtimes.session.selectedTeamId, null);
      assert.deepEqual(snapshots, ['owner']);

      teams = ownerList.teams;
      memberId = 'after-restart';
      await refresh();
      assert.deepEqual(memberIds(), ['after-restart']);
      assert.deepEqual(snapshots, ['owner', 'owner']);
    });
  } finally {
    useSessionStore.setState({ runtimes: previous });
  }
});

test('TeamSelector remains available when Owner is idle and unmount preserves selection', async () => {
  let teams = ownerList;
  await withOrganizationPanel(
    (method) =>
      method === 'team.list'
        ? teams
        : method === 'org.snapshot'
          ? boundSnapshot
          : { team_id: 'owner', members: [], tasks: [] },
    async ({ root, dom }) => {
      let refresh;
      const interval = dom.window.setInterval;
      dom.window.setInterval = (callback) => {
        refresh = callback;
        return 1;
      };
      try {
        await act(async () =>
          root.render(React.createElement(TeamSelector, { sessionId: 'session', isProcessing: false })),
        );
        assert.ok(document.querySelector('[data-testid="chat-panel-team-select-trigger"]'));
        assert.equal(typeof refresh, 'function');
        teams = { ...ownerList, teams: [...ownerList.teams, { team_id: 'summary', is_owner: false }] };
        await act(async () => refresh());
        await act(async () => document.querySelector('[data-testid="chat-panel-team-select-trigger"]').click());
        assert.ok(document.querySelector('[data-team-id="summary"]'));
        await act(async () => document.querySelector('[data-team-id="summary"]').click());
        await act(async () => root.render(null));
        assert.equal(useTeamSelectorStore.getState().runtimes.session.selectedTeamId, 'summary');
      } finally {
        dom.window.setInterval = interval;
      }
    },
  );
});

test('organization panel loads its own Team list and never queries without a Team ID', async () => {
  await withOrganizationPanel(
    (method) => (method === 'team.list' ? ownerList : boundSnapshot),
    async ({ calls }) => {
      assert.deepEqual(
        calls.map((call) => call.method),
        ['team.list', 'org.snapshot', 'agent_groups.list'],
      );
      assert.deepEqual(calls[1].params, { session_id: 'session', team_id: 'owner' });
      assert.equal(
        document.querySelector('[data-testid="team-area-org-info-org-name"] span:last-child').textContent,
        'Bound organization',
      );
      assert.equal(document.querySelector('[data-testid="team-area-org-info-empty"]'), null);
    },
  );
});

test('disabled organization panel issues no requests or subscriptions', async () => {
  await withOrganizationPanel(
    () => {
      throw new Error('unexpected request');
    },
    async ({ calls, listeners }) => {
      assert.equal(calls.length, 0);
      assert.equal(listeners.size, 0);
    },
    { enabled: false },
  );
});

const groupIdentities = [
  { id: 'business-planning', name: 'business-planning', displayName: '商业策划专家团', avatarUrl: 'http://localhost/business.png' },
  { id: 'technology-insight', name: 'technology-insight', displayName: '技术洞察专家团', avatarUrl: 'http://localhost/technology.png' },
  { id: 'software-architecture-design', name: 'software-architecture-design', displayName: '代码架构设计专家团', avatarUrl: 'http://localhost/architecture.png' },
];
const organizationTeams = {
  teams: groupIdentities.map((group, index) => ({
    team_id: index === 0 ? 'owner' : `expert-${index}`,
    team_name: index === 0 ? 'owner' : `expert-${index}`,
    organization_id: 'org',
    agent_group_name: group.name,
    is_owner: index === 0,
    state: 'paused',
  })),
  default_team_id: 'owner',
};

test('restarted Teams display saved names instead of generated IDs, including legacy records', () => {
  const modern = { team_id: 'org-expert-971a1cd81c04', agent_group_name: 'technology-insight', display_name: 'tech' };
  const legacy = { team_id: 'org-expert-f03138fc21f4', display_name: '代码架构设计专家团' };
  assert.equal(resolveOrganizationTeamLabel(modern, groupIdentities, '-'), '技术洞察专家团');
  assert.equal(resolveOrganizationTeamLabel(legacy, groupIdentities, '-'), '代码架构设计专家团');
  assert.equal(resolveOrganizationTeamIdentity(legacy, groupIdentities).id, 'software-architecture-design');
  assert.equal(resolveOrganizationTeamLabel(legacy, [], '-'), '代码架构设计专家团');
  assert.equal(resolveOrganizationTeamLabel({ team_id: 'summary', display_name: 'Organization Summary Team' }, [], '-'), 'Organization Summary Team');
  assert.equal(resolveOrganizationTeamLabel({ team_id: 'unknown' }, [], '-'), 'unknown');
  assert.equal(resolveOrganizationTeamLabel(null, [], '-'), '-');
});

test('legacy names with ambiguous catalog matches do not invent a package identity', () => {
  const team = { team_id: 'org-expert-old', display_name: '重复名称' };
  const groups = groupIdentities.map((group) => ({ ...group, displayName: '重复名称' }));
  assert.equal(resolveOrganizationTeamIdentity(team, groups), null);
  assert.equal(resolveOrganizationTeamLabel(team, groups, '-'), '重复名称');
});

test('persisted expert identity and legacy name fallback coexist after restart', () => {
  const saved = {
    id: 'saved-tech', name: 'technology-insight', display_name: 'Saved technology team', avatar: null,
  };
  const team = { agent_group_name: saved.name, team_group_identity: saved };
  const identity = resolveOrganizationTeamIdentity(team, []);
  assert.equal(identity.name, saved.name);
  assert.equal(identity.displayName, saved.display_name);
  assert.equal(resolveOrganizationTeamLabel(team, [], '-'), saved.display_name);
  assert.equal(resolveOrganizationTeamIdentity(team, groupIdentities).id, groupIdentities[1].id);
  assert.equal(
    resolveOrganizationTeamIdentity({ ...team, agent_group_name: 'different-package' }, []),
    null,
  );
  const legacy = { display_name: groupIdentities[2].displayName };
  assert.equal(resolveOrganizationTeamIdentity(legacy, groupIdentities).id, groupIdentities[2].id);
});

test('historical database names render in both the organization panel and selector without a catalog', async () => {
  const teams = organizationTeams.teams.map((team, index) => ({
    ...team, agent_group_name: null, display_name: groupIdentities[index].displayName, state: 'configured',
  }));
  await withOrganizationPanel(
    (method, params) => method === 'team.list' ? { teams, default_team_id: 'owner' }
      : method === 'agent_groups.list' ? { agentGroups: [] }
      : method === 'org.snapshot' ? { organization: { ...boundSnapshot.organization, owner_team_id: 'owner', leaders: teams }, tasks: [] }
      : { team_id: params.team_id, members: [], tasks: [] },
    async ({ root }) => {
      for (const [index, team] of teams.entries()) {
        assert.equal(
          document.querySelector(`[data-testid="team-area-org-info-team-name"][data-variant="${team.team_id}"]`).textContent,
          groupIdentities[index].displayName,
        );
      }
      await act(async () => root.render(React.createElement(TeamSelector, { sessionId: 'session', groups: [] })));
      await act(async () => document.querySelector('[data-testid="chat-panel-team-select-trigger"]').click());
      for (const [index, team] of teams.entries()) {
        assert.match(document.querySelector(`[data-team-id="${team.team_id}"]`).textContent, new RegExp(groupIdentities[index].displayName));
      }
    },
  );
});

for (const { ownerIdentity, catalogAvailable } of [
  ...groupIdentities,
  { id: 'custom-asset', name: 'custom-package', displayName: 'Custom research team', avatarUrl: 'http://localhost/custom.png' },
].flatMap((ownerIdentity) => [true, false].map((catalogAvailable) => ({ ownerIdentity, catalogAvailable })))) {
  test(`owner identity renders independently of the group catalog, package=${ownerIdentity.name}, available=${catalogAvailable}`, async () => {
    const identities = [ownerIdentity, ...groupIdentities.filter((group) => group.name !== ownerIdentity.name)];
    const teams = organizationTeams.teams.map((team, index) => ({
      ...team,
      agent_group_name: identities[index].name,
      display_name: '团队领导',
      team_group_identity: {
        id: identities[index].id,
        name: identities[index].name,
        display_name: identities[index].displayName,
        avatar: identities[index].avatarUrl,
      },
    }));
    await withOrganizationPanel(
      (method, params) => {
        if (method === 'team.list') return { teams, default_team_id: 'owner' };
        if (method === 'agent_groups.list') {
          if (!catalogAvailable) {
            throw Object.assign(new Error('AgentServer response exceeds WebSocket send budget'), {
              code: 'response_too_large',
            });
          }
          return { agentGroups: [] };
        }
        if (method === 'org.snapshot') return {
          organization: { ...boundSnapshot.organization, owner_team_id: 'owner', leaders: teams }, tasks: [],
        };
        return { team_id: params.team_id, members: [], tasks: [] };
      },
      async () => {
        assert.equal(document.querySelector('[data-testid="team-area-org-info-owner-team"]'), null);
        for (const [index, team] of teams.entries()) {
          assert.equal(
            document.querySelector(`[data-testid="team-area-org-info-team-name"][data-variant="${team.team_id}"]`).textContent,
            identities[index].displayName,
          );
          assert.equal(
            document.querySelector(`[data-testid="team-area-org-info-team-avatar"][data-variant="${team.team_id}"]`).getAttribute('src'),
            identities[index].avatarUrl,
          );
        }
      },
    );
  });
}

test('organization identity uses the selected Team package, preserving the session binding', () => {
  seed();
  useSessionStore.getState().setAgentGroupBinding('session', 'business-planning');
  for (const [index, team] of organizationTeams.teams.entries()) {
    assert.deepEqual(resolveOrganizationTeamIdentity(team, groupIdentities), {
      id: groupIdentities[index].id,
      name: groupIdentities[index].name,
      displayName: groupIdentities[index].displayName,
      avatarUrl: groupIdentities[index].avatarUrl,
    });
    assert.equal(useSessionStore.getState().runtimes.session.agentGroupBinding, 'business-planning');
  }
  assert.equal(resolveOrganizationTeamIdentity({ team_id: 'summary' }, groupIdentities), null);
});

test('Team selector shows all group logos and names, switches identity, and hides when disabled', async () => {
  await withOrganizationPanel(
    (method, params) => method === 'team.list' ? organizationTeams
      : method === 'org.snapshot' ? boundSnapshot
      : method === 'agent_groups.list' ? { agentGroups: [] }
      : { team_id: params.team_id, members: [], tasks: [] },
    async ({ root, calls }) => {
      await act(async () => root.render(React.createElement(TeamSelector, {
        sessionId: 'session', groups: groupIdentities,
      })));
      assert.match(document.querySelector('[data-testid="chat-panel-team-select-value"]').textContent, /商业策划专家团/);
      assert.equal(document.querySelector('[data-testid="chat-panel-team-select-avatar"]').getAttribute('src'), 'http://localhost/business.png');
      for (const [index, team] of organizationTeams.teams.entries()) {
        await act(async () => document.querySelector('[data-testid="chat-panel-team-select-trigger"]').click());
        const option = document.querySelector(`[data-team-id="${team.team_id}"]`);
        assert.match(option.textContent, new RegExp(groupIdentities[index].displayName));
        assert.equal(option.querySelector('img').getAttribute('src'), groupIdentities[index].avatarUrl);
        await act(async () => option.click());
        assert.match(document.querySelector('[data-testid="chat-panel-team-select-value"]').textContent, new RegExp(groupIdentities[index].displayName));
        assert.equal(document.querySelector('[data-testid="chat-panel-team-select-avatar"]').getAttribute('src'), groupIdentities[index].avatarUrl);
      }
      await act(async () => setTeamOrganizationUiEnabled(false));
      assert.equal(document.querySelector('[data-testid="chat-panel-team-select"]'), null);
      const count = calls.length;
      await act(async () => root.render(React.createElement(TeamSelector, { sessionId: 'another', groups: groupIdentities })));
      assert.equal(calls.length, count);
    },
  );
});

test('uninstalled Team labels recover from server facts with empty conversation caches', async () => {
  const restoredTeams = {
    ...organizationTeams,
    teams: organizationTeams.teams.map((team, index) => ({
      ...team,
      team_group_identity: {
        id: groupIdentities[index].id,
        name: groupIdentities[index].name,
        display_name: groupIdentities[index].displayName,
        avatar: groupIdentities[index].avatarUrl,
      },
    })),
  };
  await withOrganizationPanel(
    (method, params) => method === 'team.list' ? restoredTeams
      : method === 'org.snapshot' ? boundSnapshot
      : { team_id: params.team_id, members: [], tasks: [] },
    async ({ root }) => {
      for (const team of organizationTeams.teams) {
        useSessionStore.getState().removeRuntime(team.is_owner ? 'session' : `session::${team.team_id}`);
      }
      useSessionStore.getState().ensureRuntime('session');
      const ownerRuntime = useSessionStore.getState().runtimes.session;
      await act(async () => root.render(React.createElement(TeamSelector, { sessionId: 'session', groups: [] })));
      for (const [index, team] of organizationTeams.teams.entries()) {
        await act(async () => document.querySelector('[data-testid="chat-panel-team-select-trigger"]').click());
        const option = document.querySelector(`[data-team-id="${team.team_id}"]`);
        assert.match(option.textContent, new RegExp(groupIdentities[index].displayName));
        await act(async () => option.click());
        assert.match(document.querySelector('[data-testid="chat-panel-team-select-value"]').textContent,
          new RegExp(groupIdentities[index].displayName));
        if (!team.is_owner) {
          const runtime = useSessionStore.getState().runtimes[`session::${team.team_id}`];
          assert.equal(runtime.agentGroupBinding, null);
          assert.equal(runtime.teamGroupIdentity.displayName, groupIdentities[index].displayName);
        }
      }
      assert.equal(useSessionStore.getState().runtimes.session.teamGroupIdentity, ownerRuntime.teamGroupIdentity);
      assert.equal(resolveOrganizationTeamIdentity({
        ...restoredTeams.teams[1], team_group_identity: restoredTeams.teams[0].team_group_identity,
      }, []), null);
      assert.equal(resolveOrganizationTeamIdentity(organizationTeams.teams[1], [], groupIdentities[0]), null);
      assert.equal(resolveOrganizationTeamIdentity({ team_id: 'summary' }, [], groupIdentities[0]), null);
      for (const team of organizationTeams.teams) {
        useSessionStore.getState().setTeamGroupIdentity(team.is_owner ? 'session' : `session::${team.team_id}`, null);
      }
    },
  );
});

test('organization panel requests the session directory for Owner and remote team avatars', async () => {
  await withOrganizationPanel(
    (method) => method === 'team.list' ? organizationTeams : method === 'agent_groups.list'
      ? { agentGroups: groupIdentities.map((group) => ({
          id: group.id, name: group.name, displayName: group.displayName, avatar: group.avatarUrl, installed: true,
        })) }
      : { organization: { ...boundSnapshot.organization, owner_team_id: 'owner', leaders: organizationTeams.teams },
          tasks: organizationTeams.teams.map((team, index) => ({
            task_id: index === 0 ? 'root' : `task-${team.team_id}`,
            parent_task_id: index === 0 ? null : 'root',
            status: 'COMPLETED', assignment: { team_id: team.team_id },
          })), stats: { total: 4, open: 0, unclaimed: 1 } },
    async ({ calls }) => {
      const directory = calls.find(({ method }) => method === 'agent_groups.list');
      assert.equal(directory.params.purpose, 'organization');
      assert.equal(directory.params.session_id, 'session');
      assert.equal(document.querySelector('[data-testid="team-area-org-info-owner-team"]'), null);
      for (const [index, team] of organizationTeams.teams.entries()) {
        assert.equal(document.querySelector(`[data-testid="team-area-org-info-team-name"][data-variant="${team.team_id}"]`).textContent, groupIdentities[index].displayName);
        assert.equal(document.querySelector(`[data-testid="team-area-org-info-team-avatar"][data-variant="${team.team_id}"]`).getAttribute('src'), groupIdentities[index].avatarUrl);
        const taskId = index === 0 ? 'root' : `task-${team.team_id}`;
        assert.equal(document.querySelector(`[data-testid="team-area-org-task-team-avatar"][data-variant="${taskId}"]`).getAttribute('src'), groupIdentities[index].avatarUrl);
      }
      assert.equal(document.querySelector('[data-testid="team-area-org-info-stats"]'), null);
      assert.equal(document.querySelector('[data-testid="team-area-org-info-stat-card"]'), null);
      assert.ok(document.querySelector('[data-testid="team-area-org-info-task-row"]'));
      await act(async () => setTeamOrganizationUiEnabled(false));
      assert.equal(document.querySelector('[data-testid="team-area-org-info-panel"]'), null);
    },
  );
});

test('loading and RPC failure do not display unbound organization or zero statistics', async () => {
  let rejectSnapshot;
  await withOrganizationPanel(
    (method) =>
      method === 'team.list'
        ? ownerList
        : new Promise((_, reject) => {
            rejectSnapshot = reject;
          }),
    async () => {
      assert.ok(document.querySelector('[data-testid="team-area-org-info-status"]'));
      assert.equal(document.querySelector('[data-testid="team-area-org-info-empty"]'), null);
      assert.equal(document.querySelector('[data-testid="team-area-org-info-stats"]'), null);
      await act(async () => rejectSnapshot(new Error('snapshot unavailable')));
      assert.equal(
        document.querySelector('[data-testid="team-area-org-info-error"]').textContent,
        'snapshot unavailable',
      );
      assert.equal(document.querySelector('[data-testid="team-area-org-info-empty"]'), null);
    },
  );
});

test('an empty Team list is not treated as an unbound organization', async () => {
  await withOrganizationPanel(
    () => ({ teams: [], default_team_id: null }),
    async ({ calls }) => {
      assert.ok(calls.every((call) => call.method === 'team.list'));
      assert.equal(document.querySelector('[data-testid="team-area-org-info-status"]').dataset.variant, 'no-team');
      assert.equal(document.querySelector('[data-testid="team-area-org-info-empty"]'), null);
    },
  );
});

test('organization changes on the same Team refresh after related events, ignoring other sessions', async () => {
  let snapshot = { organization: null, tasks: [] };
  await withOrganizationPanel(
    (method) => (method === 'team.list' ? ownerList : snapshot),
    async ({ listeners, calls }) => {
      assert.ok(document.querySelector('[data-testid="team-area-org-info-empty"]'));
      snapshot = boundSnapshot;
      await act(async () => {
        listeners.get('chat.tool_result')({ payload: { session_id: 'other' } });
        await new Promise((resolve) => setTimeout(resolve, 220));
      });
      assert.equal(calls.length, 2);
      await act(async () => {
        listeners.get('chat.tool_result')({ payload: { session_id: 'session' } });
        await new Promise((resolve) => setTimeout(resolve, 220));
      });
      assert.equal(
        document.querySelector('[data-testid="team-area-org-info-org-name"] span:last-child').textContent,
        'Bound organization',
      );
    },
  );
});

test('late snapshots cannot overwrite the newly selected Team', async () => {
  let resolveOwner;
  await withOrganizationPanel(
    (method, params) => {
      if (method === 'team.list') return ownerList;
      if (method === 'agent_groups.list') return { agentGroups: [] };
      if (params.team_id === 'owner')
        return new Promise((resolve) => {
          resolveOwner = resolve;
        });
      return { organization: { organization_id: 'expert-org' } };
    },
    async () => {
      await act(async () =>
        useTeamSelectorStore.setState((state) => ({
          runtimes: { ...state.runtimes, session: { ...state.runtimes.session, selectedTeamId: 'expert' } },
        })),
      );
      await act(async () => resolveOwner(boundSnapshot));
      assert.equal(document.querySelector('[data-testid="team-area-org-info-org-name"] span:last-child').textContent, 'expert-org');
    },
  );
});

test('periodic refresh keeps the empty organization message mounted until an organization is bound', async (t) => {
  const interval = t.mock.method(globalThis, 'setInterval', () => undefined);
  const emptySnapshot = { organization: null, tasks: [] };
  let resolveSnapshot;
  await withOrganizationPanel(
    (method) => {
      if (method === 'team.list') return ownerList;
      if (method === 'agent_groups.list') return { agentGroups: [] };
      return new Promise((resolve) => { resolveSnapshot = resolve; });
    },
    async ({ calls }) => {
      const refresh = interval.mock.calls.findLast(({ arguments: args }) => args[1] === 10_000).arguments[0];
      const emptyMessage = () => document.querySelector('[data-testid="team-area-org-info-empty"]');
      await act(async () => resolveSnapshot(emptySnapshot));
      const initial = emptyMessage();
      assert.ok(initial);
      await act(async () => refresh());
      assert.equal(calls.filter(call => call.method === 'org.snapshot').length, 2);
      assert.ok(emptyMessage() === initial, 'Keep the empty message visible while polling');
      await act(async () => resolveSnapshot(emptySnapshot));
      assert.ok(emptyMessage() === initial, 'An empty response should preserve the same message');
      await act(async () => refresh());
      await act(async () => resolveSnapshot(boundSnapshot));
      assert.ok(!emptyMessage());
      assert.ok(document.querySelector('[data-testid="team-area-org-info-details"]'));
    },
  );
});

test('periodic refresh is deduplicated while pending and timers are removed when disabled', async () => {
  const originalInterval = globalThis.setInterval;
  const originalClearInterval = globalThis.clearInterval;
  const timers = new Map();
  globalThis.setInterval = (callback) => {
    const id = Symbol();
    timers.set(id, callback);
    return id;
  };
  globalThis.clearInterval = (id) => timers.delete(id);
  let resolveSnapshot;
  try {
    await withOrganizationPanel(
      (method) =>
        method === 'team.list'
          ? ownerList
          : method === 'agent_groups.list' ? { agentGroups: [] } : new Promise((resolve) => {
              resolveSnapshot = resolve;
            }),
      async ({ calls, listeners }) => {
        await act(async () => {
          timers.values().next().value();
          timers.values().next().value();
        });
        assert.equal(calls.filter((call) => call.method === 'org.snapshot').length, 1);
        await act(async () => resolveSnapshot(boundSnapshot));
        await act(async () => timers.values().next().value());
        assert.equal(calls.filter((call) => call.method === 'org.snapshot').length, 2);
        await act(async () => setTeamOrganizationUiEnabled(false));
        assert.equal(timers.size, 0);
        assert.equal(listeners.size, 0);
        await act(async () => resolveSnapshot(boundSnapshot));
      },
    );
  } finally {
    globalThis.setInterval = originalInterval;
    globalThis.clearInterval = originalClearInterval;
  }
});

for (const persistent of [false, true]) {
  test(`organization snapshot timeout retries once, persistent=${persistent}`, async () => {
    let attempts = 0;
    await withOrganizationPanel(
      (method) => {
        if (method === 'team.list') return ownerList;
        if (method !== 'org.snapshot') return { agentGroups: [] };
        attempts += 1;
        if (attempts === 1 || persistent) throw Object.assign(new Error('timeout'), { code: 'REQUEST_TIMEOUT' });
        return boundSnapshot;
      },
      async () => {
        assert.equal(attempts, 2);
        const error = document.querySelector('[data-testid="team-area-org-info-error"]');
        if (persistent) {
          assert.equal(error?.textContent, 'timeout');
        } else {
          assert.equal(error, null);
          assert.ok(document.querySelector('[data-testid="team-area-org-info-org-name"]'));
        }
      },
    );
  });
}

test('periodic refresh after an error keeps the error banner visible until retry succeeds', async () => {
  const originalInterval = globalThis.setInterval;
  const originalClearInterval = globalThis.clearInterval;
  const timers = new Map();
  globalThis.setInterval = (callback) => {
    const id = Symbol();
    timers.set(id, callback);
    return id;
  };
  globalThis.clearInterval = (id) => timers.delete(id);
  let snapshotCalls = 0;
  let resolveRetry;
  try {
    await withOrganizationPanel(
      (method) => {
        if (method === 'team.list') return ownerList;
        if (method === 'agent_groups.list') return { agentGroups: [] };
        snapshotCalls += 1;
        if (snapshotCalls === 1) return Promise.reject(new Error('请求超时'));
        return new Promise((resolve) => {
          resolveRetry = resolve;
        });
      },
      async () => {
        assert.equal(
          document.querySelector('[data-testid="team-area-org-info-error"]')?.textContent,
          '请求超时',
        );
        assert.equal(document.querySelector('[data-testid="team-area-org-info-status"]'), null);
        await act(async () => {
          timers.values().next().value();
        });
        assert.equal(snapshotCalls, 2);
        assert.equal(
          document.querySelector('[data-testid="team-area-org-info-error"]')?.textContent,
          '请求超时',
        );
        assert.equal(document.querySelector('[data-testid="team-area-org-info-status"]'), null);
        await act(async () => resolveRetry(boundSnapshot));
        assert.equal(document.querySelector('[data-testid="team-area-org-info-error"]'), null);
        assert.equal(
          document.querySelector('[data-testid="team-area-org-info-org-name"] span:last-child')?.textContent,
          'Bound organization',
        );
      },
    );
  } finally {
    globalThis.setInterval = originalInterval;
    globalThis.clearInterval = originalClearInterval;
  }
});

test('expert snapshot never overwrites owner roster or task board', () => {
  seed();
  applyTeamSnapshotToSession('session', 'expert', {
    members: [{ member_id: 'expert-member', status: 'ready' }],
    tasks: [{ task_id: 'expert-task', status: 'OPEN' }],
  });
  assert.equal(useSessionStore.getState().runtimes.session.teamMembers[0].member_id, 'owner-member');
  assert.equal(useSessionStore.getState().runtimes['session::expert'].teamMembers[0].member_id, 'expert-member');
  assert.equal(useSessionStore.getState().runtimes['session::expert'].teamTasks[0].task_id, 'expert-task');
});

test('a late default-owner snapshot keeps the reopened roster and isolates same-named experts', async (t) => {
  const sid = 'selector-reopen';
  const store = useSessionStore.getState();
  store.ensureRuntime(sid);
  store.setMode(sid, 'team');
  useTeamSelectorStore.setState(state => ({ runtimes: { ...state.runtimes, [sid]: {
    selectedTeamId: 'owner', teams: [{ team_id: 'owner', is_owner: true }, { team_id: 'expert' }],
  } } }));
  let finishOwner;
  let markRequested;
  const requested = new Promise(resolve => { markRequested = resolve; });
  t.mock.method(webClient, 'request', async (method, params) => {
    assert.equal(method, 'team.snapshot');
    if (params.team_name === 'expert') {
      return { members_source: 'live', members: [{ member_id: 'writer', name: 'Expert writer', status: 'ready' }] };
    }
    assert.equal(params.team_name, 'owner');
    markRequested();
    return new Promise(resolve => { finishOwner = resolve; });
  });
  const selector = useTeamSelectorStore.getState();
  try {
    const pending = selector.selectTeam(sid, 'owner');
    await requested;
    store.addTeamMember(sid, { id: 'owner-writer', member_id: 'writer', name: 'Owner writer', status: 'ready', timestamp: 2 });
    finishOwner({ members_source: 'db', members: [], departed_members: [{ member_id: 'former', status: 'shut_down' }] });
    await pending;
    const owner = store.getRuntime(sid);
    assert.deepEqual(owner.teamMembers.map(member => member.name), ['Owner writer']);
    assert.deepEqual(owner.teamDepartedMembers.map(member => member.member_id), ['former']);
    await selector.selectTeam(sid, 'expert');
    assert.deepEqual(store.getRuntime(sid + '::expert').teamMembers.map(member => member.name), ['Expert writer']);
    assert.deepEqual(store.getRuntime(sid).teamMembers.map(member => member.name), ['Owner writer']);
  } finally {
    selector.removeRuntime(sid);
    store.removeRuntime(sid);
    store.removeRuntime(sid + '::expert');
  }
});

test('switching back to the owner replaces its roster and ignores an older owner response', async (t) => {
  const sid = 'selector-switch-back';
  const store = useSessionStore.getState();
  store.ensureRuntime(sid);
  store.setTeamMembers(sid, [{ id: 'old', member_id: 'old', status: 'ready', timestamp: 1 }]);
  useTeamSelectorStore.setState(state => ({ runtimes: { ...state.runtimes, [sid]: {
    selectedTeamId: 'owner', teams: [{ team_id: 'owner', is_owner: true }, { team_id: 'expert' }],
  } } }));
  let finishFirst;
  let markRequested;
  const requested = new Promise(resolve => { markRequested = resolve; });
  t.mock.method(webClient, 'request', async (method, params) => {
    assert.equal(method, 'team.snapshot');
    if (params.team_name === 'owner' && !finishFirst) {
      markRequested();
      return new Promise(resolve => { finishFirst = resolve; });
    }
    return { members_source: 'db', members: [{ member_id: params.team_name, status: 'ready' }] };
  });
  const selector = useTeamSelectorStore.getState();
  try {
    const first = selector.selectTeam(sid, 'owner');
    await requested;
    await selector.selectTeam(sid, 'expert');
    await selector.selectTeam(sid, 'owner');
    finishFirst({ members_source: 'db', members: [{ member_id: 'obsolete', status: 'ready' }] });
    await first;
    assert.deepEqual(store.getRuntime(sid).teamMembers.map(member => member.member_id), ['owner']);
    assert.deepEqual(store.getRuntime(sid + '::expert').teamMembers.map(member => member.member_id), ['expert']);
  } finally {
    selector.removeRuntime(sid);
    store.removeRuntime(sid);
    store.removeRuntime(sid + '::expert');
  }
});

test('composer mentions follow the selected Team and discard old member chips', async () => {
  seed();
  // Exercise the actual composer selectors/effect without mounting unrelated media/settings UI.
  const source = ts.createSourceFile('InputArea.tsx', readFileSync(
    new URL('../src/components/ChatPanel/InputArea.tsx', import.meta.url), 'utf8',
  ), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const names = new Set(['conversationId', 'teamMembers', 'mentionableMembers', 'extractPlainText', 'composerConversationRef']);
  const statements = [];
  function visit(node) {
    if (ts.isVariableStatement(node) && node.declarationList.declarations.some((d) => names.has(d.name.getText(source)))) {
      statements.push(node.getText(source));
    }
    if (ts.isExpressionStatement(node) && ts.isCallExpression(node.expression)
      && node.expression.expression.getText(source) === 'useEffect'
      && node.expression.arguments[1]?.getText(source) === '[conversationId, extractPlainText]') {
      statements.push(node.getText(source));
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.equal(statements.length, 6);
  const body = ts.transpileModule(statements.join('\n'), { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText;
  const fallback = source.statements.find((node) => ts.isVariableStatement(node)
    && node.declarationList.declarations.some((d) => d.name.getText(source) === 'EMPTY_TEAM_MEMBERS'));
  assert.ok(fallback, 'composer fallback must be stable before the component renders');
  const fallbackBody = ts.transpileModule(fallback.getText(source), { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText;
  const probe = new Function('readComposerText', 'useOrganizationConversationKey', 'isReachableTeamMemberStatus', 'useSessionStore', 'useChatStore', 'React', 'editor', 'report', `
    const { useMemo, useRef, useEffect, useCallback } = React;
    ${fallbackBody}
    return function Probe({ activeSessionId }) {
      const inputRef = useRef(editor);
      const setComposerSuggestion = (value) => report.closed.push(value);
      ${body}
      report.members = mentionableMembers;
      return null;
    };
  `);
  const dom = new JSDOM('<div id="root"></div><div id="editor"></div>', { url: 'http://localhost' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.Node = dom.window.Node;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const editor = document.getElementById('editor');
  const report = { closed: [] };
  const Probe = probe(readComposerText, useOrganizationConversationKey, isReachableTeamMemberStatus, useSessionStore, useChatStore, React, editor, report);
  const root = createRoot(document.getElementById('root'));
  const originalRequest = webClient.request;
  webClient.request = async () => { throw new Error('snapshot unavailable'); };
  useChatStore.getState().setActiveSessionId('session');
  const ids = () => report.members.map((member) => member.id);
  try {
    await act(async () => root.render(React.createElement(Probe, { activeSessionId: 'session' })));
    assert.deepEqual(ids(), ['owner-member']); // Organization disabled.
    await act(async () => setTeamOrganizationUiEnabled(true));
    await act(async () => useTeamSelectorStore.getState().selectTeam('session', 'expert'));
    await act(async () => applyTeamSnapshotToSession('session', 'expert', { members: [] }));
    assert.deepEqual(ids(), []); // No fallback to the Owner while absent/failed/empty.
    await act(async () => applyTeamSnapshotToSession('session', 'expert', {
      members: [{ member_id: 'expert-member', name: 'Same name' }, { member_id: 'user' }],
    }));
    assert.deepEqual(ids(), ['expert-member']);
    editor.innerHTML = 'draft <span contenteditable="false" data-composer-token="member" data-value="expert-member">@Same name</span>'
      + '<span contenteditable="false" data-composer-token="role" data-value="reviewer">$reviewer</span>'
      + ' <span contenteditable="false" data-composer-token="member" data-composer-item-kind="asset" data-value="notes.txt">@notes.txt</span>';
    await act(async () => useTeamSelectorStore.getState().selectTeam('session', 'owner'));
    assert.deepEqual(ids(), ['owner-member']);
    assert.equal(editor.querySelector('[data-composer-token="member"]:not([data-composer-item-kind="asset"])'), null);
    assert.ok(editor.querySelector('[data-composer-item-kind="asset"]'));
    assert.ok(editor.querySelector('[data-composer-token="role"]'));
    assert.equal(useChatStore.getState().getRuntime('session').inputValue, 'draft $reviewer @notes.txt');
    assert.equal(report.closed.at(-1), null);
    await act(async () => useTeamSelectorStore.setState((state) => ({ runtimes: {
      ...state.runtimes, session: { ...state.runtimes.session,
        teams: [...state.runtimes.session.teams, { team_id: 'other', is_owner: false }],
      },
    } })));
    await act(async () => useTeamSelectorStore.getState().selectTeam('session', 'other'));
    await act(async () => applyTeamSnapshotToSession('session', 'other', {
      members: [{ member_id: 'other-member', name: 'Same name' }],
    }));
    assert.deepEqual(ids(), ['other-member']);
    await act(async () => useTeamSelectorStore.getState().selectTeam('session', 'expert'));
    assert.deepEqual(ids(), ['expert-member']); // Cached roster stays local to its Team.
    await act(async () => setTeamOrganizationUiEnabled(false));
    assert.deepEqual(ids(), ['owner-member']);
  } finally {
    await act(async () => root.unmount());
    webClient.request = originalRequest;
    setTeamOrganizationUiEnabled(false);
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
    delete globalThis.Node;
  }
});

test('expert member mentions retain their IDs and selected Team in chat.send', async () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  const originalRequest = webClient.request;
  const calls = [];
  webClient.request = async (method, params) => { calls.push({ method, params }); return {}; };
  try {
    await sendExpertMessage('@expert-member explain', 'session');
    assert.equal(calls[0].method, 'chat.send');
    assert.equal(calls[0].params.target_team_id, 'expert');
    assert.equal(calls[0].params.content, '@expert-member explain');
  } finally {
    webClient.request = originalRequest;
    setTeamOrganizationUiEnabled(false);
  }
});

test('snapshot keeps departed members off the roster but in the departed directory', () => {
  for (const snapshot of [
    // 新后端：离队成员单独放在 departed_members
    {
      members: [
        { member_id: 'worker', status: 'ready' },
        { member_id: 'sleeper', status: 'dormant' },
      ],
      departed_members: [{ member_id: 'retired', name: 'Retired', status: 'shut_down' }],
      tasks: [],
    },
    // 旧后端：离队成员混在 members 里
    {
      members: [
        { member_id: 'worker', status: 'ready' },
        { member_id: 'retired', name: 'Retired', status: 'shut_down' },
        { member_id: 'sleeper', status: 'dormant' },
      ],
      tasks: [],
    },
  ]) {
    seed();
    applyTeamSnapshotToSession('session', 'expert', snapshot);
    const runtime = useSessionStore.getState().runtimes['session::expert'];
    assert.deepEqual(runtime.teamMembers.map((m) => m.member_id), ['worker', 'sleeper']);
    assert.deepEqual(runtime.teamDepartedMembers.map((m) => [m.member_id, m.name]), [['retired', 'Retired']]);
  }
});

test('history is routed to independent conversations without polluting owner', () => {
  seed();
  useChatStore.getState().replaceHistoryMessages('session', [
    { id: 'root', role: 'user', content: 'root', timestamp: '2026-10-07' },
    { id: 'expert', role: 'user', content: 'expert', timestamp: '2026-10-07', teamId: 'expert' },
  ]);
  assert.deepEqual(
    useChatStore.getState().runtimes.session.messages.map((m) => m.id),
    ['root'],
  );
  assert.deepEqual(
    useChatStore.getState().runtimes['session::expert'].messages.map((m) => m.id),
    ['expert'],
  );
});

test('refresh restores background expert and member replies into their own conversations', () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  const records = [
    { id: 'owner', role: 'user', content: 'owner task', timestamp: 1792800000 },
    ...['leader', 'teammate'].map((role, index) => ({
      id: `background-${role}`, role, member_name: role === 'leader' ? 'team_leader' : 'analyst',
      content: `${role} reply`, event_type: 'chat.final', source: 'org_expert_background',
      team_id: 'expert', mode: 'team', timestamp: 1792800001 + index,
    })),
    { id: 'summary', role: 'leader', content: 'summary reply', event_type: 'chat.final',
      source: 'org_summary_background', team_id: 'summary', mode: 'team', timestamp: 1792800003 },
    { id: 'owner-member', role: 'teammate', content: 'hidden owner member', event_type: 'chat.final',
      source: 'org_root_background', team_id: 'owner', mode: 'team', timestamp: 1792800004 },
    { id: 'expert-tool', role: 'leader', event_type: 'chat.tool_call', tool_name: 'read_file',
      source: 'org_expert_background', team_id: 'expert', mode: 'team', timestamp: 1792800005 },
  ];
  // A browser reload has no in-memory expert conversation to fall back to.
  useChatStore.getState().removeRuntime('session::expert');
  useChatStore.getState().removeRuntime('session::summary');
  const messages = parseHistoryJsonFileToPreviewMessages(records, 'session');
  useChatStore.getState().replaceHistoryMessages('session', messages);
  assert.equal(useChatStore.getState().runtimes.session.messages.length, 1);
  const expert = useChatStore.getState().runtimes['session::expert'].messages;
  assert.equal(expert.length, 2);
  assert.match(expert[0].content, /leader reply/);
  assert.equal(expert[1].content, 'teammate reply');
  assert.match(expert[1].id, /^team-member-analyst@/);
  assert.equal(useChatStore.getState().runtimes['session::summary'].messages.length, 1);
  setTeamOrganizationUiEnabled(false);
  assert.deepEqual(parseHistoryJsonFileToPreviewMessages(records, 'session').map((message) => message.id), ['owner']);
});

test('disabled UI has no organization event subscriptions; disabling unsubscribes', async () => {
  seed();
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const subscriptions = [];
  const original = webClient.on;
  webClient.on = (name, handler) => {
    const entry = { name, handler };
    subscriptions.push(entry);
    return () => subscriptions.splice(subscriptions.indexOf(entry), 1);
  };
  function Probe() {
    useOrganizationEvents();
    return null;
  }
  const root = createRoot(document.getElementById('root'));
  try {
    await act(async () => root.render(React.createElement(Probe)));
    assert.equal(subscriptions.length, 0);
    await act(async () => setTeamOrganizationUiEnabled(true));
    assert.deepEqual(subscriptions.map((entry) => entry.name).sort(), [
      'session.deleted', 'session.archived', 'chat.delta', 'chat.reasoning',
      'chat.final', 'chat.error', 'chat.processing_status', 'chat.interrupt_result',
      'org.turn_completed', 'chat.tool_call', 'chat.tool_result', 'chat.tool_update', 'team.task', 'team.member', 'team.message', 'team.model_changed',
    ].sort());
    assert.ok(subscriptions.some((entry) => entry.name === 'chat.processing_status'));
    assert.ok(subscriptions.some((entry) => entry.name === 'org.turn_completed'));
    await act(async () => setTeamOrganizationUiEnabled(false));
    assert.equal(subscriptions.length, 0);
  } finally {
    await act(async () => root.unmount());
    webClient.on = original;
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});


test('organization terminals handle cold rosters and settle Owner output without clearing foreground work', async () => {
  seed();
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const originalOn = webClient.on;
  const previousSession = useSessionStore.getState().currentSession;
  useSessionStore.setState({ currentSession: { session_id: 'session', team_name: 'owner' } });
  const listeners = new Map();
  webClient.on = (event, handler) => { listeners.set(event, handler); return () => listeners.delete(event); };
  const root = createRoot(document.getElementById('root'));
  function Probe() { useOrganizationEvents(); return null; }
  const chat = useChatStore.getState();
  const emit = (event, team, request, extra = {}) => listeners.get(event)({ payload: {
    session_id: 'session', team_id: team, request_id: request, source: 'org_root_background', ...extra,
  } });
  try {
    await act(async () => { setTeamOrganizationUiEnabled(true); root.render(React.createElement(Probe)); });
    for (const source of ['org_root_background', 'org_root_delivery', 'org_summary_background', 'org_custom']) {
      await act(async () => emit('chat.processing_status', 'expert', source, { source, is_processing: true }));
      await act(async () => emit('chat.error', 'expert', source, { source, role: 'leader', error: 'terminal' }));
      assert.equal(chat.getRuntime('session::expert').isProcessing, false);
      assert.equal(isOrganizationProcessing('session'), false);
    }
    for (const extra of [
      { source: undefined }, { source: 'legacy' }, { role: 'member' }, { role: 'team_leader' },
    ]) {
      await act(async () => {
        emit('chat.processing_status', 'expert', 'error-request', { is_processing: true });
        emit('chat.processing_status', 'expert', 'newer-request', { is_processing: true });
        emit('chat.error', 'expert', 'error-request', { ...extra, error: 'failed' });
      });
      assert.equal(isOrganizationProcessing('session'), true);
      await act(async () => emit('org.turn_completed', 'expert', 'newer-request'));
      assert.equal(isOrganizationProcessing('session'), false);
      assert.equal(chat.getRuntime('session::expert').isProcessing, false);
      await act(async () => {
        emit('chat.processing_status', 'expert', 'only-request', { is_processing: true });
        emit('chat.error', 'expert', 'only-request', { ...extra, error: 'failed' });
      });
      assert.equal(isOrganizationProcessing('session'), false);
      assert.equal(chat.getRuntime('session::expert').isThinking, false);
    }
    await act(async () => {
      emit('chat.processing_status', 'expert', 'cancelled', { is_processing: true });
      useTeamSelectorStore.setState({ runtimes: {} });
      emit('chat.interrupt_result', 'owner', 'stop', { source: 'org_stop', success: true,
        cancelled_requests: [{ team_id: 'expert', request_id: 'cancelled' }] });
    });
    assert.equal(chat.getRuntime('session::expert').isProcessing, false);
    assert.equal(isOrganizationProcessing('session'), false);
    for (const foreground of [false, true]) {
      await act(async () => {
        chat.setProcessing('session', foreground);
        emit('chat.processing_status', 'owner', 'owner-round', { is_processing: true });
        chat.setThinking('session', true);
        chat.addMessage('session', { id: `owner-${foreground}`, role: 'system', content: 'partial', isStreaming: true });
        emit('org.turn_completed', 'owner', 'owner-round');
      });
      assert.equal(chat.getRuntime('session').isProcessing, foreground);
      assert.equal(chat.getRuntime('session').isThinking, foreground);
      assert.equal(Boolean(chat.getRuntime('session').messages.find((m) => m.id === `owner-${foreground}`).isStreaming), foreground);
    }
    await act(async () => {
      emit('chat.processing_status', 'expert', 'independent-child', { is_processing: true });
      emit('chat.interrupt_result', 'owner', 'failed-stop', { source: 'org_owner_stop', success: false });
    });
    assert.equal(chat.getRuntime('session').isProcessing, true);
    await act(async () => emit('chat.interrupt_result', 'owner', 'owner-stop', {
      source: 'org_owner_stop', success: true,
    }));
    assert.equal(chat.getRuntime('session').isProcessing, false);
    assert.equal(chat.getRuntime('session::expert').isProcessing, true);
    await act(async () => emit('org.turn_completed', 'expert', 'independent-child'));
    assert.equal(chat.getRuntime('session').isProcessing, false);
    assert.equal(chat.getRuntime('session::expert').isProcessing, false);
  } finally {
    await act(async () => root.unmount());
    chat.setProcessing('session', false);
    chat.setThinking('session', false);
    chat.stopStreaming('session');
    setTeamOrganizationUiEnabled(false);
    webClient.on = originalOn;
    useSessionStore.setState({ currentSession: previousSession });
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});


for (const roster of [undefined, [], [{ team_id: 'owner' }, { team_id: 'expert' }]]) {
  test(`organization snapshot falls back to session Owner identity: roster=${JSON.stringify(roster)}`, async () => {
    seed();
    const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
    globalThis.window = dom.window;
    globalThis.document = dom.window.document;
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    const originals = { on: webClient.on, request: webClient.request,
      getState: webClient.getState, onStateChange: webClient.onStateChange };
    const previousSession = useSessionStore.getState().currentSession;
    useSessionStore.setState({ currentSession: { session_id: 'session', team_name: 'owner' } });
    const listeners = new Map();
    let tick;
    webClient.on = (event, handler) => { listeners.set(event, handler); return () => listeners.delete(event); };
    webClient.getState = () => 'ready';
    webClient.onStateChange = () => () => {};
    webClient.request = async () => ({ teams: roster, organization_requests: [
      { team_id: 'owner', request_id: 'owner-snapshot', source: 'org_root_background' },
      { team_id: 'expert', request_id: 'expert-snapshot', source: 'org_expert_background' },
    ] });
    dom.window.setInterval = (callback) => { tick = callback; return 1; };
    dom.window.clearInterval = () => {};
    const root = createRoot(document.getElementById('root'));
    function Probe() {
      useOrganizationEvents();
      const key = useOrganizationConversationKey('session');
      const busy = useChatStore((state) => state.runtimes[key]?.isProcessing ?? false);
      return React.createElement('output', null, `${key}:${busy}`);
    }
    const emit = (team, request, source) => listeners.get('org.turn_completed')({ payload: {
      session_id: 'session', team_id: team, request_id: request, source,
    } });
    try {
      await act(async () => {
        setTeamOrganizationUiEnabled(true);
        startExpertRequest('session', 'owner-snapshot', 'org_root_background');
        root.render(React.createElement(Probe));
      });
      await act(async () => tick());
      assert.equal(document.querySelector('output').textContent, 'session::expert:true');
      assert.equal(useChatStore.getState().getRuntime('session::owner')?.isProcessing ?? false, false);
      await act(async () => useTeamSelectorStore.setState((state) => ({ runtimes: {
        ...state.runtimes, session: { ...state.runtimes.session, selectedTeamId: 'idle',
          teams: [...state.runtimes.session.teams, { team_id: 'idle' }] },
      } })));
      assert.equal(document.querySelector('output').textContent, 'session::idle:false');
      await act(async () => {
        emit('owner', 'owner-snapshot', 'org_root_background');
        emit('expert', 'expert-snapshot', 'org_expert_background');
      });
      assert.equal(isOrganizationProcessing('session'), false);
      assert.equal(useChatStore.getState().getRuntime('session::expert').isProcessing, false);
    } finally {
      await act(async () => root.unmount());
      clearOrganizationRequests('session');
      setTeamOrganizationUiEnabled(false);
      Object.assign(webClient, originals);
      useSessionStore.setState({ currentSession: previousSession });
      dom.window.close();
      delete globalThis.window;
      delete globalThis.document;
    }
  });
}


test('Owner store processing combines independent foreground and organization lifecycles', () => {
  seed();
  const chat = useChatStore.getState();
  chat.setProcessing('session', false);
  startExpertRequest('session', 'background', 'org_root_background');
  assert.equal(chat.getRuntime('session').isProcessing, true);
  assert.equal(chat.getRuntime('session').foregroundIsProcessing, false);
  chat.setProcessing('session', true);
  finishExpertRequest('session', 'background');
  assert.equal(chat.getRuntime('session').isProcessing, true);
  chat.setProcessing('session', false);
  assert.equal(chat.getRuntime('session').isProcessing, false);
  startExpertRequest('session::expert', 'child', 'org_expert_background');
  chat.setProcessing('session', true);
  chat.setProcessing('session', false);
  assert.equal(chat.getRuntime('session').isProcessing, true);
  finishExpertRequest('session::expert', 'child');
  assert.equal(chat.getRuntime('session').isProcessing, false);
  startExpertRequest('session::expert', 'direct');
  assert.equal(chat.getRuntime('session').isProcessing, false);
  clearOrganizationRequests('session');
});

// Execute the production event handlers through their activity recovery step;
// subsequent message/tool rendering has its own tests and dependencies.
function loadActivityHandler(eventName) {
  const path = 'hooks/useWebSocket.ts';
  const source = ts.createSourceFile(path, readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8'),
    ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
  let body;
  function visit(node) {
    if (ts.isCallExpression(node) && node.expression.getText(source) === 'webClient.on' &&
      node.arguments[0]?.text === eventName) {
      const statements = node.arguments[1].body.statements;
      const boundary = statements.findIndex(statement =>
        statement.getText(source).startsWith('restoreForegroundProcessing('));
      assert.ok(boundary > 0, `${eventName}: activity recovery precedes rendering`);
      body = statements.slice(0, boundary + 1).map(statement => statement.getText(source)).join('\n');
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.ok(body, `${eventName}: production handler exists`);
  const bindings = {
    teamCancelLiveSuppressRef: { current: new Set() },
    useChatStore,
    isTeamOrganizationUiEnabled,
    isProactiveRecommendationPayload: (payload) => payload.source === 'proactive_recommendation',
    shouldIgnoreTurnOutput: () => false,
    useSessionStore,
    isHiddenTeamTeammateMessagePayload: () => false,
    normalizeToolCallPayload: () => ({}),
    handleTaskInputReceipt: () => false,
    resolveEventSessionId: (payload) => payload.session_id,
    shouldDropDuplicatedEvent: () => false,
  };
  bindings.restoreForegroundProcessing = loadCallback(path, 'restoreForegroundProcessing', bindings);
  const { outputText } = ts.transpileModule(`const callback = ({ payload }) => { ${body} };`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None },
  });
  return new Function(...Object.keys(bindings), `${outputText}\nreturn callback;`)(...Object.values(bindings));
}

for (const eventName of ['chat.delta', 'chat.reasoning', 'chat.tool_call']) {
  for (const source of ['org_root_background', 'org_root_delivery']) {
    test(`${eventName}: ${source} activity cannot leave Owner foreground busy`, () => {
      seed();
      setTeamOrganizationUiEnabled(true);
      const chat = useChatStore.getState();
      chat.setProcessing('session', false);
      const activity = loadActivityHandler(eventName);
      const payload = { session_id: 'session', team_id: 'owner', request_id: 'background', source };
      try {
        // Activity can arrive before processing=true or after its terminal.
        activity({ payload });
        assert.equal(chat.getRuntime('session').foregroundIsProcessing, false);
        startExpertRequest('session', 'background', source);
        assert.equal(chat.getRuntime('session').isProcessing, true);
        activity({ payload });
        finishExpertRequest('session', 'background');
        assert.equal(chat.getRuntime('session').isProcessing, false);
        activity({ payload });
        assert.equal(chat.getRuntime('session').isProcessing, false);
        // An independent foreground input must survive this background ending.
        chat.setProcessing('session', true);
        startExpertRequest('session', 'background', source);
        activity({ payload });
        finishExpertRequest('session', 'background');
        assert.equal(chat.getRuntime('session').foregroundIsProcessing, true);
        assert.equal(chat.getRuntime('session').isProcessing, true);
      } finally {
        chat.setProcessing('session', false);
        clearOrganizationRequests('session');
        setTeamOrganizationUiEnabled(false);
      }
    });
  }

  for (const source of [undefined, 'org_expert_direct', 'org_root_delivery', 'proactive_recommendation']) {
    test(`${eventName}: foreground recovery preserves existing source behavior: ${source}`, () => {
      seed();
      // With the feature disabled, organization-tagged legacy output keeps its behavior.
      setTeamOrganizationUiEnabled(source !== 'org_root_delivery');
      const chat = useChatStore.getState();
      chat.setProcessing('session', false);
      const activity = loadActivityHandler(eventName);
      try {
        activity({ payload: { session_id: 'session', team_id: 'owner', source } });
        assert.equal(chat.getRuntime('session').foregroundIsProcessing, source !== 'proactive_recommendation');
      } finally {
        chat.setProcessing('session', false);
        setTeamOrganizationUiEnabled(false);
      }
    });
  }
}

for (const direct of [undefined, [], [{ team_id: 'expert', request_id: 'direct' }]]) {
  test(`mixed snapshots preserve direct requests according to their own snapshot: ${JSON.stringify(direct)}`, () => {
    seed();
    startExpertRequest('session::expert', 'direct');
    startExpertRequest('session::expert', 'background', 'org_expert_background');
    reconcileOrganizationRequests('session', 'owner', [], organizationProcessingRevision('session'), direct);
    const expectedBusy = direct === undefined || direct.length > 0;
    assert.equal(useChatStore.getState().getRuntime('session::expert').isProcessing, expectedBusy);
    assert.equal(useChatStore.getState().getRuntime('session').isProcessing, false);
    finishExpertRequest('session::expert', 'direct');
    assert.equal(useChatStore.getState().getRuntime('session::expert').isProcessing, false);
    clearOrganizationRequests('session');
  });
}

for (const roster of [undefined, [], [{ team_id: 'expert' }]]) {
  test(`store Team list uses persisted Owner identity with incomplete roster: ${JSON.stringify(roster)}`, async () => {
    seed();
    setTeamOrganizationUiEnabled(true);
    const originalRequest = webClient.request;
    const previousSession = useSessionStore.getState().currentSession;
    useSessionStore.setState({ currentSession: { session_id: 'session', team_name: 'owner' } });
    webClient.request = async () => ({ teams: roster, organization_requests: [
      { team_id: 'owner', request_id: 'root', source: 'org_root_background' },
    ], expert_requests: [{ team_id: 'expert', request_id: 'direct' }] });
    try {
      await useTeamSelectorStore.getState().fetchTeams('session');
      assert.equal(useChatStore.getState().getRuntime('session').isProcessing, true);
      assert.equal(useChatStore.getState().getRuntime('session::owner')?.isProcessing ?? false, false);
      assert.equal(useChatStore.getState().getRuntime('session::expert').isProcessing, true);
      finishExpertRequest('session', 'root');
      assert.equal(useChatStore.getState().getRuntime('session').isProcessing, false);
      assert.equal(useChatStore.getState().getRuntime('session::expert').isProcessing, true);
      finishExpertRequest('session::expert', 'direct');
      assert.equal(isOrganizationProcessing('session'), false);
    } finally {
      webClient.request = originalRequest;
      clearOrganizationRequests('session');
      setTeamOrganizationUiEnabled(false);
      useSessionStore.setState({ currentSession: previousSession });
    }
  });
}

test('explicit Owner pause remains pause while organization requests are running', async () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  useSessionStore.getState().setMode('session', 'team');
  useTeamSelectorStore.setState((state) => ({ runtimes: {
    session: { ...state.runtimes.session, selectedTeamId: 'owner' },
  } }));
  startExpertRequest('session', 'background', 'org_root_background');
  const calls = [];
  const interrupt = loadCallback('hooks/useWebSocket.ts', 'interrupt', {
    pauseSettleGuardRef: { current: new Set() },
    selectedExpertTeamId, organizationOwnerStopTarget, sendExpertMessage, useSessionStore,
    getSessionWorkContext: () => ({}), resolveOutgoingMode: (_sid, mode) => mode,
    request: async (method, params) => { calls.push({ method, params }); return { success: true }; },
    onErrorRef: { current: (error) => assert.fail(error) }, t: (key) => key,
  });
  try {
    assert.equal(await interrupt('session', 'pause'), true);
    assert.equal(calls[0].params.intent, 'pause');
    assert.equal(calls[0].params.organization_stop, undefined);
    assert.equal(calls[0].params.target_team_id, undefined);
  } finally {
    clearOrganizationRequests('session');
    setTeamOrganizationUiEnabled(false);
  }
});


test('organization Hook synchronizes direct and background snapshots together', async () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const originals = { on: webClient.on, request: webClient.request,
    getState: webClient.getState, onStateChange: webClient.onStateChange };
  let tick;
  let expertRequests = [{ team_id: 'expert', request_id: 'direct' }];
  webClient.on = () => () => {};
  webClient.getState = () => 'ready';
  webClient.onStateChange = () => () => {};
  webClient.request = async () => ({ organization_requests: [], expert_requests: expertRequests });
  dom.window.setInterval = (callback) => { tick = callback; return 1; };
  dom.window.clearInterval = () => {};
  const root = createRoot(document.getElementById('root'));
  function Probe() { useOrganizationEvents(); return null; }
  try {
    startExpertRequest('session::expert', 'direct');
    await act(async () => root.render(React.createElement(Probe)));
    await act(async () => tick());
    assert.equal(useChatStore.getState().getRuntime('session::expert').isProcessing, true);
    assert.equal(useChatStore.getState().getRuntime('session').isProcessing, false);
    expertRequests = [];
    await act(async () => tick());
    assert.equal(useChatStore.getState().getRuntime('session::expert').isProcessing, false);
  } finally {
    await act(async () => root.unmount());
    clearOrganizationRequests('session');
    setTeamOrganizationUiEnabled(false);
    Object.assign(webClient, originals);
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});

test('organization model change refreshes only its session Team list and unsubscribes on unmount', async () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const originals = { on: webClient.on, getState: webClient.getState, onStateChange: webClient.onStateChange };
  const originalFetch = useTeamSelectorStore.getState().fetchTeams;
  const callbacks = new Map();
  const calls = [];
  webClient.on = (event, callback) => { callbacks.set(event, callback); return () => callbacks.delete(event); };
  webClient.getState = () => 'disconnected';
  webClient.onStateChange = () => () => {};
  useTeamSelectorStore.setState({ fetchTeams: async (sessionId) => { calls.push(sessionId); return []; } });
  const root = createRoot(document.getElementById('root'));
  function Probe() { useOrganizationEvents(); return null; }
  try {
    await act(async () => root.render(React.createElement(Probe)));
    await act(async () => callbacks.get('team.model_changed')({
      payload: { session_id: 'session', team_id: 'expert', model_name: 'deepseek-flash' },
    }));
    assert.deepEqual(calls, ['session']);
  } finally {
    await act(async () => root.unmount());
    assert.equal(callbacks.has('team.model_changed'), false);
    useTeamSelectorStore.setState({ fetchTeams: originalFetch });
    setTeamOrganizationUiEnabled(false);
    Object.assign(webClient, originals);
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});


test('idle organization cancel does not persist a new Owner stop', () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  useTeamSelectorStore.setState(state => ({ runtimes: { session: {
    ...state.runtimes.session, selectedTeamId: 'owner',
    teams: state.runtimes.session.teams.map(team => ({ ...team, organization_id: 'org' })),
  } } }));
  const chat = useChatStore.getState();
  chat.setProcessing('session', false);
  assert.equal(organizationOwnerStopTarget('session'), null);
  chat.setProcessing('session', true);
  assert.equal(organizationOwnerStopTarget('session'), 'owner');
  chat.setProcessing('session', false);
  setTeamOrganizationUiEnabled(false);
});

for (const intent of ['resume', 'supplement']) {
  for (const success of [true, false]) {
    test(`Owner ${intent} clears its stopped flag only when admitted: ${success}`, async () => {
      seed();
      setOrganizationOwnerStopped('session', true);
      const interrupt = loadCallback('hooks/useWebSocket.ts', 'interrupt', {
        selectedExpertTeamId: () => null,
        organizationOwnerStopTarget,
        useSessionStore,
        getSessionWorkContext: () => ({}),
        resolveOutgoingMode: (_sessionId, mode) => mode,
        resolvePlanEntryPayload: () => ({}),
        request: async () => ({ success }),
        setOrganizationOwnerStopped,
        clearConnectionPresentationForUserAction() {},
        consumePlanEntryMark() {},
        onErrorRef: { current: error => assert.fail(error) },
        t: key => key,
      });
      assert.equal(await interrupt('session', intent), success);
      assert.equal(isOrganizationOwnerStopped('session'), !success);
      clearOrganizationRequests('session');
    });
  }
}

test('stopped Owner still receives terminal and board events while late deltas are suppressed', () => {
  seed();
  setOrganizationOwnerStopped('session', true);
  const resolve = loadCallback('hooks/useWebSocket.ts', 'resolveEventSessionId', {
    getPayloadSessionId: payload => payload.session_id,
    isOrganizationOwnerStopped,
    expertTeamId: () => null,
    ensureSessionRuntimes() {},
    useChatStore,
  });
  const payload = { session_id: 'session', source: 'org_root_background' };
  for (const event of ['chat.delta', 'chat.reasoning', 'chat.tool_call', 'chat.tool_result']) {
    assert.equal(resolve(payload, event), null);
  }
  for (const event of ['chat.final', 'chat.error', 'team.member', 'team.task', 'chat.processing_status']) {
    assert.equal(resolve(payload, event), 'session');
  }
  assert.ok(expertProcessingSnapshot().keys.includes('session'));
  reconcileOrganizationRequests('session', 'owner', [], organizationProcessingRevision('session'), [], false);
  assert.equal(isOrganizationOwnerStopped('session'), false);
  assert.equal(resolve(payload, 'chat.delta'), 'session');
  assert.equal(expertProcessingSnapshot().keys.includes('session'), false);
});

test('history before team.list isolates uninstalled child records without org source tags', () => {
  seed();
  const previousSession = useSessionStore.getState().currentSession;
  useSessionStore.setState({ currentSession: { session_id: 'session', team_name: 'owner' } });
  useTeamSelectorStore.setState({ runtimes: {} });
  setTeamOrganizationUiEnabled(true);
  const record = (team, member) => ({
    session_id: 'session', event_type: 'chat.tool_call', role: 'teammate', member_name: member,
    team_id: team, timestamp: 1_700_000_000_000,
    tool_call: { id: `call-${member}`, name: 'view_task', arguments: {} },
  });
  try {
    const state = parseOrganizationHistoryPanelRecords([
      record('owner', 'owner-member'),
      { ...record('', 'child-member'), event_payload: { team_id: 'removed-child' } },
    ], 'session');
    assert.deepEqual(state.members.map(member => member.member_id), ['owner-member']);
    assert.equal(state.organizationExecutionEvents['removed-child'].length, 1);
  } finally {
    useSessionStore.setState({ currentSession: previousSession });
    setTeamOrganizationUiEnabled(false);
  }
});


test('member tool process events always contain renderable strings for missing data', () => {
  seed();
  const projector = new MemberToolEventProjector();
  const key = 'session::missing-tool-data';
  const payload = { role: 'teammate', member_name: 'worker', request_id: 'round' };
  projector.toolCall(key, payload, { id: 'empty-call', name: 'noop', memberName: 'worker' });
  projector.toolResult(key, payload, { toolCallId: 'empty-call', toolName: 'noop' });
  const events = useSessionStore.getState().runtimes[key].teamMemberExecutionEvents;
  assert.equal(events.length, 2);
  assert.deepEqual(events.map(event => event.content.trim()), ['', '']);
});


test('child final-only output populates its member process panel and stays isolated by Team', async () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const originals = { on: webClient.on, getState: webClient.getState, onStateChange: webClient.onStateChange };
  const callbacks = new Map();
  webClient.on = (event, callback) => { callbacks.set(event, callback); return () => callbacks.delete(event); };
  webClient.getState = () => 'disconnected';
  webClient.onStateChange = () => () => {};
  const root = createRoot(document.getElementById('root'));
  function Probe() { useOrganizationEvents(); return null; }
  const emit = payload => callbacks.get('chat.final')({ payload });
  const payload = {
    session_id: 'session', team_id: 'expert', member_name: 'final-only-worker', role: 'teammate',
    source: 'org_expert_background', request_id: 'final-only-round', timestamp: 1_700_000_000,
    content: 'Completed analysis',
  };
  try {
    await act(async () => root.render(React.createElement(Probe)));
    await act(async () => {
      emit(payload);
      emit(payload);
      emit({ ...payload, team_id: 'summary-final-only', source: 'org_summary_background', content: 'Summary result' });
      emit({ ...payload, role: 'leader', member_name: 'team_leader' });
      emit({ ...payload, member_name: undefined });
      emit({ ...payload, content: '  ' });
      emit({ ...payload, team_id: 'owner', source: 'org_root_background' });
    });
    const events = useSessionStore.getState().runtimes['session::expert'].teamMemberExecutionEvents
      .filter(event => event.member_id === 'final-only-worker');
    assert.equal(events.length, 1);
    assert.equal(events[0].kind, 'final');
    assert.equal(events[0].content, 'Completed analysis');
    assert.equal(events[0].timestamp, 1_700_000_000_000);
    assert.ok(events[0].title);
    const summary = useSessionStore.getState().runtimes['session::summary-final-only'].teamMemberExecutionEvents;
    assert.equal(summary.length, 1);
    assert.equal(summary[0].content, 'Summary result');
    assert.equal(useSessionStore.getState().runtimes.session.teamMemberExecutionEvents
      .some(event => event.member_id === 'final-only-worker'), false);
  } finally {
    await act(async () => root.unmount());
    setTeamOrganizationUiEnabled(false);
    Object.assign(webClient, originals);
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});


for (const outcome of ['success', 'failure', 'disconnect']) {
  test(`Owner stop is immediate before acknowledgement and restores on ${outcome}`, async () => {
    seed();
    clearOrganizationRequests('session');
    setTeamOrganizationUiEnabled(true);
    useTeamSelectorStore.setState((state) => ({ runtimes: {
      ...state.runtimes, session: { ...state.runtimes.session, selectedTeamId: 'owner' },
    } }));
    useSessionStore.getState().setMode('session', 'team');
    const chat = useChatStore.getState();
    chat.setProcessing('session', true);
    startExpertRequest('session::expert', 'child-running', 'org_expert_background');
    let complete;
    let fail;
    const response = new Promise((resolve, reject) => { complete = resolve; fail = reject; });
    const interrupt = loadCallback('hooks/useWebSocket.ts', 'interrupt', {
      selectedExpertTeamId: () => null,
      organizationOwnerStopTarget,
      useSessionStore,
      useChatStore,
      getSessionWorkContext: () => ({}),
      resolveOutgoingMode: (_sessionId, mode) => mode,
      setOrganizationOwnerStopped,
      isOrganizationOwnerStopped,
      closeActiveTeamLeaderMessages() {},
      request: async () => response,
      onErrorRef: { current() {} },
      t: key => key,
    });
    try {
      const pending = interrupt('session', 'cancel');
      assert.equal(isOrganizationOwnerStopped('session'), true);
      assert.equal(chat.getRuntime('session').isProcessing, false);
      assert.equal(chat.getRuntime('session').isThinking, false);
      assert.equal(chat.getRuntime('session::expert').isProcessing, true);
      startExpertRequest('session::expert', 'late-child-round', 'org_expert_background');
      assert.equal(chat.getRuntime('session').isProcessing, false);
      if (outcome === 'disconnect') fail(new Error('disconnected'));
      else complete({ success: outcome === 'success' });
      assert.equal(await pending, outcome === 'success');
      assert.equal(isOrganizationOwnerStopped('session'), outcome === 'success');
      assert.equal(chat.getRuntime('session').isProcessing, outcome !== 'success');
      assert.equal(chat.getRuntime('session::expert').isProcessing, true);
    } finally {
      chat.setProcessing('session', false);
      clearOrganizationRequests('session');
      setTeamOrganizationUiEnabled(false);
    }
  });
}


for (const ownerOnly of [true, false]) {
  test(`cancel preserves running subagents only for an Owner-only stop: ${ownerOnly}`, async () => {
    const cancelled = [];
    const cancel = loadCallback('hooks/useWebSocket.ts', 'cancel', {
      useChatStore,
      organizationOwnerStopTarget: () => ownerOnly ? 'owner' : null,
      interrupt: async () => true,
      useSubagentStore: { getState: () => ({ markRunningSubagentsCancelled: id => cancelled.push(id) }) },
      onErrorRef: { current: error => assert.fail(error) },
      t: key => key,
    });
    await cancel('session');
    assert.deepEqual(cancelled, ownerOnly ? [] : ['session']);
  });
}


function metadataBindings() {
  return {
    dedupeSessionMetadataRequest, metadataRequestKey,
    webClient, useSessionStore, maySnapshotRelightProcessing, shouldKeepLocalCronProcessing, isTeamAgentMode,
    metadataDowngradeAllowedRef: { current: new Set() },
    sessionAuthRequiredRef: { current: new Set() },
    useCronStore: { getState: () => ({ lastRunSessionId: {} }) },
    browserClientCapabilities: { getEpoch: () => 1 },
    requestWithClientContextRetry: (request, ...args) => request(...args),
    isAuthRequiredError: error => { throw error; },
  };
}

test('pending Owner stop retains live background rounds for failure rollback', () => {
  seed();
  clearOrganizationRequests('session');
  useChatStore.getState().setProcessing('session', false);
  startExpertRequest('session', 'owner-background', 'org_root_background');
  setOrganizationOwnerStopped('session', true, true);
  assert.equal(useChatStore.getState().getRuntime('session').isProcessing, false);
  setOrganizationOwnerStopped('session', false);
  assert.equal(useChatStore.getState().getRuntime('session').isProcessing, true);
  setOrganizationOwnerStopped('session', true);
  setOrganizationOwnerStopped('session', false);
  assert.equal(useChatStore.getState().getRuntime('session').isProcessing, false);
  clearOrganizationRequests('session');
});


for (const stoppedBy of ['local', 'persisted', 'neither']) {
  test(`metadata refresh cannot relight a stopped Owner: ${stoppedBy}`, async () => {
    seed();
    clearOrganizationRequests('session');
    const chat = useChatStore.getState();
    chat.setProcessing('session', true);
    startExpertRequest('session::expert', 'child-running', 'org_expert_background');
    if (stoppedBy === 'local') setOrganizationOwnerStopped('session', true, true);
    let projected;
    const refresh = loadCallback('App.tsx', 'fetchSessionMetadata', {
      ...metadataBindings(),
      useChatStore,
      request: async () => ({ session_id: 'session', is_processing: true, status: 'processing',
        organization_owner_stopped: stoppedBy === 'persisted' }),
      sessionIdRef: { current: 'other-session' },
      upsertSessionMetadata: session => { projected = session; },
      useWorkspaceStore: { getState: () => ({ upsertSession() {} }) },
      setProcessing: chat.setProcessing,
      setThinking: chat.setThinking,
      isOrganizationOwnerStopped,
      setOrganizationOwnerStopped,
      organizationOwnerStateRevision,
    });
    try {
      assert.ok(await refresh('session'));
      assert.equal(chat.getRuntime('session').isProcessing, stoppedBy === 'neither');
      assert.equal(projected.is_processing, stoppedBy === 'neither');
      if (stoppedBy !== 'neither') assert.equal(projected.status, 'interrupted');
      assert.equal(chat.getRuntime('session::expert').isProcessing, true);
    } finally {
      chat.setProcessing('session', false);
      clearOrganizationRequests('session');
    }
  });
}


test('a snapshot received while Owner stop is pending cannot clear its local stop', () => {
  seed();
  clearOrganizationRequests('session');
  setOrganizationOwnerStopped('session', true, true);
  reconcileOrganizationRequests('session', 'owner', [
    { team_id: 'expert', request_id: 'child-running', source: 'org_expert_background' },
  ], organizationProcessingRevision('session'), [], false);
  assert.equal(isOrganizationOwnerStopped('session'), true);
  assert.equal(useChatStore.getState().getRuntime('session').isProcessing, false);
  setOrganizationOwnerStopped('session', false);
  assert.equal(useChatStore.getState().getRuntime('session').isProcessing, true);
  clearOrganizationRequests('session');
});

test('stopped Owner rejects late foreground deltas without an organization source tag', () => {
  seed();
  clearOrganizationRequests('session');
  setOrganizationOwnerStopped('session', true);
  const resolve = loadCallback('hooks/useWebSocket.ts', 'resolveEventSessionId', {
    getPayloadSessionId: payload => payload.session_id,
    isOrganizationOwnerStopped,
    expertTeamId: () => null,
    ensureSessionRuntimes() {},
    useChatStore,
  });
  try {
    for (const event of ['chat.delta', 'chat.reasoning', 'chat.tool_call', 'chat.tool_result']) {
      assert.equal(resolve({ session_id: 'session' }, event), null);
    }
    assert.equal(resolve({ session_id: 'session' }, 'chat.final'), 'session');
  } finally {
    clearOrganizationRequests('session');
  }
});


for (const newerAction of ['child-progress', 'owner-input']) {
  test(`persisted Owner stop recovery distinguishes ${newerAction} during metadata query`, async () => {
    seed();
    clearOrganizationRequests('session');
    const chat = useChatStore.getState();
    chat.setProcessing('session', true);
    let complete;
    const response = new Promise(resolve => { complete = resolve; });
    const refresh = loadCallback('App.tsx', 'fetchSessionMetadata', {
      ...metadataBindings(),
      useChatStore, request: async () => response, sessionIdRef: { current: 'other-session' },
      browserClientCapabilities: { getEpoch: () => 0 },
      dedupeSessionMetadataRequest, metadataRequestKey,
      upsertSessionMetadata() {}, useWorkspaceStore: { getState: () => ({ upsertSession() {} }) },
      setProcessing: chat.setProcessing, setThinking: chat.setThinking,
      isOrganizationOwnerStopped, setOrganizationOwnerStopped, organizationOwnerStateRevision,
    });
    try {
      const pending = refresh('session');
      startExpertRequest('session::expert', 'child-running', 'org_expert_background');
      if (newerAction === 'owner-input') setOrganizationOwnerStopped('session', false);
      complete({ session_id: 'session', is_processing: true, organization_owner_stopped: true });
      assert.ok(await pending);
      assert.equal(isOrganizationOwnerStopped('session'), newerAction === 'child-progress');
      assert.equal(chat.getRuntime('session').isProcessing, newerAction === 'owner-input');
      assert.equal(chat.getRuntime('session::expert').isProcessing, true);
    } finally {
      chat.setProcessing('session', false);
      clearOrganizationRequests('session');
    }
  });
}

test('expert group messages and task transitions arrive offscreen, deduplicate and survive switching Teams', async () => {
  seed();
  for (const key of ['session::expert', 'session::summary']) {
    useChatStore.getState().removeRuntime(key);
    useSessionStore.getState().removeRuntime(key);
  }
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const originals = { on: webClient.on, request: webClient.request, getState: webClient.getState, onStateChange: webClient.onStateChange };
  const callbacks = new Map();
  const snapshots = [];
  webClient.on = (event, callback) => { callbacks.set(event, callback); return () => callbacks.delete(event); };
  webClient.getState = () => 'disconnected';
  webClient.onStateChange = () => () => {};
  webClient.request = async (method, params) => {
    snapshots.push({ method, params });
    return { members: [], tasks: [{ task_id: 'shared-task', title: params.team_name, status: 'in_progress' }] };
  };
  useTeamSelectorStore.setState((state) => ({ runtimes: { ...state.runtimes,
    session: { ...state.runtimes.session, selectedTeamId: 'owner', teams: [
      { team_id: 'owner', is_owner: true }, { team_id: 'expert' }, { team_id: 'summary' },
    ] },
  } }));
  const ownerMessages = useChatStore.getState().getRuntime('session').messages;
  const root = createRoot(document.getElementById('root'));
  function Probe() { useOrganizationEvents(); return null; }
  try {
    await act(async () => { setTeamOrganizationUiEnabled(true); root.render(React.createElement(Probe)); });
    const message = (team) => ({ session_id: 'session', team_id: team, event: {
      type: 'team.message.p2p', message_id: 'same-message', from_member: 'writer', to_member: 'reviewer',
      timestamp: 1700000000000, content: `only-${team}`,
    } });
    await act(async () => {
      for (const team of ['expert', 'summary']) {
        callbacks.get('team.message')({ payload: message(team) });
        callbacks.get('team.message')({ payload: message(team) });
        callbacks.get('team.task')({ payload: { session_id: 'session', event: {
          type: 'team.task.claimed', team_id: team, task_id: 'shared-task', title: `${team} title`,
          member_id: 'writer', status: 'in_progress', timestamp: 1700000000100,
        } } });
      }
    });
    for (const team of ['expert', 'summary']) {
      assert.equal(useChatStore.getState().getRuntime(`session::${team}`).messages.length, 1);
      const projection = useSessionStore.getState().runtimes[`session::${team}`];
      assert.equal(projection.teamTaskTimeline[0].type, 'team.task.claimed');
      assert.equal(projection.teamTasks[0].title, `${team} title`);
    }
    assert.deepEqual(useChatStore.getState().getRuntime('session').messages, ownerMessages);
    assert.equal(snapshots.length, 0);
    await act(async () => useTeamSelectorStore.getState().selectTeam('session', 'expert'));
    await act(async () => useTeamSelectorStore.getState().selectTeam('session', 'summary'));
    assert.equal(useSessionStore.getState().runtimes['session::expert'].teamTaskTimeline.length, 1);
    assert.equal(useSessionStore.getState().runtimes['session::summary'].teamTaskTimeline.length, 1);
  } finally {
    await act(async () => root.unmount());
    setTeamOrganizationUiEnabled(false);
    Object.assign(webClient, originals);
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});

test('SwarmFlow task progress survives enabling Organization and restoring an empty owner snapshot', async () => {
  seed();
  const original = webClient.request;
  const records = ['completed', 'cancelled'].map((status, index) => ({
    session_id: 'session', role: 'assistant', timestamp: 1700000000000 + index,
    event_type: 'team.task',
    event: {
      type: `team.task.${status}`, team_id: 'travel-guide', workflow_run_id: 'wf_1',
      task_id: `wf_1:step-${index}`, title: `Step ${index}`, status,
    },
  }));
  webClient.request = async method => {
    if (method === 'team.history.get') return { records, has_more: false };
    return { members: [], tasks: [] };
  };
  try {
    for (const enabled of [false, true, false, true]) {
      setTeamOrganizationUiEnabled(enabled);
      const state = await loadTeamHistoryPanelState('session');
      assert.deepEqual(state.tasks.map(task => task.status), ['completed', 'cancelled']);
      assert.equal(state.taskEvents.length, 2);
      assert.deepEqual(state.taskTimeline.map(item => item.type), ['team.task.completed', 'team.task.cancelled']);
      assert.equal(state.organizationTeamStates, undefined);
    }
  } finally {
    webClient.request = original;
    setTeamOrganizationUiEnabled(false);
  }
});

test('workflow history preserves explicit and known expert identities without creating a team for the flow', () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  const task = {
    type: 'team.task.completed', team_id: 'travel-guide', workflow_run_id: 'wf_1',
    task_id: 'wf_1:step', title: 'Publish', status: 'completed',
  };
  const base = { session_id: 'session', role: 'assistant', event_type: 'team.task', timestamp: 1700000000000 };
  try {
    const state = parseOrganizationHistoryPanelRecords([
      { ...base, event: task },
      { ...base, event_payload: { team_id: 'expert', event: { ...task, task_id: 'wf_1:scoped' } } },
      { ...base, event: { ...task, team_id: 'expert', task_id: 'known' } },
      { ...base, team_id: 'offline', event: { ...task, task_id: 'offline-task' } },
    ], 'session');
    assert.deepEqual(state.tasks.map(item => item.task_id), ['wf_1:step']);
    assert.deepEqual(state.organizationTeamStates.expert.tasks.map(item => item.task_id), ['wf_1:scoped', 'known']);
    assert.equal(state.organizationTeamStates.offline.tasks[0].task_id, 'offline-task');
  } finally {
    setTeamOrganizationUiEnabled(false);
  }
});

test('workflow replay keeps the same task and member ownership before and after team.list', () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  const previousSession = useSessionStore.getState().currentSession;
  const runtimes = useTeamSelectorStore.getState().runtimes;
  const base = { session_id: 'session', role: 'assistant', timestamp: 1700000000000 };
  const task = { type: 'team.task.completed', workflow_run_id: 'wf_1', status: 'completed' };
  const member = { type: 'team.member.spawned', workflow_run_id: 'wf_1', status: 'busy' };
  const records = [
    { ...base, event_type: 'team.task', event: { ...task, team_id: 'expert', task_id: 'real-task' } },
    { ...base, event_type: 'team.member', event: { ...member, team_id: 'expert', member_id: 'real-worker' } },
    { ...base, event_type: 'team.task', source: 'org_root_background',
      event: { ...task, team_id: 'travel-guide', task_id: 'wf_1:step' } },
    { ...base, event_type: 'team.member', source: 'org_root_background',
      event: { ...member, team_id: 'travel-guide', member_id: 'wf_1:worker' } },
  ];
  try {
    useSessionStore.setState({ currentSession: { session_id: 'session', team_name: 'owner' } });
    for (const teams of [{}, runtimes]) {
      useTeamSelectorStore.setState({ runtimes: teams });
      const state = parseOrganizationHistoryPanelRecords(records, 'session');
      assert.deepEqual(Object.keys(state.organizationTeamStates), ['expert']);
      const expert = state.organizationTeamStates.expert;
      assert.deepEqual(expert.tasks.map(item => item.task_id), ['real-task']);
      assert.deepEqual(expert.taskTimeline.map(item => item.task_id), ['real-task']);
      assert.deepEqual(expert.members.map(item => item.member_id), ['real-worker']);
      assert.deepEqual(state.tasks.map(item => item.task_id), ['wf_1:step']);
      assert.deepEqual(state.members.map(item => item.member_id), ['wf_1:worker']);
    }
  } finally {
    useTeamSelectorStore.setState({ runtimes });
    useSessionStore.setState({ currentSession: previousSession });
    setTeamOrganizationUiEnabled(false);
  }
});

function groupHistoryRecords() {
  return ['owner', 'expert', 'summary'].flatMap((team, index) => [
    { session_id: 'session', team_id: team, role: 'assistant', timestamp: 1700000000000 + index,
      event_type: 'team.message', event: { type: 'team.message.p2p', message_id: `message-${team}`,
        from_member: 'writer', to_member: 'reviewer', content: `only-${team}`, timestamp: 1700000000000 + index } },
    { session_id: 'session', role: 'assistant', timestamp: 1700000000000 + index,
      event_type: 'team.task', event: { type: 'team.task.created', team_id: team, task_id: 'shared-task',
        title: `${team} title`, status: 'pending', timestamp: 1700000000000 + index } },
  ]);
}

test('history scopes group messages, task boards and transitions to Owner, experts and Summary Team', () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  try {
    const state = parseOrganizationHistoryPanelRecords(groupHistoryRecords(), 'session');
    assert.equal(state.messages.length, 1);
    assert.match(state.messages[0].content, /only-owner/);
    assert.deepEqual(state.taskTimeline.map((event) => event.title), ['owner title']);
    assert.equal(state.tasks[0].title, 'owner title');
    for (const team of ['expert', 'summary']) {
      const projection = state.organizationTeamStates[team];
      assert.equal(projection.messages.length, 1);
      assert.match(projection.messages[0].content, new RegExp(`only-${team}`));
      assert.deepEqual(projection.taskTimeline.map((event) => event.title), [`${team} title`]);
      assert.equal(projection.tasks[0].title, `${team} title`);
    }
    setTeamOrganizationUiEnabled(false);
    assert.equal(parseOrganizationHistoryPanelRecords(groupHistoryRecords(), 'session').messages.length, 3);
  } finally { setTeamOrganizationUiEnabled(false); }
});

test('restoring group history populates child conversations and preserves live messages and task snapshots', () => {
  seed();
  for (const key of ['session::expert', 'session::summary']) useSessionStore.getState().removeRuntime(key);
  setTeamOrganizationUiEnabled(true);
  try {
    const state = parseOrganizationHistoryPanelRecords(groupHistoryRecords(), 'session');
    useSessionStore.getState().ensureRuntime('session::expert');
    useSessionStore.getState().setTeamTasks('session::expert', [
      { task_id: 'shared-task', title: 'Newer snapshot title', status: 'completed', timestamp: 1700000099999 },
    ]);
    restoreOrganizationGroupHistory('session', state);
    restoreOrganizationGroupHistory('session', state);
    const projection = useSessionStore.getState().runtimes['session::expert'];
    assert.equal(projection.teamTaskTimeline.length, 1);
    assert.equal(projection.teamHistoryMessages.length, 1);
    assert.equal(projection.teamTasks[0].title, 'Newer snapshot title');
    assert.equal(projection.teamTasks[0].status, 'completed');
    const liveCopy = { ...projection.teamHistoryMessages[0], id: 'different-live-id' };
    assert.equal(mergeUniqueMessages([...projection.teamHistoryMessages, liveCopy]).length, 1);
    assert.match(useSessionStore.getState().runtimes['session::summary'].teamHistoryMessages[0].content, /only-summary/);
  } finally { setTeamOrganizationUiEnabled(false); }
});

test('history task reconciliation requests the Owner snapshot even while an expert is selected', async () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  const previousSession = useSessionStore.getState().currentSession;
  useSessionStore.setState({ currentSession: { session_id: 'session', team_name: 'expert' } });
  const original = webClient.request;
  let snapshotParams;
  webClient.request = async (method, params) => {
    if (method === 'team.history.get') return { records: groupHistoryRecords(), has_more: false };
    snapshotParams = params;
    return {
      members_source: 'live', members: [{ member_id: 'owner-member', status: 'ready' }],
      tasks: [{ task_id: 'owner-task', title: 'Owner snapshot', status: 'completed' }],
    };
  };
  try {
    const state = await loadTeamHistoryPanelState('session');
    assert.deepEqual(snapshotParams, { session_id: 'session', team_name: 'owner' });
    assert.deepEqual(state.members.map(member => member.member_id), ['owner-member']);
    assert.equal(state.tasks[0].title, 'Owner snapshot');
    assert.equal(state.organizationTeamStates.expert.tasks[0].title, 'expert title');
  } finally {
    webClient.request = original;
    useSessionStore.setState({ currentSession: previousSession });
    setTeamOrganizationUiEnabled(false);
  }
});

for (const finalOwner of ['owner', 'summary', undefined]) {
  test(`a pending history snapshot follows a corrected owner with at most one retry (${finalOwner})`, async (t) => {
    seed();
    setTeamOrganizationUiEnabled(true);
    const saved = useSessionStore.getState().currentSession;
    useSessionStore.setState({ currentSession: { session_id: 'session', team_name: 'expert' } });
    const publishOwner = (owner) => useTeamSelectorStore.setState({ runtimes: { session: {
      selectedTeamId: 'expert', teams: owner ? [{ team_id: owner, is_owner: true }] : [],
    } } });
    publishOwner(undefined);
    const requests = [];
    t.mock.method(webClient, 'request', async (method, params) => {
      if (method === 'team.history.get') {
        const records = groupHistoryRecords();
        if (!finalOwner) {
          const base = { session_id: 'session', role: 'assistant', timestamp: 1700000000123 };
          records.push(
            null,
            { ...base, event_type: 'team.member', event: { type: 'team.member.registered', member_id: 'session-writer' } },
            { ...base, event_type: 'team.task', event: { type: 'team.task.created', task_id: 'session-task' } },
            { ...base, event_type: 'team.message', event: { type: 'team.message.p2p', message_id: 'session-message',
              from_member: 'session-writer', content: 'Session note' } },
            { ...base, event_type: 'team.member', event_payload: { team_name: 'expert', event: {
              type: 'team.member.registered', member_id: 'expert-writer',
            } } },
          );
        }
        return { records, has_more: false };
      }
      requests.push(params.team_name);
      if (requests.length === 1) {
        publishOwner('owner');
      } else {
        publishOwner(finalOwner);
        if (!finalOwner) useSessionStore.setState({ currentSession: null });
      }
      return {
        team_id: params.team_name,
        runtime_available: false,
        members_source: 'live', members: [{ member_id: `${params.team_name}-snapshot`, status: 'ready' }],
        tasks: [{ task_id: 'snapshot-task', title: params.team_name, status: 'pending' }],
      };
    });
    try {
      const state = await loadTeamHistoryPanelState('session');
      if (!finalOwner) {
        assert.equal(state.runtimeAvailable, undefined);
        assert.equal(state.rosterSnapshotSource, undefined);
        assert.deepEqual(state.members.map(member => member.member_id), ['session-writer']);
        assert.deepEqual(state.tasks.map(task => task.task_id), ['session-task']);
        assert.deepEqual(state.messages.map(message => message.id), ['session-message']);
      } else {
        assert.equal(state.organizationTeamStates.expert.tasks[0].title, 'expert title');
        if (finalOwner === 'owner') {
          assert.deepEqual(state.members.map(member => member.member_id), ['owner-snapshot']);
          assert.equal(state.tasks[0].title, 'owner');
        } else {
          assert.equal(state.rosterSnapshotSource, undefined);
          assert.equal(state.tasks[0].title, 'summary title');
        }
      }
      assert.deepEqual(requests, ['expert', 'owner']);
    } finally {
      useSessionStore.setState({ currentSession: saved });
      setTeamOrganizationUiEnabled(false);
    }
  });
}

test('expanded Team entry passes the selected Team task board into the real render callback', () => {
  const source = ts.createSourceFile('ToolPanel.tsx', readFileSync(
    new URL('../src/components/ToolPanel/index.tsx', import.meta.url), 'utf8',
  ), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  let callback;
  function visit(node) {
    if (ts.isJsxAttribute(node) && node.name.getText(source) === 'renderMiddleTabContent') {
      callback = node.initializer.expression.getText(source);
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.ok(callback);
  const tasks = [{ task_id: 'shared-task', title: 'Snapshot-only task title', status: 'completed' }];
  const bindings = {
    React, isTeam: true, TeamMembersPanel: () => null, teamMembers: [], teamTasks: tasks,
    teamConnectionPresentation: null, teamAreaSelectedMemberId: '', teamAreaActiveDetailTab: 'group',
    teamHistoryMessages: [], setTeamAreaSelectedMemberId: () => {}, setTeamAreaActiveDetailTab: () => {},
    onSendTeamMemberMessage: undefined,
  };
  const code = ts.transpileModule(`const render = ${callback};`, { compilerOptions: {
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None, jsx: ts.JsxEmit.React,
  } }).outputText;
  const render = new Function(...Object.keys(bindings), `${code}\nreturn render;`)(...Object.values(bindings));
  assert.equal(render().props.tasks, tasks);
});

test('organization activity matches composer lifecycles rather than persistent runtime state', async () => {
  const teams = [
    { team_id: 'owner', is_owner: true, state: 'running' },
    { team_id: 'expert', state: 'configured' },
    { team_id: 'summary', state: 'running' },
  ];
  await withOrganizationPanel(
    (method) => method === 'team.list' ? { teams, default_team_id: 'owner' }
      : method === 'org.snapshot' ? boundSnapshot : { agentGroups: [] },
    async ({ root }) => {
      await act(async () => {
        clearOrganizationRequests('session');
        useChatStore.getState().setProcessing('session', false);
        for (const team of ['expert', 'summary']) useChatStore.getState().removeRuntime(`session::${team}`);
        root.render(React.createElement(OrganizationTeamsList, { groups: [] }));
      });
      const busy = (team) => document.querySelector(
        `[data-testid="team-area-organization-team"][data-variant="${team}"]`,
      ).classList.contains('organization-team--running');
      const assertBusy = (expected) => assert.deepEqual(teams.map((team) => busy(team.team_id)), expected);
      try {
        assertBusy([false, false, false]);
        await act(async () => useChatStore.getState().setProcessing('session', true));
        assertBusy([true, false, false]);
        await act(async () => useChatStore.getState().setProcessing('session', false));
        assertBusy([false, false, false]);
        await act(async () => startExpertRequest('session::expert', 'direct', 'org_expert_direct'));
        assertBusy([false, true, false]);
        await act(async () => finishExpertRequest('session::expert', 'direct'));
        assertBusy([false, false, false]);
        await act(async () => {
          startExpertRequest('session::expert', 'background-a', 'org_expert_background');
          startExpertRequest('session::expert', 'background-b', 'org_expert_background');
        });
        assertBusy([true, true, false]);
        await act(async () => setOrganizationOwnerStopped('session', true));
        assertBusy([false, true, false]);
        await act(async () => setOrganizationOwnerStopped('session', false));
        assertBusy([true, true, false]);
        await act(async () => finishExpertRequest('session::expert', 'background-a'));
        assertBusy([true, true, false]);
        await act(async () => finishExpertRequest('session::expert', 'background-b'));
        assertBusy([false, false, false]);
        await act(async () => startExpertRequest('session::summary', 'summary', 'org_expert_background'));
        assertBusy([true, false, true]);
        await act(async () => finishExpertRequest('session::summary', 'summary'));
        assertBusy([false, false, false]);
      } finally {
        await act(async () => clearOrganizationRequests('session'));
      }
    },
  );
});

test('expert user-directed messages survive refresh in both chats with source identity', () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  const records = ['team.message.p2p', 'team.message'].map((type, index) => ({
    session_id: 'session', team_id: 'expert', role: 'assistant', mode: 'team',
    timestamp: 1700000000000 + index, event_type: 'team.message',
    event: { type, message_id: `user-directed-${index}`, from_member: 'team_leader', to_member: 'user',
      content: `Expert response ${index}`, timestamp: 1700000000000 + index },
  }));
  try {
    const state = parseOrganizationHistoryPanelRecords(records, 'session');
    assert.equal(state.messages.length, 2);
    assert.ok(state.messages.every((message) => message.sourceTeamId === 'expert' && !message.teamId));
    assert.equal(state.organizationTeamStates.expert.messages.length, 2);
    const restored = parseHistoryJsonFileToPreviewMessages(records, 'session');
    useChatStore.getState().replaceHistoryMessages('session', restored);
    const ownerMessages = useChatStore.getState().getRuntime('session').messages;
    assert.equal(ownerMessages.length, 2);
    assert.ok(ownerMessages.every((message) => message.sourceTeamId === 'expert'));
    const expertMessages = useChatStore.getState().getRuntime('session::expert').messages;
    assert.equal(expertMessages.length, 2);
    assert.ok(expertMessages.every((message) => message.content.includes('Expert response')));
  } finally { setTeamOrganizationUiEnabled(false); }
});

test('only structured user-facing Team messages are mirrored and source identities participate in deduplication', () => {
  const makeMessage = (teamId, type, to, from = 'team_leader') => ({
    id: 'same-id', role: 'system', teamId, timestamp: '2026-11-02T03:00:00Z',
    content: `team.event:${JSON.stringify({ event: { type, message_id: 'same-id', from_member: from,
      to_member: to, content: 'Same answer', timestamp: 1793588400000 } })}`,
  });
  const direct = makeMessage('expert', 'team.message.p2p', 'user');
  assert.equal(toOwnerTeamMessage(direct).sourceTeamId, 'expert');
  assert.ok(toOwnerTeamMessage(makeMessage('expert', 'team.message', undefined)));
  assert.equal(toOwnerTeamMessage(makeMessage('expert', 'team.message.p2p', 'reviewer')), null);
  assert.equal(toOwnerTeamMessage(makeMessage('expert', 'team.message.broadcast', undefined)), null);
  assert.equal(toOwnerTeamMessage({ ...direct, role: 'user' }), null);
  const first = toOwnerTeamMessage(direct);
  const second = toOwnerTeamMessage(makeMessage('summary', 'team.message.p2p', 'user'));
  assert.notEqual(first.id, second.id);
  assert.equal(mergeUniqueMessages([first, second, first]).length, 2);
});

test('live expert responses reach Owner once and history restore uses the same mirrored IDs', async () => {
  seed();
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const originals = { on: webClient.on, getState: webClient.getState, onStateChange: webClient.onStateChange };
  const callbacks = new Map();
  webClient.on = (event, callback) => { callbacks.set(event, callback); return () => callbacks.delete(event); };
  webClient.getState = () => 'disconnected';
  webClient.onStateChange = () => () => {};
  const chat = useChatStore.getState();
  chat.replaceHistoryMessages('session', []);
  for (const team of ['expert', 'summary']) chat.removeRuntime(`session::${team}`);
  useTeamSelectorStore.setState((state) => ({ runtimes: { ...state.runtimes,
    session: { ...state.runtimes.session, teams: [
      { team_id: 'owner', is_owner: true }, { team_id: 'expert' }, { team_id: 'summary' },
    ] },
  } }));
  const root = createRoot(document.getElementById('root'));
  function Probe() { useOrganizationEvents(); return null; }
  const records = ['expert', 'summary'].flatMap((team) => ['user', 'reviewer'].map((recipient, index) => ({
    session_id: 'session', team_id: team, mode: 'team', role: 'assistant', event_type: 'team.message',
    timestamp: 1700000000000 + index,
    event: { type: 'team.message.p2p', message_id: `${team}-${recipient}`, from_member: 'team_leader',
      to_member: recipient, content: `${team} to ${recipient}`, timestamp: 1700000000000 + index },
  })));
  try {
    await act(async () => { setTeamOrganizationUiEnabled(true); root.render(React.createElement(Probe)); });
    await act(async () => {
      for (const record of records) {
        callbacks.get('team.message')({ payload: record });
        callbacks.get('team.message')({ payload: record });
      }
    });
    const liveOwner = chat.getRuntime('session').messages;
    assert.equal(liveOwner.length, 2);
    assert.ok(liveOwner.every((message) => message.content.includes('to user')));
    assert.deepEqual(liveOwner.map((message) => message.sourceTeamId).sort(), ['expert', 'summary']);
    assert.equal(chat.getRuntime('session::expert').messages.length, 2);
    const history = parseOrganizationHistoryPanelRecords(records, 'session');
    assert.equal(mergeUniqueMessages([...history.messages, ...liveOwner]).length, 2);
    chat.replaceHistoryMessages('session', parseHistoryJsonFileToPreviewMessages(records, 'session'));
    assert.deepEqual(chat.getRuntime('session').messages.map((message) => message.id).sort(),
      liveOwner.map((message) => message.id).sort());
    // Paging older history must retain the same user-facing projection and deduplicate overlap.
    chat.prependMessages('session', parseHistoryJsonFileToPreviewMessages(records, 'session'));
    assert.equal(chat.getRuntime('session').messages.length, 2);
    assert.equal(chat.getRuntime('session::expert').messages.length, 2);
  } finally {
    await act(async () => root.unmount());
    setTeamOrganizationUiEnabled(false);
    Object.assign(webClient, originals);
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});

test('untagged Leader tool updates cannot inherit a teammate from a bare call id', () => {
  const rows = [{ member_id: 'worker', kind: 'tool_call', tool_call_id: 'shared', tool_request_id: 'child-request' }];
  assert.equal(resolveMemberToolOwner(rows, {}, 'shared'), undefined);
  assert.equal(resolveMemberToolOwner(rows, { request_id: 'leader-request' }, 'shared'), undefined);
  assert.equal(resolveMemberToolOwner(rows, { request_id: 'child-request' }, 'shared'), 'worker');
  assert.equal(resolveMemberToolOwner(rows, { role: 'teammate', member_name: 'worker' }, 'shared'), 'worker');
  assert.equal(resolveMemberToolOwner(rows, { role: 'leader', member_name: 'worker' }, 'shared'), undefined);
  assert.equal(resolveMemberToolOwner(rows, { rid: 'child-request' }, 'shared'), undefined);
  assert.equal(resolveMemberToolOwner(rows, { execution_id: 'child-request' }, 'shared'), undefined);
  assert.equal(resolveMemberToolOwner(rows, { role: 'teammate', member_name: 'worker', rid: 'child-request' }, 'shared'), 'worker');
});

test('batch restoration preserves live merge semantics for tools, finals and streaming identities', async () => {
  const { mergeRestoredExecutionEvents, upsertTeamMemberExecutionEvent } =
    await import('../node_modules/.cache/team-organization/organization.mjs');
  const history = Array.from({ length: 2000 }, (_, i) => ({
    id: `history-${i}`, member_id: `worker-${i % 2}`, kind: 'tool_call', tool_call_id: `call-${i}`,
    timestamp: 10000 - i, tool_reviewer: { reviewer_status: 'manual' },
  }));
  history.unshift({ id: 'final', member_id: 'worker', kind: 'final', timestamp: 100, content: 'finished' });
  const live = [
    { ...history[1], id: 'live-tool', timestamp: 20000, tool_reviewer: { final_reviewer_status: 'approved' } },
    { id: 'stream', member_id: 'worker', kind: 'final', timestamp: 110, content: 'finished', replayed: true },
    { id: 'stream', member_id: 'worker', kind: 'final', timestamp: 109, content: 'fin' },
  ];
  let expected = [];
  for (const event of [...history].reverse().concat([...live].reverse())) {
    expected = upsertTeamMemberExecutionEvent(expected, event, Number.MAX_SAFE_INTEGER);
  }
  assert.deepEqual(mergeRestoredExecutionEvents(history, live), expected);
});

test('team list rejects stale questions only in the session whose state changed', async () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  const original = webClient.request;
  const chat = useChatStore.getState();
  const responses = new Map();
  const sessions = ['first', 'second', 'stale'];
  try {
    webClient.request = (_, { session_id }) => new Promise(resolve => responses.set(session_id, resolve));
    const requests = sessions.map(id => useTeamSelectorStore.getState().fetchTeams(id));
    startExpertRequest('stale::expert', 'new-turn');
    for (const [index, id] of sessions.entries()) {
      responses.get(id)({
        teams: [{ team_id: 'expert', pending_question: { request_id: id, questions: [], source: 'ask_user_interrupt' } }],
        organization_requests: [{ team_id: 'expert', request_id: id, source: 'org_expert_background' }],
      });
      await requests[index];
    }
    for (const id of ['first', 'second']) {
      assert.equal(chat.getTeamRuntime(id, 'expert').pendingQuestions[0].request_id, id);
      assert.equal(isOrganizationProcessing(id), true);
    }
    assert.deepEqual(chat.getTeamRuntime('stale', 'expert').pendingQuestions, []);
    assert.equal(isOrganizationProcessing('stale'), false);
  } finally {
    webClient.request = original;
    for (const id of sessions) {
      clearOrganizationRequests(id);
      useTeamSelectorStore.getState().removeRuntime(id);
      chat.removeRuntime(id);
    }
    setTeamOrganizationUiEnabled(false);
  }
});

test('team list restores a remote permission prompt once with the original interrupt id', async () => {
  seed();
  setTeamOrganizationUiEnabled(true);
  const original = webClient.request;
  const chat = useChatStore.getState();
  const priorWindow = globalThis.window;
  globalThis.window = bootstrapDom.window;
  const edition = window.__JIUWENSWARM_EDITION__;
  try {
    window.__JIUWENSWARM_EDITION__ = 'enterprise';
    const pending_question = { request_id: 'remote-call', source: 'permission_interrupt', interrupt_id: 'pending',
      role: 'teammate', member_name: 'reviewer',
      approval_schema: 'skill', _evolution_meta: { id: 'change' }, 'x-skill-approval-card': { name: 'search' },
      duplex_job_id: 'job', swarmflow_meta: { run_id: 'run' },
      questions: [{ question: 'Allow?', options: [] }] };
    webClient.request = async () => ({ teams: [
      { team_id: 'owner', is_owner: true },
      { team_id: 'expert', pending_question },
      { team_id: 'other', pending_question: { ...pending_question, interrupt_id: 'other' } },
    ] });
    await useTeamSelectorStore.getState().fetchTeams('session');
    await useTeamSelectorStore.getState().fetchTeams('session');
    const prompts = chat.getTeamRuntime('session', 'expert').pendingQuestions.filter(q => q.request_id === 'remote-call');
    assert.deepEqual(prompts.map(q => q.interruptId), ['pending']);
    assert.equal(prompts[0].teamApprovalOwner, 'reviewer');
    assert.equal(prompts[0].approvalSchema, 'skill');
    assert.deepEqual(prompts[0].evolutionMeta, pending_question._evolution_meta);
    assert.deepEqual(prompts[0].skill_approval_card, pending_question['x-skill-approval-card']);
    assert.equal(prompts[0].duplexJobId, 'job');
    assert.deepEqual(prompts[0].swarmflowMeta, pending_question.swarmflow_meta);
    assert.equal(chat.getRuntime('session').pendingQuestions.some(q => q.request_id === 'remote-call'), false);
    chat.consumePendingQuestion('session::expert', prompts[0]);
    assert.equal(chat.getTeamRuntime('session', 'other').pendingQuestions[0].interruptId, 'other');
  } finally {
    window.__JIUWENSWARM_EDITION__ = edition;
    globalThis.window = priorWindow;
    chat.clearPendingQuestions('session::expert');
    chat.clearPendingQuestions('session::other');
    webClient.request = original;
    setTeamOrganizationUiEnabled(false);
  }
});
