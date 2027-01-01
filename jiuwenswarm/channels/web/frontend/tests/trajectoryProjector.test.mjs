import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

import {
  createTrajectoryV2Reducer,
  projectOtelTrajectory,
} from '../node_modules/.cache/trajectory-projector/projector.mjs';
import {
  GEN_AI_ATTRIBUTES,
  GEN_AI_SEMCONV_ATTRIBUTE_COUNT,
  GEN_AI_SEMCONV_REVISION,
} from '../node_modules/.cache/trajectory-projector/gen-ai-semconv.mjs';

test('generated GenAI semantic-convention attributes are complete and unique', () => {
  const attributes = Object.values(GEN_AI_ATTRIBUTES);
  assert.match(GEN_AI_SEMCONV_REVISION, /^[0-9a-f]{40}$/);
  assert.equal(attributes.length, GEN_AI_SEMCONV_ATTRIBUTE_COUNT);
  assert.equal(new Set(attributes).size, attributes.length);
  assert.ok(attributes.every(attribute => attribute.startsWith('gen_ai.')));
});

function fixtureUrl(name) {
  return new URL(`../src/features/trajectory/fixtures/${name}`, import.meta.url);
}

async function fixtureRecords(name) {
  return JSON.parse(await readFile(fixtureUrl(name), 'utf8'));
}

async function projectFixture(name) {
  return projectOtelTrajectory(await fixtureRecords(name));
}

function cellsOf(snapshot) {
  return snapshot.turns.flatMap(turn => (
    turn.groups.flatMap(group => group.cells)
  ));
}

function spansOf(records) {
  return records.flatMap(record => (
    record.resourceSpans.flatMap(resource => (
      resource.scopeSpans.flatMap(scope => scope.spans)
    ))
  ));
}

function setStringAttribute(span, key, value) {
  const current = span.attributes.find(attribute => attribute.key === key);
  if (current === undefined) {
    span.attributes.push({ key, value: { stringValue: value } });
    return;
  }
  current.value = { stringValue: value };
}

function setIntAttribute(span, key, value) {
  const current = span.attributes.find(attribute => attribute.key === key);
  if (current === undefined) {
    span.attributes.push({ key, value: { intValue: String(value) } });
    return;
  }
  current.value = { intValue: String(value) };
}

function structuredMessage(role, content) {
  return { role, parts: [{ type: 'text', content }] };
}

function promptAttachmentMessage(mode, content) {
  return {
    ...structuredMessage('system', content),
    openjiuwen: { kind: 'prompt_attachment_history', mode },
  };
}

function v2Attribute(key, value, integer = false) {
  return { key, value: integer ? { intValue: String(value) } : { stringValue: String(value) } };
}

test('agent-hint provider requests project in dispatch order without prompt duplication', () => {
  const body = {
    model: 'affinity-model',
    stream: false,
    agent_hint: {
      session_id: 'session-affinity',
      context_management: {
        manage_request: true,
        edits: [{ type: 'offload', target: 'messages' }],
      },
    },
  };
  const record = {
    resourceSpans: [{
      scopeSpans: [{
        spans: [{
          traceId: '12121212121212121212121212121212',
          spanId: '3434343434343434',
          name: 'agent_hint request',
          startTimeUnixNano: '1000000',
          endTimeUnixNano: '321000000',
          attributes: [
            v2Attribute('openjiuwen.trajectory.schema_version', '2'),
            v2Attribute('openjiuwen.trajectory.record.kind', 'model_request'),
            v2Attribute('gen_ai.conversation.id', 'session-affinity'),
            v2Attribute('openjiuwen.turn.number', 1, true),
            v2Attribute('openjiuwen.step.number', 2, true),
            v2Attribute('openjiuwen.model_request.dispatch_sequence', 41, true),
            { key: 'openjiuwen.model_request.management', value: { boolValue: true } },
            { key: 'openjiuwen.model_request.operation_status', value: { boolValue: true } },
            v2Attribute('openjiuwen.model_request.body', JSON.stringify(body)),
          ],
        }],
      }],
    }],
  };

  const snapshot = projectOtelTrajectory([record]);
  const cells = cellsOf(snapshot);

  assert.equal(snapshot.turns.length, 1);
  assert.equal(snapshot.turns[0].turn, null);
  assert.equal(snapshot.turns[0].groups[0].title, 'KVC Lifecycle');
  assert.equal(cells.length, 1);
  assert.equal(cells[0].kind, 'agent_hint');
  assert.equal(cells[0].text, 'Request #41 · Offload → Messages · Success · 320 ms');
  assert.equal(cells[0].agentHintManagement, true);
  assert.equal(cells[0].agentHintOperationStatus, true);
  assert.equal(cells[0].agentHintFailureReason, undefined);
  assert.deepEqual(JSON.parse(cells[0].inputDetail), body);
  assert.equal(cells[0].messageSource.dispatchSequence, 41);
});

test('failed KVC management requests expose only the compact outcome', () => {
  const body = {
    model: 'affinity-model',
    stream: false,
    agent_hint: {
      session_id: 'session-affinity',
      context_management: {
        manage_request: true,
        edits: [{ type: 'prefetch', target: 'session' }],
      },
    },
  };
  const record = {
    resourceSpans: [{
      scopeSpans: [{
        spans: [{
          traceId: '13131313131313131313131313131313',
          spanId: '3535353535353535',
          name: 'agent_hint request',
          startTimeUnixNano: '1000000000',
          endTimeUnixNano: '2250000000',
          status: { code: 2, message: 'cache not found' },
          attributes: [
            v2Attribute('openjiuwen.trajectory.schema_version', '2'),
            v2Attribute('openjiuwen.trajectory.record.kind', 'model_request'),
            v2Attribute('gen_ai.conversation.id', 'session-affinity'),
            v2Attribute('openjiuwen.model_request.dispatch_sequence', 42, true),
            { key: 'openjiuwen.model_request.management', value: { boolValue: true } },
            { key: 'openjiuwen.model_request.operation_status', value: { boolValue: false } },
            v2Attribute('openjiuwen.model_request.failure_reason', 'cache not found'),
            v2Attribute('openjiuwen.model_request.body', JSON.stringify(body)),
          ],
        }],
      }],
    }],
  };

  const cells = cellsOf(projectOtelTrajectory([record]));
  assert.equal(cells.length, 1);
  assert.equal(cells[0].text, 'Request #42 · Prefetch → Session · Failed · 1.25 s');
  assert.equal(cells[0].status, 'error');
  assert.equal(cells[0].agentHintOperationStatus, false);
  assert.equal(cells[0].agentHintFailureReason, 'cache not found');
});

function v2Record({
  eventId,
  eventKind = 'context.window.commit',
  payload,
  requestId = 'request-1',
  sequence,
  sequenceEpoch = 'epoch-1',
  inferenceId = `inference-${sequence}`,
  step = sequence,
  stepId,
  subjectId = 'main',
  time = sequence * 1_000_000,
  traceId = '99999999999999999999999999999999',
  turn = 1,
  turnId,
}) {
  return {
    resourceSpans: [{
      scopeSpans: [{
        spans: [{
          traceId,
          spanId: String(sequence).padStart(16, '0'),
          parentSpanId: eventKind === 'context.window.commit' ? inferenceId : undefined,
          name: eventKind,
          startTimeUnixNano: String(time),
          endTimeUnixNano: String(time + 1),
          attributes: [
            v2Attribute('openjiuwen.trajectory.schema_version', '2'),
            v2Attribute('openjiuwen.trajectory.event_id', eventId),
            v2Attribute('openjiuwen.trajectory.event_kind', eventKind),
            v2Attribute('openjiuwen.trajectory.subject_id', subjectId),
            v2Attribute('openjiuwen.trajectory.subject_sequence', sequence, true),
            v2Attribute('openjiuwen.trajectory.sequence_epoch', sequenceEpoch),
            v2Attribute('gen_ai.conversation.id', 'session-v2'),
            v2Attribute('openjiuwen.request.id', requestId),
            v2Attribute('openjiuwen.trajectory.recorded_at_unix_nano', time, true),
            v2Attribute('openjiuwen.turn.number', turn, true),
            v2Attribute('openjiuwen.step.number', step, true),
            ...(stepId === undefined
              ? []
              : [v2Attribute('openjiuwen.step.id', stepId)]),
            ...(turnId === undefined
              ? []
              : [v2Attribute('openjiuwen.turn.id', turnId)]),
            v2Attribute('openjiuwen.trajectory.payload', JSON.stringify(payload)),
            v2Attribute('langfuse.gen_ai.prompt.0.role', 'user'),
            v2Attribute('langfuse.gen_ai.prompt.0.content', 'must never become a v2 row'),
          ],
        }],
      }],
    }],
  };
}

function legacyInferenceRecord({
  output,
  requestNumber,
  spanId,
  startTimeUnixNano,
  stepId,
  stepNumber,
  toolCall,
}) {
  const traceId = 'abababababababababababababababab';
  const attributes = [
    v2Attribute('session.id', 'team-session'),
    v2Attribute('gen_ai.conversation.id', 'team-session'),
    v2Attribute('gen_ai.request.model', 'test-model'),
    v2Attribute('gen_ai.input.messages', JSON.stringify([
      structuredMessage('user', `input ${requestNumber}`),
    ])),
    v2Attribute('gen_ai.output.messages', JSON.stringify([{
      role: 'assistant',
      parts: [
        { type: 'text', content: output },
        ...(toolCall === undefined ? [] : [{ type: 'tool_call', ...toolCall }]),
      ],
    }])),
    v2Attribute('openjiuwen.execution.subject.id', 'team-leader'),
    v2Attribute('openjiuwen.execution.subject.kind', 'team_leader'),
    v2Attribute('openjiuwen.execution.subject.session_id', 'team-session'),
    v2Attribute('openjiuwen.execution.subject.request.number', requestNumber, true),
    v2Attribute('openjiuwen.request.number', requestNumber, true),
    v2Attribute('openjiuwen.request.purpose', 'assistant'),
    v2Attribute('openjiuwen.inference.id', spanId),
    v2Attribute('openjiuwen.turn.number', 1, true),
    v2Attribute('openjiuwen.step.number', stepNumber, true),
    v2Attribute('openjiuwen.step.id', stepId),
  ];
  return {
    resourceSpans: [{
      scopeSpans: [{
        spans: [{
          traceId,
          spanId,
          name: 'llm.call',
          startTimeUnixNano: String(startTimeUnixNano),
          endTimeUnixNano: String(startTimeUnixNano + 1000),
          attributes,
        }],
      }],
    }],
  };
}

function trajectoryLogEventRecord({ eventKind, eventId, payload, sequence, time }) {
  const traceId = 'abababababababababababababababab';
  return {
    resourceSpans: [{
      scopeSpans: [{
        spans: [{
          traceId,
          spanId: String(sequence + 100).padStart(16, '0'),
          name: `agent.team-leader.iteration.${sequence}`,
          startTimeUnixNano: String(time - 10),
          endTimeUnixNano: String(time + 10),
          attributes: [
            v2Attribute('session.id', 'team-session'),
            v2Attribute('openjiuwen.execution.subject.id', 'team-leader'),
            v2Attribute('openjiuwen.execution.subject.kind', 'team_leader'),
            v2Attribute('openjiuwen.turn.number', 1, true),
            v2Attribute('openjiuwen.step.number', sequence, true),
          ],
          events: [{
            name: eventKind,
            timeUnixNano: String(time),
            attributes: [
              v2Attribute('openjiuwen.trajectory.schema_version', '2'),
              v2Attribute('openjiuwen.trajectory.event_id', eventId),
              v2Attribute('openjiuwen.trajectory.event_kind', eventKind),
              v2Attribute('openjiuwen.trajectory.subject_id', 'team-leader'),
              v2Attribute('openjiuwen.trajectory.subject_sequence', sequence, true),
              v2Attribute('openjiuwen.trajectory.sequence_epoch', 'ask-user-epoch'),
              v2Attribute('gen_ai.conversation.id', 'team-session'),
              v2Attribute('openjiuwen.trajectory.recorded_at_unix_nano', time, true),
              v2Attribute('openjiuwen.trajectory.payload', JSON.stringify(payload)),
            ],
          }],
        }],
      }],
    }],
  };
}

function contextCommit(windowId, baseWindowId, messages, delta) {
  return {
    window_id: windowId,
    base_window_id: baseWindowId,
    complete: true,
    messages,
    delta: baseWindowId === null ? [] : delta,
    request_purpose: 'assistant',
    ...(baseWindowId === null ? {
      transition_kind: 'epoch_baseline',
      baseline_reason: 'runtime_epoch_start',
    } : {}),
  };
}

function contextMessage(messageId, role, content, origin) {
  const resolvedOrigin = origin ?? (role === 'user' ? 'external_user' : 'harness_internal');
  return {
    message_id: messageId,
    role,
    origin: resolvedOrigin,
    ...(resolvedOrigin === 'external_user' ? { source_kind: 'web' } : {}),
    content,
  };
}

function trajectoryPromptAttachmentMessage(messageId, content, state, mode = 'snapshot') {
  return {
    ...contextMessage(messageId, 'system', content, 'harness_internal'),
    metadata: {
      _openjiuwen_prompt_attachment_history: true,
      mode,
      session_id: 'session-v2',
      state,
      context_message_id: messageId,
    },
  };
}

function browserEphemeralContextMessage(messageId, slot, content) {
  const metadataKey = {
    working: 'browser_working_context',
    state: 'browser_state_context',
    progress: 'browser_state_progress_context',
  }[slot];
  return {
    ...contextMessage(messageId, 'user', content, 'harness_internal'),
    metadata: { [metadataKey]: true },
  };
}

test('Core forced-close child projects as error with its diagnostic reason', async () => {
  const snapshot = await projectFixture('core-contract-records.json');
  const forcedTool = cellsOf(snapshot).find(cell => (
    cell.kind === 'tool' && cell.callId === 'call-1'
  ));

  assert.ok(forcedTool, 'authoritative tool Span should remain visible');
  assert.equal(forcedTool.status, 'error');
  assert.equal(forcedTool.isError, true);
  assert.equal(forcedTool.result, 'trace_safety_flush');
});

test('MCP raw lifecycle span is folded into its authoritative tool by resource id', async () => {
  const records = await fixtureRecords('core-contract-records.json');
  const tools = spansOf(records).filter(span => span.name.startsWith('tool.'));
  const authoritative = tools.find(span => span.attributes.some(attribute => (
    attribute.key === 'openjiuwen.tool.authoritative' && attribute.value.boolValue === true
  )));
  const lifecycle = tools.find(span => span !== authoritative);
  assert.ok(authoritative && lifecycle);
  const resourceId = 'playwright.playwright-official.browser_navigate';
  setStringAttribute(authoritative, 'gen_ai.tool.type', 'extension');
  setStringAttribute(authoritative, 'openjiuwen.tool.protocol', 'mcp');
  setStringAttribute(authoritative, 'openjiuwen.tool.resource_id', resourceId);
  setStringAttribute(lifecycle, 'openjiuwen.tool.resource_id', resourceId);
  lifecycle.parentSpanId = authoritative.spanId;
  lifecycle.attributes = lifecycle.attributes.filter(attribute => (
    attribute.key !== 'gen_ai.tool.call.id'
  ));

  const projectedTools = cellsOf(projectOtelTrajectory(records)).filter(cell => (
    cell.kind === 'tool' || cell.kind === 'subtool'
  ));

  assert.equal(projectedTools.length, 1);
  assert.equal(projectedTools[0].kind, 'tool');
});

for (const [sameTrace, sameResource, expected] of [
  [false, true, ['tool', 'tool']],
  [false, false, ['tool', 'tool']],
  [true, false, ['tool', 'subtool']],
]) {
  test(`tool parent lookup: same trace=${sameTrace}, same resource=${sameResource}`, async () => {
    const records = await fixtureRecords('core-contract-records.json');
    const spans = spansOf(records);
    const parent = spans.find(span => span.name === 'tool.search');
    const lifecycle = spans.find(span => span.name === 'tool.search.callback');
    assert.ok(parent && lifecycle);
    setStringAttribute(parent, 'openjiuwen.tool.protocol', 'mcp');
    setStringAttribute(parent, 'openjiuwen.tool.resource_id', 'resource-search');
    setStringAttribute(lifecycle, 'gen_ai.tool.call.id', 'independent-call');
    setStringAttribute(lifecycle, 'openjiuwen.tool.resource_id', sameResource ? 'resource-search' : 'other-resource');
    if (!sameTrace) lifecycle.traceId = 'd'.repeat(32);
    lifecycle.parentSpanId = parent.spanId;

    const tools = cellsOf(projectOtelTrajectory(records)).filter(cell => (
      cell.kind === 'tool' || cell.kind === 'subtool'
    ));
    assert.deepEqual(tools.map(cell => cell.kind), expected);
  });
}

test('OTLP JSON numeric error status marks a failed tool cell', async () => {
  const records = await fixtureRecords('agent-loop-records.json');
  const tool = spansOf(records).find(span => span.attributes.some(attribute => (
    attribute.key === 'gen_ai.tool.call.id'
      && attribute.value.stringValue === 'call-loop-1'
  )));
  assert.ok(tool);
  tool.status = { code: 2, message: 'tool reported failure' };

  const snapshot = projectOtelTrajectory(records);
  const failedTool = cellsOf(snapshot).find(cell => cell.callId === 'call-loop-1');
  assert.ok(failedTool);
  assert.equal(failedTool.status, 'error');
  assert.equal(failedTool.isError, true);
  assert.equal(failedTool.result, 'tool reported failure');
});

test('ownerless ask_user result remains one routed TOOL while other ownerless tools stay isolated', async () => {
  const records = await fixtureRecords('core-contract-records.json');
  const toolRecord = records.find(record => spansOf([record]).some(span => (
    span.attributes.some(attribute => (
      attribute.key === 'openjiuwen.tool.authoritative'
        && attribute.value.boolValue === true
    ))
  )));
  assert.ok(toolRecord);
  const askUserRecord = structuredClone(toolRecord);
  const askUser = spansOf([askUserRecord])[0];
  assert.ok(askUser);
  const rootRecord = records.find(record => spansOf([record]).some(span => (
    span.spanId === askUser.parentSpanId
  )));
  assert.ok(rootRecord);
  const routedRootRecord = structuredClone(rootRecord);
  const routedRoot = spansOf([routedRootRecord])[0];
  assert.ok(routedRoot);
  askUser.name = 'tool.ask_user';
  setStringAttribute(askUser, 'gen_ai.tool.name', 'ask_user');
  setStringAttribute(askUser, 'gen_ai.tool.call.id', 'call-ask-user');
  setStringAttribute(askUser, 'gen_ai.tool.call.arguments', '{"questions":["Keep local?"]}');
  setStringAttribute(askUser, 'gen_ai.tool.call.result', 'Keep local');
  setStringAttribute(askUser, 'session.id', 'session-ask-user');
  setStringAttribute(askUser, 'gen_ai.conversation.id', 'session-ask-user');
  setStringAttribute(askUser, 'openjiuwen.execution.subject.id', 'main');
  setStringAttribute(askUser, 'openjiuwen.execution.subject.kind', 'main_agent');
  setStringAttribute(askUser, 'openjiuwen.execution.subject.session_id', 'session-ask-user');
  setStringAttribute(askUser, 'openjiuwen.request.id', 'resume-request');
  const turn = askUser.attributes.find(attribute => attribute.key === 'openjiuwen.turn.number');
  assert.ok(turn);
  askUser.attributes = askUser.attributes.filter(attribute => attribute !== turn);
  setStringAttribute(routedRoot, 'session.id', 'session-ask-user');
  setStringAttribute(routedRoot, 'gen_ai.conversation.id', 'session-ask-user');
  setStringAttribute(routedRoot, 'openjiuwen.execution.subject.id', 'main');
  setStringAttribute(routedRoot, 'openjiuwen.execution.subject.kind', 'main_agent');
  setStringAttribute(routedRoot, 'openjiuwen.execution.subject.session_id', 'session-ask-user');

  const askUserCells = cellsOf(projectOtelTrajectory([routedRootRecord, askUserRecord]));
  assert.equal(askUserCells.length, 1);
  assert.equal(askUserCells[0].kind, 'tool');
  assert.match(askUserCells[0].text, /^ask_user/);
  assert.equal(askUserCells[0].callId, 'call-ask-user');
  assert.match(askUserCells[0].inputDetail, /Keep local/);
  // The span records what the invocation returned. No request recorded the
  // tool message the model read, so the call has only its raw result.
  assert.match(askUserCells[0].rawOutputDetail, /Keep local/);
  assert.equal(askUserCells[0].outputDetail, undefined);
  assert.equal(askUserCells[0].requestRecordId, undefined);
  assert.equal(askUserCells[0].requestless, true);

  assert.equal(cellsOf(projectOtelTrajectory([askUserRecord])).length, 0);
  // Received records are immutable, so a changed tool is a new record.
  const bashRecord = structuredClone(askUserRecord);
  const bash = spansOf([bashRecord])[0];
  setStringAttribute(bash, 'gen_ai.tool.name', 'bash');
  bash.name = 'tool.bash';
  assert.equal(cellsOf(projectOtelTrajectory([routedRootRecord, bashRecord])).length, 0);
});

test('system and external user lead pre-model tools while generated context follows them', async () => {
  const records = await fixtureRecords('core-contract-records.json');
  const rootRecord = structuredClone(records.find(record => spansOf([record]).some(span => (
    span.attributes.some(attribute => (
      attribute.key === 'openjiuwen.trace.root' && attribute.value.boolValue === true
    ))
  ))));
  const toolRecord = structuredClone(records.find(record => spansOf([record]).some(span => (
    span.attributes.some(attribute => (
      attribute.key === 'openjiuwen.tool.authoritative'
        && attribute.value.boolValue === true
    ))
  ))));
  const llmRecord = structuredClone(records.find(record => spansOf([record]).some(span => (
    span.name === 'llm.call'
  ))));
  assert.ok(rootRecord && toolRecord && llmRecord);
  const root = spansOf([rootRecord])[0];
  const tool = spansOf([toolRecord])[0];
  const llm = spansOf([llmRecord])[0];
  assert.ok(root && tool && llm);
  root.startTimeUnixNano = '1000000';
  root.endTimeUnixNano = '9000000';
  tool.startTimeUnixNano = '2000000';
  tool.endTimeUnixNano = '2500000';
  llm.startTimeUnixNano = '3000000';
  llm.endTimeUnixNano = '5000000';
  tool.name = 'tool.ask_user';
  tool.parentSpanId = root.spanId;
  setStringAttribute(tool, 'gen_ai.tool.name', 'ask_user');
  setStringAttribute(tool, 'gen_ai.tool.call.id', 'call-pre-model');
  setStringAttribute(tool, 'gen_ai.tool.call.arguments', '{"question":"Continue?"}');
  setStringAttribute(tool, 'gen_ai.tool.call.result', 'Continue');
  for (const span of [root, tool, llm]) {
    setStringAttribute(span, 'session.id', 'session-pre-model');
    setStringAttribute(span, 'gen_ai.conversation.id', 'session-pre-model');
    setStringAttribute(span, 'openjiuwen.execution.subject.id', 'main');
    setStringAttribute(span, 'openjiuwen.execution.subject.kind', 'main_agent');
    setStringAttribute(span, 'openjiuwen.execution.subject.session_id', 'session-pre-model');
    setStringAttribute(span, 'openjiuwen.request.id', 'request-pre-model');
  }
  setStringAttribute(llm, 'openjiuwen.inference.id', llm.spanId);
  const inferenceId = llm.attributes.find(attribute => (
    attribute.key === 'openjiuwen.inference.id'
  ))?.value.stringValue;
  assert.ok(inferenceId);
  const system = contextMessage(
    'pre-model-system',
    'system',
    'system must lead the trajectory',
    'harness_internal',
  );
  const user = contextMessage('pre-model-user', 'user', 'current request');
  user.source_kind = 'query';
  const preparedContext = browserEphemeralContextMessage(
    'pre-model-state',
    'state',
    'prepared browser state',
  );
  const baseline = v2Record({
    eventId: 'event-pre-model-baseline',
    requestId: 'request-pre-model',
    sequence: 1,
    subjectId: 'main',
    time: 4_000_000,
    traceId: root.traceId,
    inferenceId,
    payload: contextCommit('window-pre-model', null, [system, user, preparedContext], []),
  });

  const snapshot = projectOtelTrajectory([rootRecord, toolRecord, llmRecord, baseline]);
  const cells = cellsOf(snapshot);

  assert.equal(snapshot.requests.length, 1);
  assert.equal(cells[0].kind, 'system');
  const setupTool = cells.find(cell => cell.kind === 'tool');
  assert.ok(setupTool);
  assert.equal(setupTool.requestless, true);
  assert.ok(cells.findIndex(cell => cell.text === 'current request') < cells.indexOf(setupTool));
  assert.ok(cells.findIndex(cell => cell.text === 'prepared browser state') > cells.indexOf(setupTool));
});

test('standard and OpenJiuwen fields populate the request inspector', async () => {
  const records = await fixtureRecords('core-contract-records.json');
  const inference = spansOf(records).find(span => span.name === 'llm.call');
  assert.ok(inference);
  const snapshot = projectOtelTrajectory(records);
  const request = snapshot.requests?.[0];
  const assistant = cellsOf(snapshot).find(cell => cell.kind === 'message');

  assert.ok(request, 'Core generation should produce a request inspector row');
  assert.equal(request.provider, 'openai');
  assert.equal(request.requestConfig?.temperature, 0);
  assert.equal(request.requestConfig?.maxTokens, 0);
  assert.equal(request.recordedFacts?.correlation?.sessionId, 'core-session');
  assert.deepEqual(request.recordedFacts?.response?.finishReasons, ['tool_calls']);
  assert.equal(request.usage?.input, 0);
  assert.equal(request.usage?.cacheRead, 3);
  assert.equal(request.usage?.cacheWrite, 2);
  assert.equal(request.usage?.output, 7);
  assert.equal(request.usage?.total, 7);
  assert.equal(assistant?.text, 'Core answer');
});

test('unknown request model falls back to the recorded response model', async () => {
  const records = await fixtureRecords('core-contract-records.json');
  const inference = spansOf(records).find(span => span.name === 'llm.call');
  assert.ok(inference);
  setStringAttribute(inference, 'gen_ai.request.model', 'unknown');
  setStringAttribute(inference, 'gen_ai.response.model', 'openai/Qwen3.7-Plus');

  const snapshot = projectOtelTrajectory(records);
  const request = snapshot.requests?.[0];

  assert.ok(request);
  assert.equal(request.model, 'openai/Qwen3.7-Plus');
  assert.equal(request.requestConfig?.model, 'openai/Qwen3.7-Plus');
});

test('schema-v2 context events preserve occurrence identity and never read Langfuse fields', () => {
  const first = contextMessage('message-a', 'user', 'same content');
  const second = contextMessage('message-b', 'user', 'same content');
  const record = v2Record({
    eventId: 'event-1',
    sequence: 1,
    payload: contextCommit('window-1', null, [first, second], [
      { op: 'insert', message_id: first.message_id, index: 0, message: first },
      { op: 'insert', message_id: second.message_id, index: 1, message: second },
    ]),
  });

  const cells = cellsOf(projectOtelTrajectory([record, record]));
  assert.deepEqual(cells.map(cell => cell.text), ['same content', 'same content']);
  assert.ok(cells.every(cell => cell.messageSource.kind === 'trajectory_context_delta'));
  assert.ok(cells.every(cell => !cell.text.includes('must never')));
});

test('schema-v2 user rows require the explicit Core external-user origin', () => {
  const external = contextMessage('external-user', 'user', 'same content');
  const internal = contextMessage(
    'internal-user',
    'user',
    'same content',
    'harness_internal',
  );
  const valid = v2Record({
    eventId: 'event-message-origins',
    sequence: 1,
    payload: contextCommit('window-message-origins', null, [external, internal], [
      { op: 'insert', message_id: external.message_id, index: 0, message: external },
      { op: 'insert', message_id: internal.message_id, index: 1, message: internal },
    ]),
  });
  const missingOriginMessage = { message_id: 'missing-origin', role: 'user', content: 'raw user' };
  const invalid = v2Record({
    eventId: 'event-missing-origin',
    sequence: 2,
    payload: contextCommit('window-missing-origin', 'window-message-origins', [
      external,
      internal,
      missingOriginMessage,
    ], [{
      op: 'insert',
      message_id: missingOriginMessage.message_id,
      index: 2,
      message: missingOriginMessage,
    }]),
  });

  const snapshot = projectOtelTrajectory([valid, invalid]);
  const cells = cellsOf(snapshot);

  assert.deepEqual(cells.map(cell => cell.kind), ['user', 'context']);
  assert.deepEqual(cells.map(cell => cell.messageSource.origin), [
    'external_user',
    'harness_internal',
  ]);
  assert.ok(snapshot.diagnostics.some(diagnostic => (
    diagnostic.code === 'v2.invalid_context_commit'
      && diagnostic.eventId === 'event-missing-origin'
  )));
});

test('schema-v2 system rows bind their own message and the complete prompt snapshot', () => {
  const stable = contextMessage('system-stable', 'system', 'stable instructions');
  const dynamic = contextMessage('system-dynamic', 'system', 'dynamic runtime context');
  const user = contextMessage('user-message', 'user', 'hello');
  const record = v2Record({
    eventId: 'event-system-detail',
    sequence: 1,
    payload: contextCommit('window-system-detail', null, [stable, dynamic, user], [
      { op: 'insert', message_id: stable.message_id, index: 0, message: stable },
      { op: 'insert', message_id: dynamic.message_id, index: 1, message: dynamic },
      { op: 'insert', message_id: user.message_id, index: 2, message: user },
    ]),
  });

  const systemCells = cellsOf(projectOtelTrajectory([record]))
    .filter(cell => cell.kind === 'system');
  assert.deepEqual(systemCells.map(cell => cell.text), [
    'stable instructions',
    'dynamic runtime context',
  ]);
  assert.deepEqual(systemCells.map(cell => cell.promptSystemMessageIndex), [0, 1]);
  assert.ok(systemCells.every(cell => (
    cell.promptDetail?.system === 'stable instructions\n\ndynamic runtime context'
  )));
  assert.deepEqual(systemCells[0].promptDetail?.systemMessages, [
    { index: 0, content: 'stable instructions' },
    { index: 1, content: 'dynamic runtime context' },
  ]);
});

test('schema-v2 removed system rows retain their message-detail binding', () => {
  const system = contextMessage('system-removal', 'system', 'instructions being removed');
  const initial = v2Record({
    eventId: 'event-system-before-removal',
    sequence: 1,
    payload: contextCommit('window-before-removal', null, [system], [
      { op: 'insert', message_id: system.message_id, index: 0, message: system },
    ]),
  });
  const removed = v2Record({
    eventId: 'event-system-removal',
    sequence: 2,
    payload: contextCommit('window-after-removal', 'window-before-removal', [], [
      { op: 'remove', message_id: system.message_id, from_index: 0 },
    ]),
  });

  const removalCell = cellsOf(projectOtelTrajectory([initial, removed]))
    .find(cell => cell.recordId?.includes('event-system-removal'));
  assert.equal(removalCell?.kind, 'system');
  assert.equal(removalCell?.text, 'instructions being removed');
  assert.equal(removalCell?.promptSystemMessageIndex, 0);
  assert.equal(removalCell?.promptDetail?.system, '');
  assert.equal(removalCell?.previousPromptDetail?.system, 'instructions being removed');
});

test('schema-v2 system updates retain the previous prompt for diff rendering', () => {
  const before = contextMessage('system-update', 'system', 'runtime mode: agent');
  const after = contextMessage('system-update', 'system', 'runtime mode: smart agent');
  const initial = v2Record({
    eventId: 'event-system-before-update',
    sequence: 1,
    payload: contextCommit('window-before-update', null, [before], [
      { op: 'insert', message_id: before.message_id, index: 0, message: before },
    ]),
  });
  const replaced = v2Record({
    eventId: 'event-system-update',
    sequence: 2,
    payload: contextCommit('window-after-update', 'window-before-update', [after], [
      { op: 'replace', message_id: after.message_id, index: 0, message: after },
    ]),
  });

  const updateCell = cellsOf(projectOtelTrajectory([initial, replaced]))
    .find(cell => cell.recordId?.includes('event-system-update'));
  assert.equal(updateCell?.kind, 'system');
  assert.equal(updateCell?.text, 'runtime mode: smart agent');
  assert.equal(updateCell?.previousPromptDetail?.system, 'runtime mode: agent');
  assert.equal(updateCell?.promptDetail?.system, 'runtime mode: smart agent');
});

test('schema-v2 prompt attachment deltas update one Full Prompt slot', () => {
  const stable = contextMessage('system-stable', 'system', 'stable instructions');
  const before = {
    ...contextMessage('dynamic-snapshot', 'system', 'runtime mode: agent'),
    metadata: {
      _openjiuwen_prompt_attachment_history: true,
      mode: 'snapshot',
    },
  };
  const after = {
    ...contextMessage('dynamic-delta', 'system', 'runtime mode: smart agent'),
    metadata: {
      _openjiuwen_prompt_attachment_history: true,
      mode: 'delta',
    },
  };
  const updated = v2Record({
    eventId: 'event-dynamic-update',
    sequence: 1,
    payload: contextCommit('window-dynamic-update', null, [stable, before, after], [
      { op: 'insert', message_id: stable.message_id, index: 0, message: stable },
      { op: 'insert', message_id: before.message_id, index: 1, message: before },
      { op: 'insert', message_id: after.message_id, index: 2, message: after },
    ]),
  });

  const systemCells = cellsOf(projectOtelTrajectory([updated]))
    .filter(cell => cell.kind === 'system');
  assert.deepEqual(systemCells.map(cell => cell.text), [
    'stable instructions',
    'runtime mode: agent',
    'runtime mode: smart agent',
  ]);
  const updateCell = systemCells[2];
  assert.equal(updateCell.promptSystemMessageIndex, 1);
  assert.deepEqual(updateCell.previousPromptDetail?.systemMessages, [
    { index: 0, content: 'stable instructions' },
    { index: 1, content: 'runtime mode: agent' },
  ]);
  assert.deepEqual(updateCell.promptDetail?.systemMessages, [
    { index: 0, content: 'stable instructions' },
    { index: 1, content: 'runtime mode: smart agent' },
  ]);
  assert.equal(
    updateCell.promptDetail?.system,
    'stable instructions\n\nruntime mode: smart agent',
  );
});

test('browser ephemeral context replacement does not replay removed or unchanged slots', () => {
  const system = contextMessage(
    'browser-system',
    'system',
    'browser agent prompt',
    'harness_internal',
  );
  const query = contextMessage('browser-query', 'user', 'research stocks');
  const workingA = browserEphemeralContextMessage('working-a', 'working', 'working memory');
  const stateA = browserEphemeralContextMessage('state-a', 'state', 'state: about:blank');
  const progressA = browserEphemeralContextMessage('progress-a', 'progress', 'progress: initial');
  const baselineMessages = [system, query, workingA, stateA, progressA];
  const baseline = v2Record({
    eventId: 'event-browser-baseline',
    sequence: 1,
    payload: contextCommit('window-browser-a', null, baselineMessages, []),
  });
  const workingB = browserEphemeralContextMessage('working-b', 'working', 'working memory');
  const stateB = browserEphemeralContextMessage('state-b', 'state', 'state: finance page');
  const progressB = browserEphemeralContextMessage('progress-b', 'progress', 'progress: changed');
  const nextMessages = [system, query, workingB, stateB, progressB];
  const next = v2Record({
    eventId: 'event-browser-next',
    sequence: 2,
    payload: contextCommit('window-browser-b', 'window-browser-a', nextMessages, [
      { op: 'remove', message_id: workingA.message_id, index: 2 },
      { op: 'remove', message_id: stateA.message_id, index: 3 },
      { op: 'remove', message_id: progressA.message_id, index: 4 },
      { op: 'insert', message_id: workingB.message_id, index: 2, message: workingB },
      { op: 'insert', message_id: stateB.message_id, index: 3, message: stateB },
      { op: 'insert', message_id: progressB.message_id, index: 4, message: progressB },
    ]),
  });
  const assistant = contextMessage(
    'browser-assistant',
    'assistant',
    'continue browsing',
    'harness_internal',
  );
  const stateC = browserEphemeralContextMessage('state-b', 'state', 'state: losers page');
  const stableMessages = [system, query, assistant, workingB, stateC, progressB];
  const stable = v2Record({
    eventId: 'event-browser-stable-id',
    sequence: 3,
    payload: contextCommit('window-browser-c', 'window-browser-b', stableMessages, [
      { op: 'insert', message_id: assistant.message_id, index: 2, message: assistant },
      { op: 'move', message_id: workingB.message_id, from_index: 2, index: 3 },
      { op: 'move', message_id: stateB.message_id, from_index: 3, index: 4 },
      { op: 'replace', message_id: stateB.message_id, index: 4, message: stateC },
      { op: 'move', message_id: progressB.message_id, from_index: 4, index: 5 },
    ]),
  });

  const contexts = cellsOf(projectOtelTrajectory([baseline, next, stable])).filter(cell => (
    cell.kind === 'context'
  ));

  assert.deepEqual(contexts.map(cell => cell.text), [
    'working memory',
    'state: about:blank',
    'progress: initial',
    'state: finance page',
    'progress: changed',
    'state: losers page',
  ]);
  assert.deepEqual(contexts.slice(-3).map(cell => cell.messageSource.operation), [
    'replace',
    'replace',
    'replace',
  ]);
  assert.deepEqual(contexts.slice(-3).map(cell => cell.previousInputDetail), [
    'state: about:blank',
    'progress: initial',
    'state: finance page',
  ]);
});

test('schema-v2 compaction stays at its event position without replaying removed users', () => {
  const requestId = 'request-compaction-real-shape';
  const turnId = 'turn-compaction-real-shape';
  const stepId = 'step-compaction-real-shape';
  const original = contextMessage('message-original-user', 'user', 'research the bash tool');
  const transient = contextMessage(
    'message-compaction-request',
    'user',
    '## NON-NEGOTIABLE OUTPUT RULES',
    'harness_internal',
  );
  const memory = contextMessage(
    'message-compacted-memory',
    'user',
    '<memory_block_current>compressed work</memory_block_current>',
    'harness_internal',
  );
  const recovered = contextMessage(
    'message-recovered-context',
    'user',
    '<recovered_context>restored state</recovered_context>',
    'harness_internal',
  );
  const before = v2Record({
    eventId: 'event-before-compaction',
    requestId,
    sequence: 1,
    step: 33,
    stepId,
    turnId,
    payload: {
      ...contextCommit('window-before-compaction', null, [original, transient], [
        { op: 'insert', message_id: original.message_id, index: 0, message: original },
        { op: 'insert', message_id: transient.message_id, index: 1, message: transient },
      ]),
      request_purpose: 'compaction',
    },
  });
  const compacted = v2Record({
    eventId: 'event-compaction-completed',
    eventKind: 'compaction.completed',
    requestId,
    sequence: 2,
    step: 33,
    stepId,
    turnId,
    payload: {
      type: 'context.compression_state',
      operation_id: 'operation-compaction-1',
      status: 'completed',
      phase: 'get_context_window',
      processor: 'CurrentRoundCompressor',
      model: 'openai/Deepseek-V4-Flash-0731',
      before: { messages: 101, tokens: 134929, context_percent: 67 },
      after: { messages: 8, tokens: 10326, context_percent: 5 },
      saved: { messages: 93, tokens: 124603, percent: 92.3 },
      duration_ms: 123645,
      model_requests: [{ request_id: 'physical-compaction-request', inference_id: 'inference-2' }],
      summary: 'Compressed 101 -> 8 messages',
      compact_summary: '# Compacted context\n\n- preserved the complete research result',
    },
  });
  const output = v2Record({
    eventId: 'event-after-compaction',
    requestId,
    sequence: 3,
    step: 33,
    stepId,
    turnId,
    payload: {
      ...contextCommit(
        'window-after-compaction',
        'window-before-compaction',
        [original, memory, recovered],
        [
          { op: 'remove', message_id: transient.message_id, from_index: 1 },
          { op: 'insert', message_id: memory.message_id, index: 1, message: memory },
          { op: 'insert', message_id: recovered.message_id, index: 2, message: recovered },
        ],
      ),
      transition_kind: 'compaction',
      caused_by_operation_id: 'operation-compaction-1',
      input_window_id: 'window-before-compaction',
      output_window_id: 'window-after-compaction',
    },
  });

  const snapshot = projectOtelTrajectory([output, compacted, before]);
  const cells = cellsOf(snapshot);

  assert.equal(snapshot.turns.length, 1);
  assert.deepEqual(cells.map(cell => cell.kind), [
    'user', 'context', 'compacted', 'context', 'context',
  ]);
  assert.deepEqual(cells.map(cell => cell.text), [
    'research the bash tool',
    '## NON-NEGOTIABLE OUTPUT RULES',
    'Compressed 101 -> 8 messages',
    '<memory_block_current>compressed work</memory_block_current>',
    '<recovered_context>restored state</recovered_context>',
  ]);
  assert.deepEqual(cells.map(cell => cell.behaviorOrder), [
    1 + 1 / 3,
    1 + 2 / 3,
    2,
    3.5,
    3.75,
  ]);
  assert.equal(cells[2].messageSource.operationId, 'operation-compaction-1');
  assert.equal(cells[2].outputDetail, '# Compacted context\n\n- preserved the complete research result');
  assert.deepEqual(cells[2].compactionDetail.before, {
    messages: 101,
    tokens: 134929,
    context_percent: 67,
  });
  assert.deepEqual(cells[2].compactionDetail.saved, {
    messages: 93,
    tokens: 124603,
    percent: 92.3,
  });
  assert.equal(cells[2].compactionDetail.duration_ms, 123645);
  assert.equal(cells[2].compactionDetail.processor, 'CurrentRoundCompressor');
  assert.equal(cells[2].compactionDetail.model, 'openai/Deepseek-V4-Flash-0731');
});

test('schema-v2 context moves do not replay unchanged timeline rows', () => {
  const system = contextMessage(
    'message-moved-system',
    'system',
    'stable system instructions',
    'harness_internal',
  );
  const query = contextMessage('message-moved-user', 'user', 'current user request');
  const memory = contextMessage(
    'message-moved-context',
    'user',
    '<memory_block_dialogue>retained history</memory_block_dialogue>',
    'harness_internal',
  );
  const baseline = v2Record({
    eventId: 'event-before-context-moves',
    sequence: 1,
    payload: contextCommit('window-before-context-moves', null, [system, query, memory], []),
  });
  const reordered = v2Record({
    eventId: 'event-after-context-moves',
    sequence: 2,
    payload: contextCommit(
      'window-after-context-moves',
      'window-before-context-moves',
      [query, system, memory],
      [
        { op: 'move', message_id: system.message_id, from_index: 0, index: 2 },
        { op: 'move', message_id: query.message_id, from_index: 0, index: 1 },
        { op: 'move', message_id: memory.message_id, from_index: 0, index: 2 },
      ],
    ),
  });

  const cells = cellsOf(projectOtelTrajectory([reordered, baseline]));

  assert.deepEqual(cells.map(cell => cell.text), [
    'stable system instructions',
    'current user request',
    '<memory_block_dialogue>retained history</memory_block_dialogue>',
  ]);
  assert.ok(cells.every(cell => cell.messageSource.operation !== 'move'));
});

test('schema-v2 compaction never guesses missing or conflicting output correlation', () => {
  const build = (correlation) => {
    const retained = contextMessage('retained-user', 'user', 'retained user');
    const removed = contextMessage('removed-user', 'user', 'removed user');
    const before = v2Record({
      eventId: `before-${correlation.case}`,
      requestId: 'request-correlation',
      sequence: 1,
      step: 8,
      stepId: 'step-correlation',
      turnId: 'turn-correlation',
      payload: contextCommit('window-input', null, [retained, removed], [
        { op: 'insert', message_id: retained.message_id, index: 0, message: retained },
        { op: 'insert', message_id: removed.message_id, index: 1, message: removed },
      ]),
    });
    const compacted = v2Record({
      eventId: `compacted-${correlation.case}`,
      eventKind: 'compaction.completed',
      requestId: 'request-correlation',
      sequence: 2,
      step: 8,
      stepId: 'step-correlation',
      turnId: 'turn-correlation',
      payload: {
        operation_id: 'operation-correlation',
        input_window_id: 'window-input',
        output_window_id: 'window-output',
        summary: 'compacted',
        compact_summary: 'complete compacted output',
        model_requests: [{ request_id: 'physical-correlation-request', inference_id: 'inference-2' }],
      },
    });
    const output = v2Record({
      eventId: `output-${correlation.case}`,
      requestId: 'request-correlation',
      sequence: 3,
      step: 8,
      stepId: 'step-correlation',
      turnId: 'turn-correlation',
      payload: {
        ...contextCommit('window-output', 'window-input', [retained], [
          { op: 'remove', message_id: removed.message_id, from_index: 1 },
        ]),
        ...correlation.fields,
      },
    });
    return projectOtelTrajectory([output, compacted, before]);
  };

  const missing = build({ case: 'missing', fields: {} });
  assert.equal(cellsOf(missing).filter(cell => cell.text === 'removed user').length, 2);
  assert.ok(missing.diagnostics.some(diagnostic => (
    diagnostic.code === 'v2.missing_compaction_output_correlation'
  )));

  const incomplete = build({
    case: 'incomplete',
    fields: {
      transition_kind: 'compaction',
      caused_by_operation_id: 'operation-correlation',
    },
  });
  assert.equal(cellsOf(incomplete).filter(cell => cell.text === 'removed user').length, 2);
  assert.ok(incomplete.diagnostics.some(diagnostic => (
    diagnostic.code === 'v2.invalid_compaction_correlation'
  )));

  const conflicting = build({
    case: 'conflicting',
    fields: {
      transition_kind: 'compaction',
      caused_by_operation_id: 'operation-correlation',
      input_window_id: 'wrong-window',
      output_window_id: 'window-output',
    },
  });
  assert.equal(cellsOf(conflicting).filter(cell => cell.text === 'removed user').length, 2);
  assert.ok(conflicting.diagnostics.some(diagnostic => (
    diagnostic.code === 'v2.invalid_compaction_correlation'
  )));
});

test('epoch baseline preserves independent compaction correlation', () => {
  const compacted = v2Record({
    eventId: 'event-baseline-compaction',
    eventKind: 'compaction.completed',
    sequence: 1,
    payload: {
      operation_id: 'operation-baseline-compaction',
      model_requests: [{ request_id: 'physical-compaction', inference_id: 'inference-1' }],
      summary: 'Compacted before restart baseline',
      compact_summary: 'Compacted result',
    },
  });
  const memory = contextMessage(
    'baseline-memory',
    'user',
    '<memory_block_current>restored</memory_block_current>',
    'harness_internal',
  );
  const baseline = v2Record({
    eventId: 'event-correlated-baseline',
    sequence: 2,
    payload: {
      ...contextCommit('window-correlated-baseline', null, [memory], []),
      correlation_kind: 'compaction',
      caused_by_operation_id: 'operation-baseline-compaction',
      input_window_id: null,
      output_window_id: 'window-correlated-baseline',
    },
  });

  const snapshot = projectOtelTrajectory([baseline, compacted]);

  assert.ok(cellsOf(snapshot).some(cell => (
    cell.kind === 'compacted' && cell.text === 'Compacted before restart baseline'
  )));
  assert.ok(!(snapshot.diagnostics ?? []).some(diagnostic => (
    diagnostic.code === 'v2.invalid_compaction_correlation'
  )));
});

test('model-free compaction remains visible without a physical model request', () => {
  const compacted = v2Record({
    eventId: 'event-model-free-compaction',
    eventKind: 'compaction.completed',
    sequence: 1,
    payload: {
      operation_id: 'operation-model-free',
      status: 'completed',
      processor: 'ToolResultWindowProcessor',
      model: '',
      model_requests: [],
      summary: 'Compressed 8 -> 8 messages, saved 5.9k tokens',
      compact_summary: '',
    },
  });

  const snapshot = projectOtelTrajectory([compacted]);
  const cells = cellsOf(snapshot);

  assert.equal(cells.length, 1);
  assert.equal(cells[0].kind, 'compacted');
  assert.equal(cells[0].messageSource.modelFree, true);
  assert.equal(cells[0].requestRecordId, undefined);
  assert.equal(cells[0].requestless, true);
  assert.ok(!(snapshot.diagnostics ?? []).some(diagnostic => (
    diagnostic.code === 'v2.missing_physical_request'
      || diagnostic.code === 'v2.missing_compaction_output_correlation'
  )));
});

test('a compaction window shows its new context at the next request that reads it', () => {
  // A compaction commits the window it produced: the commit hangs off the
  // live agent span (its model call has ended by then) and names that call
  // through model_requests, the way the compaction.completed event does. The
  // reader sees the rewrite where the model does, in the next request's
  // input, and never sees the messages the compaction removed.
  const system = contextMessage('openjiuwen:request-system-slot:0', 'system', 'rules', 'harness_internal');
  const original = contextMessage('message-original-user', 'user', 'research the bash tool');
  const answer = contextMessage('message-answer', 'assistant', 'done', 'harness_internal');
  const memory = contextMessage(
    'message-compacted-memory',
    'user',
    '<memory_block_round>compressed work</memory_block_round>',
    'harness_internal',
  );
  const next = contextMessage('message-next-user', 'user', 'continue');
  const before = v2Record({
    eventId: 'event-before-own-compaction',
    sequence: 1,
    payload: contextCommit('window-before', null, [system, original, answer], []),
  });
  const compacted = v2Record({
    eventId: 'event-own-compaction-completed',
    eventKind: 'compaction.completed',
    sequence: 2,
    payload: {
      type: 'context.compression_state',
      operation_id: 'operation-own-compaction',
      status: 'completed',
      processor: 'RoundLevelCompressor',
      model: 'GLM-5.3',
      model_requests: [{ request_id: 'physical-compaction-request', inference_id: 'inference-compaction' }],
      summary: 'Compressed 3 -> 2 messages',
      compact_summary: '# Compacted context',
    },
  });
  const output = v2Record({
    eventId: 'event-own-compaction-output',
    sequence: 3,
    inferenceId: 'agent-run-span',
    payload: {
      ...contextCommit('window-after', 'window-before', [system, memory], [
        { op: 'remove', message_id: original.message_id, index: 1 },
        { op: 'remove', message_id: answer.message_id, index: 2 },
        { op: 'insert', message_id: memory.message_id, index: 1, message: memory },
      ]),
      request_purpose: 'compaction',
      transition_kind: 'compaction',
      caused_by_operation_id: 'operation-own-compaction',
      input_window_id: 'window-before',
      output_window_id: 'window-after',
      model_requests: [{ request_id: 'physical-compaction-request', inference_id: 'inference-compaction' }],
    },
  });
  const following = v2Record({
    eventId: 'event-after-own-compaction',
    sequence: 4,
    payload: contextCommit('window-next', 'window-after', [system, memory, next], [
      { op: 'insert', message_id: next.message_id, index: 2, message: next },
    ]),
  });

  const reduction = createTrajectoryV2Reducer().apply([following, output, compacted, before]);
  const main = reduction.subjects.get('main');

  assert.deepEqual(main.diagnostics, []);
  const outputEvent = main.events.find(event => event.sequence === 3);
  assert.deepEqual(outputEvent.cells, []);
  const followingEvent = main.events.find(event => event.sequence === 4);
  assert.deepEqual(followingEvent.cells.map(cell => [cell.kind, cell.text]), [
    ['context', '<memory_block_round>compressed work</memory_block_round>'],
    ['user', 'continue'],
  ]);
  assert.ok(followingEvent.cells.every(cell => cell.physicalInferenceId === 'inference-4'));
  assert.ok(main.handledInferenceIds.has('inference-compaction'));
  assert.ok(!main.handledInferenceIds.has('agent-run-span'));
  const cells = cellsOf(projectOtelTrajectory([following, output, compacted, before]));
  assert.deepEqual(cells.map(cell => cell.kind), ['system', 'user', 'compacted', 'context', 'user']);
});

test('a model-free compaction commits its output window without any model request', () => {
  const original = contextMessage('message-trimmed-user', 'user', 'long tool output follows');
  const before = v2Record({
    eventId: 'event-before-model-free-output',
    sequence: 1,
    payload: contextCommit('window-before-trim', null, [original], []),
  });
  const compacted = v2Record({
    eventId: 'event-model-free-compaction-with-output',
    eventKind: 'compaction.completed',
    sequence: 2,
    payload: {
      operation_id: 'operation-model-free-output',
      status: 'completed',
      processor: 'ToolResultWindowProcessor',
      model: '',
      model_requests: [],
      summary: 'Compressed 1 -> 1 messages, saved 5.9k tokens',
      compact_summary: '',
    },
  });
  const trimmed = { ...original, content: 'long tool output trimmed' };
  const output = v2Record({
    eventId: 'event-model-free-output',
    sequence: 3,
    inferenceId: 'agent-run-span',
    payload: {
      ...contextCommit('window-after-trim', 'window-before-trim', [trimmed], [
        { op: 'replace', message_id: original.message_id, index: 0, message: trimmed },
      ]),
      request_purpose: 'compaction',
      transition_kind: 'compaction',
      caused_by_operation_id: 'operation-model-free-output',
      input_window_id: 'window-before-trim',
      output_window_id: 'window-after-trim',
      model_requests: [],
    },
  });

  const following = v2Record({
    eventId: 'event-after-model-free-output',
    sequence: 4,
    payload: contextCommit('window-next-trim', 'window-after-trim', [trimmed], []),
  });

  const reduction = createTrajectoryV2Reducer().apply([following, output, compacted, before]);
  const main = reduction.subjects.get('main');

  assert.deepEqual(main.diagnostics, []);
  assert.deepEqual(main.events.find(event => event.sequence === 3).cells, []);
  // The trimmed message is shown once, as the next request reads it.
  const followingEvent = main.events.find(event => event.sequence === 4);
  assert.deepEqual(followingEvent.cells.map(cell => [cell.kind, cell.text, cell.physicalInferenceId]), [
    ['user', 'long tool output trimmed', 'inference-4'],
  ]);
  assert.ok(!main.handledInferenceIds.has('agent-run-span'));
  assert.ok(!main.handledInferenceIds.has(undefined));
});

test('v2 request context keeps logical input order when its event timestamp follows inference start', async () => {
  const records = structuredClone(await fixtureRecords('core-contract-records.json'));
  const inferenceRecord = records[1];
  const inference = spansOf([inferenceRecord])[0];
  setStringAttribute(inference, 'openjiuwen.step.id', 'step-first-request');
  setStringAttribute(inference, 'openjiuwen.request.id', 'request-first-order');
  setStringAttribute(inference, 'openjiuwen.inference.id', 'inference-first-request');
  inference.startTimeUnixNano = '2000000000';
  inference.endTimeUnixNano = '4000000000';
  const system = contextMessage('system-first', 'system', 'stable system');
  const user = contextMessage('user-first', 'user', 'first user');
  const event = v2Record({
    eventId: 'event-first-order',
    inferenceId: 'inference-first-request',
    requestId: 'request-first-order',
    sequence: 1,
    step: 1,
    stepId: 'step-first-request',
    time: 2005000000,
    traceId: inference.traceId,
    payload: contextCommit('window-first-order', null, [system, user], [
      { op: 'insert', message_id: system.message_id, index: 0, message: system },
      { op: 'insert', message_id: user.message_id, index: 1, message: user },
    ]),
  });

  const cumulative = { input: 1200, output: 300, total: 1500 };
  const snapshot = projectOtelTrajectory([inferenceRecord, event], {
    sessionCumulativeUsageByRequestIdentity: new Map([
      [`${inference.traceId}\u0000inference-first-request`, cumulative],
    ]),
  });
  const cells = cellsOf(snapshot);
  assert.deepEqual(cells.map(cell => cell.kind), ['system', 'user', 'message']);
  assert.deepEqual(cells.map(cell => cell.text), ['stable system', 'first user', 'Core answer']);
  assert.ok(cells[2].startedAt < cells[0].startedAt, 'recorded timestamps must remain unmodified');
  assert.ok(cells.every(cell => cell.requestRecordId === cells[2].requestRecordId));
  assert.deepEqual(snapshot.requests[0].cumulativeUsage, cumulative);
});

test('schema-v2 subject state stays isolated when concurrent subagents reuse sequences and window IDs', () => {
  const firstMessage = contextMessage('first', 'user', 'first subagent');
  const secondMessage = contextMessage('second', 'user', 'second subagent');
  const first = v2Record({
    eventId: 'event-first',
    sequence: 1,
    subjectId: 'subagent:first',
    payload: contextCommit('shared-window-id', null, [firstMessage], [
      { op: 'insert', message_id: 'first', index: 0, message: firstMessage },
    ]),
  });
  const second = v2Record({
    eventId: 'event-second',
    sequence: 1,
    subjectId: 'subagent:second',
    payload: contextCommit('shared-window-id', null, [secondMessage], [
      { op: 'insert', message_id: 'second', index: 0, message: secondMessage },
    ]),
  });
  const reducer = createTrajectoryV2Reducer();
  const firstSnapshot = projectOtelTrajectory([first], { v2Reducer: reducer });
  const secondSnapshot = projectOtelTrajectory([second], { v2Reducer: reducer });

  assert.deepEqual(cellsOf(firstSnapshot).map(cell => cell.text), ['first subagent']);
  assert.deepEqual(cellsOf(secondSnapshot).map(cell => cell.text), ['second subagent']);
});

test('the v2 reducer rebuilds only subjects whose events changed', () => {
  const commit = (subjectId, eventId, sequence, text) => {
    const message = contextMessage(`${eventId}-message`, 'user', text);
    return v2Record({
      eventId,
      sequence,
      subjectId,
      time: sequence * 1_000_000,
      payload: contextCommit(`${eventId}-window`, null, [message], [
        { op: 'insert', message_id: message.message_id, index: 0, message },
      ]),
    });
  };
  const first = commit('subagent:first', 'first-1', 1, 'first');
  const second = commit('subagent:second', 'second-1', 1, 'second');
  const reducer = createTrajectoryV2Reducer();

  const initial = reducer.apply([first, second]);
  const repeated = reducer.apply([first, second]);
  const grown = reducer.apply([first, second, commit('subagent:second', 'second-2', 2, 'more')]);

  assert.equal(repeated.subjects.get('subagent:first'), initial.subjects.get('subagent:first'));
  assert.equal(repeated.subjects.get('subagent:second'), initial.subjects.get('subagent:second'));
  assert.equal(grown.subjects.get('subagent:first'), initial.subjects.get('subagent:first'));
  assert.notEqual(grown.subjects.get('subagent:second'), initial.subjects.get('subagent:second'));
});

test('schema-v2 sequence validation is isolated across runtime epochs', () => {
  const beforeRestart = contextMessage('before-restart', 'user', 'before restart');
  const afterRestart = { ...contextMessage('after-restart', 'user', 'after restart'), source_kind: 'query' };
  const records = [
    v2Record({
      eventId: 'event-before-restart',
      sequence: 1,
      sequenceEpoch: 'runtime-a',
      time: 1_000_000,
      traceId: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
      payload: contextCommit('window-before-restart', null, [beforeRestart], [{
        op: 'insert',
        message_id: beforeRestart.message_id,
        index: 0,
        message: beforeRestart,
      }]),
    }),
    v2Record({
      eventId: 'event-after-restart',
      sequence: 1,
      sequenceEpoch: 'runtime-b',
      time: 2_000_000,
      traceId: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
      payload: contextCommit('window-after-restart', null, [afterRestart], [{
        op: 'insert',
        message_id: afterRestart.message_id,
        index: 0,
        message: afterRestart,
      }]),
    }),
  ];

  const snapshot = projectOtelTrajectory(records);

  assert.deepEqual(cellsOf(snapshot).map(cell => cell.text), [
    'before restart',
    'after restart',
  ]);
  assert.ok(!(snapshot.diagnostics ?? []).some(diagnostic => (
    diagnostic.code === 'v2.sequence_conflict'
  )));
});

test('schema-v2 sequence orders interleaved traces inside one epoch', () => {
  const first = contextMessage('epoch-first', 'user', 'first input');
  const second = contextMessage('epoch-second', 'user', 'second input');
  const records = [
    v2Record({
      eventId: 'event-epoch-second',
      sequence: 2,
      sequenceEpoch: 'runtime-a',
      step: 1,
      time: 1_000_000,
      traceId: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
      payload: contextCommit('window-epoch-second', 'window-epoch-first', [first, second], [{
        op: 'insert', message_id: second.message_id, index: 1, message: second,
      }]),
    }),
    v2Record({
      eventId: 'event-epoch-first',
      sequence: 1,
      sequenceEpoch: 'runtime-a',
      step: 1,
      time: 2_000_000,
      traceId: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
      payload: contextCommit('window-epoch-first', null, [first], [{
        op: 'insert', message_id: first.message_id, index: 0, message: first,
      }]),
    }),
  ];

  const snapshot = projectOtelTrajectory(records);

  assert.deepEqual(cellsOf(snapshot).map(cell => cell.text), [
    'first input',
    'second input',
  ]);
  assert.equal(snapshot.diagnostics, undefined);
});

test('new epoch baseline does not replay unchanged logical system slots', () => {
  const stable = contextMessage(
    'openjiuwen:request-system-slot:0',
    'system',
    'stable prompt',
    'harness_internal',
  );
  const dynamic = trajectoryPromptAttachmentMessage(
    'dynamic-a',
    'runtime state',
    { runtime: 'same' },
  );
  const restoredDynamic = trajectoryPromptAttachmentMessage(
    'dynamic-b',
    'runtime state',
    { runtime: 'same' },
  );
  const current = contextMessage('current-query', 'user', 'current input');
  current.source_kind = 'query';
  const records = [
    v2Record({
      eventId: 'event-baseline-a',
      sequence: 1,
      sequenceEpoch: 'runtime-a',
      time: 1_000_000,
      payload: contextCommit('window-baseline-a', null, [stable, dynamic], []),
    }),
    v2Record({
      eventId: 'event-baseline-b',
      sequence: 1,
      sequenceEpoch: 'runtime-b',
      time: 2_000_000,
      payload: contextCommit('window-baseline-b', null, [
        stable,
        restoredDynamic,
        current,
      ], []),
    }),
  ];

  const cells = cellsOf(projectOtelTrajectory(records));

  assert.equal(cells.filter(cell => cell.kind === 'system').length, 2);
  assert.deepEqual(cells.filter(cell => cell.kind === 'user').map(cell => cell.text), [
    'current input',
  ]);
});

test('unchanged epoch baseline stays silent and still seeds the next delta', () => {
  const system = contextMessage('openjiuwen:request-system-slot:0', 'system', 'stable prompt');
  const original = { ...contextMessage('original-query', 'user', 'same text'), source_kind: 'query' };
  const repeated = { ...original, message_id: 'new-query' };
  const records = [
    v2Record({
      eventId: 'event-before-recovery',
      sequence: 1,
      sequenceEpoch: 'before-recovery',
      time: 1_000_000,
      turn: 1,
      payload: contextCommit('window-before-recovery', null, [system, original], []),
    }),
    v2Record({
      eventId: 'event-after-recovery',
      sequence: 1,
      sequenceEpoch: 'after-recovery',
      traceId: '88888888888888888888888888888888',
      time: 2_000_000,
      turn: 2,
      payload: contextCommit('window-after-recovery', null, [system, original], []),
    }),
    v2Record({
      eventId: 'event-follow-up',
      sequence: 2,
      sequenceEpoch: 'after-recovery',
      traceId: '88888888888888888888888888888888',
      time: 3_000_000,
      turn: 3,
      payload: contextCommit('window-follow-up', 'window-after-recovery', [system, original, repeated], [{
        op: 'insert',
        message_id: repeated.message_id,
        index: 2,
        message: repeated,
      }]),
    }),
  ];

  const cells = cellsOf(projectOtelTrajectory(records));

  assert.equal(cells.filter(cell => cell.kind === 'system').length, 1);
  assert.deepEqual(cells.filter(cell => cell.kind === 'user').map(cell => cell.messageSource.messageId), [
    'original-query',
    'new-query',
  ]);
});

test('new epoch baseline renders one update for a changed logical system slot', () => {
  const stable = contextMessage(
    'openjiuwen:request-system-slot:0',
    'system',
    'stable prompt',
    'harness_internal',
  );
  const before = trajectoryPromptAttachmentMessage(
    'dynamic-a',
    'runtime state: old',
    { runtime: 'old' },
  );
  const after = trajectoryPromptAttachmentMessage(
    'dynamic-b',
    'runtime state: new',
    { runtime: 'new' },
  );
  const records = [
    v2Record({
      eventId: 'event-update-a',
      sequence: 1,
      sequenceEpoch: 'runtime-a',
      time: 1_000_000,
      payload: contextCommit('window-update-a', null, [stable, before], []),
    }),
    v2Record({
      eventId: 'event-update-b',
      sequence: 1,
      sequenceEpoch: 'runtime-b',
      time: 2_000_000,
      payload: contextCommit('window-update-b', null, [stable, after], []),
    }),
  ];

  const systems = cellsOf(projectOtelTrajectory(records)).filter(cell => cell.kind === 'system');

  assert.equal(systems.length, 3);
  assert.equal(systems.at(-1).text, 'runtime state: new');
  assert.equal(systems.at(-1).messageSource.operation, 'replace');
  assert.ok(systems.at(-1).previousPromptDetail);
});

test('schema-v2 still rejects duplicate sequences inside one epoch', () => {
  const first = contextMessage('same-epoch-first', 'user', 'first');
  const second = contextMessage('same-epoch-second', 'user', 'second');
  const records = [
    v2Record({
      eventId: 'event-same-epoch-first',
      sequence: 1,
      sequenceEpoch: 'runtime-a',
      time: 1_000_000,
      payload: contextCommit('window-same-epoch-first', null, [first], [{
        op: 'insert', message_id: first.message_id, index: 0, message: first,
      }]),
    }),
    v2Record({
      eventId: 'event-same-epoch-second',
      sequence: 1,
      sequenceEpoch: 'runtime-a',
      time: 2_000_000,
      payload: contextCommit('window-same-epoch-second', null, [second], [{
        op: 'insert', message_id: second.message_id, index: 0, message: second,
      }]),
    }),
  ];

  const snapshot = projectOtelTrajectory(records);

  assert.deepEqual(cellsOf(snapshot).map(cell => cell.text), ['first']);
  assert.ok(snapshot.diagnostics.some(diagnostic => (
    diagnostic.code === 'v2.sequence_conflict'
  )));
});

test('attribute pressure and invalid v2 payloads cannot erase the last canonical event view', () => {
  const message = contextMessage('message-pressure', 'user', 'canonical pressure-safe input');
  const valid = v2Record({
    eventId: 'event-pressure',
    sequence: 1,
    payload: contextCommit('window-pressure', null, [message], [
      { op: 'insert', message_id: message.message_id, index: 0, message },
    ]),
  });
  const span = spansOf([valid])[0];
  for (let index = 0; index < 210; index += 1) {
    span.attributes.push(v2Attribute(`langfuse.gen_ai.prompt.${index}.content`, `legacy-${index}`));
  }
  const invalid = v2Record({
    eventId: 'event-invalid',
    sequence: 2,
    payload: { window_id: 'incomplete-window', complete: false },
  });
  const snapshot = projectOtelTrajectory([valid, invalid]);

  assert.deepEqual(cellsOf(snapshot).map(cell => cell.text), ['canonical pressure-safe input']);
  assert.ok(snapshot.diagnostics.some(item => item.code === 'v2.invalid_context_commit'));
});

test('only explicit compaction.completed events create v2 compaction history', () => {
  const record = v2Record({
    eventId: 'compaction-1',
    eventKind: 'compaction.completed',
    sequence: 1,
    payload: {
      operation_id: 'operation-1',
      input_window_id: 'window-before',
      output_window_id: 'window-after',
      summary: 'real compacted summary',
      compact_summary: 'full compacted result',
      model_requests: [{ request_id: 'physical-request-1', inference_id: 'inference-1' }],
    },
  });
  const missingCompactSummary = v2Record({
    eventId: 'compaction-missing-result',
    eventKind: 'compaction.completed',
    subjectId: 'subject-invalid-compaction',
    sequence: 1,
    payload: {
      operation_id: 'operation-missing-result',
      input_window_id: 'window-before-invalid',
      output_window_id: 'window-after-invalid',
      summary: 'statistics without the required result',
      model_requests: [{ request_id: 'physical-missing-result', inference_id: 'inference-1' }],
    },
  });
  const snapshot = projectOtelTrajectory([record, missingCompactSummary]);
  const cells = cellsOf(snapshot);

  assert.equal(cells.length, 1);
  assert.equal(cells[0].kind, 'compacted');
  assert.equal(cells[0].text, 'real compacted summary');
  assert.equal(cells[0].outputDetail, 'full compacted result');
  assert.equal(cells[0].compactionDetail.operation_id, 'operation-1');
  assert.equal(cells[0].messageSource.kind, 'trajectory_compaction');
  assert.ok(snapshot.diagnostics.some(diagnostic => (
    diagnostic.code === 'v2.invalid_compaction'
      && diagnostic.subjectId === 'subject-invalid-compaction'
  )));
});

test('final compaction Span revision replaces its provisional event payload', () => {
  const reducer = createTrajectoryV2Reducer();
  const provisional = v2Record({
    eventId: 'compaction-revision',
    eventKind: 'compaction.completed',
    sequence: 1,
    payload: {
      operation_id: 'operation-revision',
      summary: 'Compaction is still finalizing',
      model_requests: [{ request_id: 'request-revision', inference_id: 'inference-1' }],
    },
  });
  const completed = v2Record({
    eventId: 'compaction-revision',
    eventKind: 'compaction.completed',
    sequence: 1,
    payload: {
      operation_id: 'operation-revision',
      summary: 'Compressed 86 -> 16 messages',
      compact_summary: '<memory_block_dialogue>final summary</memory_block_dialogue>',
      model_requests: [{ request_id: 'request-revision', inference_id: 'inference-1' }],
    },
  });

  const provisionalView = reducer.apply([provisional]);
  const completedView = reducer.apply([completed]);
  const provisionalCells = [...provisionalView.subjects.values()].flatMap(subject => (
    subject.events.flatMap(event => event.cells)
  ));
  const completedCells = [...completedView.subjects.values()].flatMap(subject => (
    subject.events.flatMap(event => event.cells)
  ));

  assert.equal(provisionalCells.some(cell => cell.kind === 'compacted'), false);
  assert.equal(completedCells.filter(cell => cell.kind === 'compacted').length, 1);
  assert.ok(completedCells.some(cell => cell.text === 'Compressed 86 -> 16 messages'));
  assert.ok(!completedView.diagnostics.some(item => item.code === 'v2.event_id_conflict'));
});

test('one-to-many compaction inferences retain physical request boundaries', () => {
  const compacted = v2Record({
    eventId: 'compaction-many-requests',
    eventKind: 'compaction.completed',
    sequence: 1,
    payload: {
      operation_id: 'operation-many-requests',
      summary: 'compacted through two model calls',
      compact_summary: 'complete compacted output',
      model_requests: [
        { request_id: 'physical-request-a', inference_id: 'inference-a' },
        { request_id: 'physical-request-b', inference_id: 'inference-b' },
      ],
    },
  });
  const nextUser = contextMessage(
    'assistant-context',
    'user',
    'internal assistant context',
    'harness_internal',
  );
  const assistantContext = v2Record({
    eventId: 'assistant-physical-request',
    inferenceId: 'inference-assistant',
    sequence: 2,
    payload: contextCommit('assistant-window', null, [nextUser], [{
      op: 'insert',
      message_id: nextUser.message_id,
      index: 0,
      message: nextUser,
    }]),
  });

  const cells = cellsOf(projectOtelTrajectory([assistantContext, compacted]));
  const requestOnly = cells.find(cell => cell.requestOnly === true);
  const compactedCell = cells.find(cell => cell.kind === 'compacted' && cell.requestOnly !== true);
  const assistantCell = cells.find(cell => cell.text === 'internal assistant context');
  const traceId = compacted.resourceSpans[0].scopeSpans[0].spans[0].traceId;

  assert.equal(requestOnly?.requestRecordId, `${traceId}:inference:inference-a`);
  assert.equal(compactedCell?.requestRecordId, `${traceId}:inference:inference-b`);
  assert.equal(assistantCell?.requestRecordId, `${traceId}:inference:inference-assistant`);
  assert.notEqual(requestOnly?.requestRecordId, compactedCell?.requestRecordId);
  assert.notEqual(compactedCell?.requestRecordId, assistantCell?.requestRecordId);
});

test('schema-v2 reducer keeps raw moves without replaying them as timeline rows', () => {
  const alpha = contextMessage('alpha', 'user', 'alpha');
  const beta = contextMessage('beta', 'user', 'beta');
  const replacement = contextMessage('alpha', 'user', 'alpha replaced');
  const records = [
    v2Record({
      eventId: 'event-1',
      sequence: 1,
      payload: contextCommit('window-1', null, [alpha, beta], [
        { op: 'insert', message_id: 'alpha', index: 0, message: alpha },
        { op: 'insert', message_id: 'beta', index: 1, message: beta },
      ]),
    }),
    v2Record({
      eventId: 'event-2',
      sequence: 2,
      payload: contextCommit('window-2', 'window-1', [replacement], [
        { op: 'move', message_id: 'beta', from_index: 1, index: 0 },
        { op: 'remove', message_id: 'beta', from_index: 0 },
        { op: 'replace', message_id: 'alpha', index: 0, message: replacement },
      ]),
    }),
  ];

  const cells = cellsOf(projectOtelTrajectory(records));
  assert.deepEqual(cells.map(cell => cell.messageSource.operation), [
    'insert', 'insert', 'remove', 'replace',
  ]);
  assert.ok(cells.some(cell => cell.text === 'alpha'));
  assert.ok(cells.some(cell => cell.text === 'alpha replaced'));
  const replaced = cells.find(cell => cell.messageSource.operation === 'replace');
  assert.ok(replaced);
  const rawSpan = spansOf([replaced.traceDetail])[0];
  const payloadAttribute = rawSpan.attributes.find(attribute => (
    attribute.key === 'openjiuwen.trajectory.payload'
  ));
  assert.ok(payloadAttribute);
  const rawPayload = JSON.parse(payloadAttribute.value.stringValue);
  assert.deepEqual(rawPayload.delta.map(operation => operation.op), [
    'move', 'remove', 'replace',
  ]);
});

test('schema-v2 complete checkpoints recover across gaps and remain idempotent when gaps arrive later', () => {
  const one = contextMessage('one', 'user', 'one');
  const three = contextMessage('three', 'user', 'three');
  const first = v2Record({
    eventId: 'event-1',
    sequence: 1,
    payload: contextCommit('window-1', null, [one], [
      { op: 'insert', message_id: 'one', index: 0, message: one },
    ]),
  });
  const third = v2Record({
    eventId: 'event-3',
    sequence: 3,
    payload: contextCommit('window-3', 'missing-window', [one, three], [
      { op: 'insert', message_id: 'three', index: 1, message: three },
    ]),
  });
  const reducer = createTrajectoryV2Reducer();
  const recovered = projectOtelTrajectory([first, third], { v2Reducer: reducer });
  const duplicate = projectOtelTrajectory([third], { v2Reducer: reducer });

  assert.deepEqual(cellsOf(recovered).map(cell => cell.text), ['one', 'three']);
  assert.deepEqual(cellsOf(duplicate).map(cell => cell.text), ['one', 'three']);
  assert.ok(duplicate.diagnostics.some(item => item.code === 'v2.checkpoint_recovery'));
  assert.ok(duplicate.diagnostics.some(item => item.code === 'v2.missing_base_window'));
});

test('attribute-pressure llm.call spans keep tool-only and final Assistant requests visible', async () => {
  const snapshot = await projectFixture('attribute-pressure-llm-call-records.json');
  const cells = cellsOf(snapshot);
  const assistants = cells.filter(cell => cell.kind === 'message');
  const tool = cells.find(cell => cell.kind === 'tool');

  assert.equal(assistants.length, 2);
  assert.equal(assistants[0].text, 'Need one more tool');
  assert.equal(assistants[0].sourceBlocks.filter(block => block.type === 'tool-call').length, 1);
  assert.equal(assistants[1].text, 'Final pressure-safe answer');
  assert.ok(tool);
  assert.equal(tool.requestRecordId, assistants[0].requestRecordId);
  assert.notEqual(tool.requestRecordId, assistants[1].requestRecordId);
  assert.deepEqual(snapshot.requests.map(request => request.recordId), [
    'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:inference:inference-21',
    'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:inference:inference-22',
  ]);
});

test('an agent-kind span named llm.call is not projected as an inference', () => {
  const recordOf = kind => {
    const record = legacyInferenceRecord({
      output: 'bridged turn output',
      requestNumber: 1,
      spanId: 'agent-bridge-span',
      startTimeUnixNano: 1_000_000,
      stepId: 'step-1',
      stepNumber: 1,
    });
    setStringAttribute(spansOf([record])[0], 'openjiuwen.trajectory.record.kind', kind);
    // Every canonical span states the span schema version; it must not make
    // an ordinary span look like a v2 event.
    setStringAttribute(spansOf([record])[0], 'openjiuwen.trajectory.schema_version', '2');
    return record;
  };
  const messages = snapshot => cellsOf(snapshot).filter(cell => cell.kind === 'message');

  // The closed record-kind set must know "agent": an unknown kind used to be
  // dropped, and the span then fell through to the llm.call name heuristic.
  assert.equal(messages(projectOtelTrajectory([recordOf('agent')])).length, 0);
  assert.equal(messages(projectOtelTrajectory([recordOf('inference')])).length, 1);
});

test('canonical v2 context suppresses partial legacy diagnostics for its physical inference', async () => {
  const records = await fixtureRecords('attribute-pressure-llm-call-records.json');
  const llmSpans = spansOf(records).filter(span => span.name === 'llm.call');
  assert.ok(llmSpans[0]);
  const system = contextMessage(
    'pressure-system',
    'system',
    'complete canonical prompt',
    'harness_internal',
  );
  const context = v2Record({
    eventId: 'event-pressure-context',
    requestId: 'request-pressure',
    sequence: 1,
    subjectId: 'subagent:pressure',
    traceId: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
    inferenceId: llmSpans[0].spanId,
    payload: contextCommit('window-pressure', null, [system], []),
  });

  const snapshot = projectOtelTrajectory([...records, context]);

  assert.ok(cellsOf(snapshot).some(cell => (
    cell.kind === 'system' && cell.text === 'complete canonical prompt'
  )));
  assert.ok(!(snapshot.diagnostics ?? []).some(diagnostic => (
    diagnostic.code === 'legacy.partial_snapshot'
  )));
});

test('canonical v2 context suppresses legacy input rows by physical inference', async () => {
  const records = await fixtureRecords('attribute-pressure-llm-call-records.json');
  const inferenceRecord = structuredClone(records.find(record => spansOf([record]).some(span => (
    span.name === 'llm.call'
  ))));
  assert.ok(inferenceRecord);
  const inference = spansOf([inferenceRecord])[0];
  assert.ok(inference);
  setStringAttribute(inference, 'gen_ai.system_instructions', JSON.stringify([
    { type: 'text', content: 'Stable system prompt' },
  ]));
  setStringAttribute(inference, 'gen_ai.input.messages', JSON.stringify([
    structuredMessage('user', '<system-reminder>Dynamic context</system-reminder>'),
    structuredMessage('user', 'Current user query'),
  ]));
  setStringAttribute(inference, 'gen_ai.output.messages', JSON.stringify([
    structuredMessage('assistant', 'Current assistant response'),
  ]));
  inference.attributes = inference.attributes.filter(attribute => (
    attribute.key !== 'openjiuwen.request.id'
  ));
  const system = contextMessage(
    'physical-system',
    'system',
    'Stable system prompt',
    'harness_internal',
  );
  const dynamic = contextMessage(
    'physical-dynamic',
    'user',
    '<system-reminder>Dynamic context</system-reminder>',
    'harness_internal',
  );
  const user = contextMessage(
    'physical-user',
    'user',
    'Current user query',
    'external_user',
  );
  const context = v2Record({
    eventId: 'event-physical-context',
    requestId: 'different-request-namespace',
    sequence: 1,
    subjectId: 'subagent:pressure',
    traceId: inference.traceId,
    inferenceId: inference.spanId,
    payload: contextCommit('window-physical', null, [system, dynamic, user], []),
  });

  const cells = cellsOf(projectOtelTrajectory([inferenceRecord, context]));

  assert.equal(cells.filter(cell => cell.text === 'Stable system prompt').length, 1);
  assert.equal(cells.filter(cell => cell.text === 'Current user query').length, 1);
  assert.equal(cells.filter(cell => (
    cell.text === '<system-reminder>Dynamic context</system-reminder>'
  )).length, 1);
  assert.equal(cells.find(cell => cell.text === 'Current user query')?.kind, 'user');
  assert.equal(cells.find(cell => (
    cell.text === '<system-reminder>Dynamic context</system-reminder>'
  ))?.kind, 'context');
  assert.equal(cells.filter(cell => cell.text === 'Current assistant response').length, 1);
  assert.equal(cells.find(cell => cell.text === 'Current assistant response')?.kind, 'message');
});

test('Request numbers are local to an execution subject without changing physical ownership', async () => {
  const snapshot = await projectFixture('request-subject-number-records.json');
  const requests = snapshot.requests ?? [];

  assert.deepEqual(
    requests.map(request => [request.recordId, request.number]),
    [
      ['11111111111111111111111111111111:request:1', 1],
      ['22222222222222222222222222222222:request:2', 2],
      ['33333333333333333333333333333333:request:3', 1],
      ['33333333333333333333333333333333:request:4', 2],
      ['22222222222222222222222222222222:request:5', 3],
      ['44444444444444444444444444444444:request:6', 1],
    ],
  );
  const cells = cellsOf(snapshot);
  const mainThird = cells.find(cell => (
    cell.kind === 'message'
      && cell.requestRecordId === '22222222222222222222222222222222:request:5'
  ));
  const ownedTool = cells.find(cell => cell.kind === 'tool' && cell.text === 'lookup');
  assert.ok(mainThird && ownedTool);
  assert.equal(ownedTool.requestRecordId, mainThird.requestRecordId);
  assert.equal(cells.filter(cell => cell.kind === 'message' && cell.text === 'Repeated output').length, 6);
});

test('Team requests remain chronological when task iterations restart Step numbering', () => {
  const records = [
    legacyInferenceRecord({
      output: 'first request',
      requestNumber: 1,
      spanId: '1111111111111111',
      startTimeUnixNano: 1_000_000,
      stepId: 'iteration-1-step-1',
      stepNumber: 1,
    }),
    legacyInferenceRecord({
      output: 'second request',
      requestNumber: 2,
      spanId: '2222222222222222',
      startTimeUnixNano: 2_000_000,
      stepId: 'iteration-1-step-2',
      stepNumber: 2,
    }),
    legacyInferenceRecord({
      output: 'third request',
      requestNumber: 3,
      spanId: '3333333333333333',
      startTimeUnixNano: 3_000_000,
      stepId: 'iteration-2-step-1',
      stepNumber: 1,
    }),
  ];

  const snapshot = projectOtelTrajectory(records);
  const messages = snapshot.turns[0].groups.flatMap(group => (
    group.cells.filter(cell => cell.kind === 'message').map(cell => cell.text)
  ));

  assert.deepEqual(messages, ['first request', 'second request', 'third request']);
  assert.deepEqual((snapshot.requests ?? []).map(request => request.number), [1, 2, 3]);
});

test('ask_user is not inferred from llm output without authoritative events', () => {
  const record = legacyInferenceRecord({
    output: 'Please confirm the member roles.',
    requestNumber: 1,
    spanId: '4444444444444444',
    startTimeUnixNano: 4_000_000,
    stepId: 'ask-user-step',
    stepNumber: 1,
    toolCall: {
      id: 'call-ask-user-interrupted',
      name: 'ask_user',
      arguments: { query: 'Which roles should be added?' },
    },
  });

  const tools = cellsOf(projectOtelTrajectory([record])).filter(cell => cell.kind === 'tool');

  assert.equal(tools.length, 0);
});

test('ask_user projects only from requested and resolved OTel events', () => {
  const callId = 'call-ask-user-resolved';
  const request = legacyInferenceRecord({
    output: 'Please choose a role plan.',
    requestNumber: 1,
    spanId: '5555555555555555',
    startTimeUnixNano: 5_000_000,
    stepId: 'ask-user-request-step',
    stepNumber: 1,
    toolCall: {
      id: callId,
      name: 'ask_user',
      arguments: { query: 'Which role plan?' },
    },
  });
  const requested = trajectoryLogEventRecord({
    eventKind: 'ask_user.requested',
    eventId: 'event-ask-user-requested',
    sequence: 1,
    time: 6_000_000,
    payload: {
      interaction_id: callId,
      tool_call_id: callId,
      tool_name: 'ask_user',
      arguments: { query: 'Which role plan?' },
      schema: {
        name: 'ask_user',
        description: 'Ask the user a structured question.',
        parameters: { type: 'object', properties: { query: { type: 'string' } } },
      },
      status: 'pending',
    },
  });
  const resolved = trajectoryLogEventRecord({
    eventKind: 'ask_user.resolved',
    eventId: 'event-ask-user-resolved',
    sequence: 2,
    time: 10_000_000,
    payload: {
      interaction_id: callId,
      tool_call_id: callId,
      tool_name: 'ask_user',
      answers: { plan: 'suggested' },
      outcome: 'answered',
      result: 'plan=suggested',
      status: 'completed',
    },
  });

  const pendingTool = cellsOf(projectOtelTrajectory([request, requested])).find(cell => (
    cell.kind === 'tool' && cell.callId === callId
  ));
  assert.ok(pendingTool);
  assert.equal(pendingTool.status, 'running');
  assert.equal(pendingTool.timeSeconds, null);

  const tool = cellsOf(projectOtelTrajectory([request, requested, resolved])).find(cell => (
    cell.kind === 'tool' && cell.callId === callId
  ));

  assert.ok(tool);
  assert.equal(tool.status, 'complete');
  assert.equal(tool.result, 'plan=suggested');
  assert.match(tool.schemaDetail, /Ask the user a structured question/);
  assert.equal(tool.startedAt, 6);
  assert.equal(tool.timeSeconds, 0.004);
  assert.ok(tool.requestRecordId?.includes('5555555555555555'));
});

test('legacy archives deterministically rebuild Request numbers per subject and physical time', async () => {
  const records = await fixtureRecords('request-subject-number-records.json');
  for (const span of spansOf(records)) {
    span.attributes = span.attributes.filter(attribute => (
      attribute.key !== 'openjiuwen.execution.subject.request.number'
    ));
  }
  const reversed = structuredClone(records).reverse();
  const projected = projectOtelTrajectory(records);
  const projectedReversed = projectOtelTrajectory(reversed);
  const numbers = (projected.requests ?? []).map(request => [request.recordId, request.number]);

  assert.deepEqual(numbers, [
    ['11111111111111111111111111111111:request:1', 1],
    ['22222222222222222222222222222222:request:2', 2],
    ['33333333333333333333333333333333:request:3', 1],
    ['33333333333333333333333333333333:request:4', 2],
    ['22222222222222222222222222222222:request:5', 3],
    ['44444444444444444444444444444444:request:6', 1],
  ]);
  assert.deepEqual(
    (projectedReversed.requests ?? []).map(request => [request.recordId, request.number]),
    numbers,
  );
});

test('partially upgraded subject numbers rebuild the whole subject without gaps or duplicates', async () => {
  const records = await fixtureRecords('request-subject-number-records.json');
  const inferenceSpans = spansOf(records).filter(span => span.name === 'llm.call');
  assert.ok(inferenceSpans.length > 2);
  inferenceSpans[0].attributes = inferenceSpans[0].attributes.filter(attribute => (
    attribute.key !== 'openjiuwen.execution.subject.request.number'
  ));
  const malformed = inferenceSpans[1].attributes.find(attribute => (
    attribute.key === 'openjiuwen.execution.subject.request.number'
  ));
  assert.ok(malformed);
  malformed.value = { intValue: '99' };

  assert.deepEqual(
    (projectOtelTrajectory(records).requests ?? []).map(request => [request.recordId, request.number]),
    [
      ['11111111111111111111111111111111:request:1', 1],
      ['22222222222222222222222222222222:request:2', 2],
      ['33333333333333333333333333333333:request:3', 1],
      ['33333333333333333333333333333333:request:4', 2],
      ['22222222222222222222222222222222:request:5', 3],
      ['44444444444444444444444444444444:request:6', 1],
    ],
  );
});

test('behavior projection tracks session prompts, repeated users, attachments, and tools', async () => {
  const snapshot = await projectFixture('agent-loop-records.json');
  const cells = cellsOf(snapshot);
  const inputCells = cells.filter(cell => (
    cell.kind === 'system' || cell.kind === 'user' || cell.kind === 'context'
  ));
  const tool = cells.find(cell => cell.kind === 'tool');
  const assistantCells = cells.filter(cell => cell.kind === 'message');
  const attachmentCells = cells.filter(cell => cell.text.includes('Dynamic context'));
  const contextCells = cells.filter(cell => cell.kind === 'context');
  const repeatedUserCells = cells.filter(cell => cell.text === 'Repeat question');
  const systemCells = cells.filter(cell => cell.kind === 'system');

  assert.deepEqual(systemCells.map(cell => cell.text), [
    'Session system v1',
    'Session system v2',
  ]);
  assert.equal(systemCells[0].previousPromptDetail, undefined);
  assert.equal(systemCells[1].previousPromptDetail?.system, 'Session system v1');
  assert.equal(repeatedUserCells.length, 2);
  assert.equal(cells.filter(cell => cell.text === 'New context fact').length, 1);
  assert.equal(attachmentCells.length, 4);
  assert.ok(attachmentCells.every(cell => cell.kind === 'context'));
  assert.equal(contextCells.length, attachmentCells.length);
  assert.ok(attachmentCells.every(cell => (
    cell.messageSource.role === 'user'
      && cell.messageSource.kind === 'prompt_attachment'
  )));
  assert.deepEqual(
    attachmentCells.map(cell => cell.messageSource.inputIndex),
    [1, 3, 5, 4],
  );
  assert.ok(inputCells.every(cell => cell.timeSeconds === null));

  assert.ok(tool, 'authoritative tool Span should produce one tool item');
  assert.equal(tool.callId, 'call-loop-1');
  assert.match(tool.inputDetail, /"q": "fact"/);
  assert.match(tool.outputDetail, /"answer": 42/);
  assert.equal(tool.timeSeconds, 0.2);

  assert.deepEqual(assistantCells.map(cell => cell.text), [
    'Historical output',
    'I will search',
    'The answer is 42',
    'Done',
  ]);
  assert.deepEqual(assistantCells.map(cell => cell.timeSeconds), [1, 1, 0.6, 0.7]);
  assert.ok(inputCells.every(input => assistantCells.every(assistant => (
    input.timeSeconds === null
      || input.startedAt + input.timeSeconds * 1_000 <= assistant.startedAt
      || assistant.startedAt + assistant.timeSeconds * 1_000 <= input.startedAt
  ))));
});

test('real system message boundaries stay separate and only the changed slot updates', async () => {
  const records = await fixtureRecords('agent-loop-records.json');
  for (const span of spansOf(records)) {
    const instructions = span.attributes.find(attribute => (
      attribute.key === 'gen_ai.system_instructions'
    ));
    if (instructions === undefined) continue;
    const parts = JSON.parse(instructions.value.stringValue);
    const dynamic = parts.map(part => part.content ?? '').join('\n\n');
    // The stable prompt is the instruction given outside the history;
    // prompt-attachment turns are injected into the history itself.
    setStringAttribute(span, 'gen_ai.system_instructions', JSON.stringify([
      { type: 'text', content: 'Stable identity' },
    ]));
    const inputMessages = dynamic === 'Session system v2'
      ? [
          promptAttachmentMessage('snapshot', 'Session system v1'),
          ...Array.from({ length: 5 }, (_, index) => (
            structuredMessage(index % 2 === 0 ? 'user' : 'assistant', `history ${index}`)
          )),
          promptAttachmentMessage('delta', dynamic),
        ]
      : [promptAttachmentMessage('snapshot', dynamic)];
    setStringAttribute(span, 'gen_ai.input.messages', JSON.stringify(inputMessages));
  }

  const systemCells = cellsOf(projectOtelTrajectory(records))
    .filter(cell => cell.kind === 'system');
  assert.deepEqual(systemCells.map(cell => cell.text), [
    'Stable identity',
    'Session system v1',
    'Session system v2',
  ]);
  assert.deepEqual(systemCells.map(cell => cell.promptSystemMessageIndex), [0, 1, 1]);
  assert.equal(systemCells[2].previousPromptDetail?.systemMessages[0].content, 'Stable identity');
  assert.equal(systemCells[2].previousPromptDetail?.systemMessages[1].content, 'Session system v1');
  assert.equal(systemCells[2].promptDetail?.systemMessages[1].content, 'Session system v2');
  assert.equal(systemCells[2].promptDetail?.system, 'Stable identity\n\nSession system v2');
});

test('legacy inference inputs stay with their trace when span ids repeat', () => {
  const records = [1, 2].map(requestNumber => legacyInferenceRecord({
    output: `answer ${requestNumber}`,
    requestNumber,
    spanId: '1111111111111111',
    startTimeUnixNano: requestNumber * 1_000_000,
    stepId: 'step-1',
    stepNumber: 1,
  }));
  const [, second] = spansOf(records);
  second.traceId = 'b'.repeat(32);

  const users = cellsOf(projectOtelTrajectory(records)).filter(cell => cell.kind === 'user');
  assert.deepEqual(users.map(cell => cell.text), ['input 1', 'input 2']);
});

test('a legacy tool without a call id cannot borrow a result from another trace', async () => {
  const records = await fixtureRecords('agent-loop-records.json');
  const record = records.find(item => spansOf([item])[0].name === 'tool.search');
  assert.ok(record);
  const [tool] = spansOf([record]);
  tool.attributes = tool.attributes.filter(attribute => attribute.key !== 'gen_ai.tool.call.id');
  const other = structuredClone(record);
  const [otherTool] = spansOf([other]);
  otherTool.traceId = 'b'.repeat(32);

  const tools = cellsOf(projectOtelTrajectory([...records, other])).filter(cell => cell.kind === 'tool');
  assert.equal(tools.length, 2);
  const byCallId = new Map(tools.map(cell => [cell.callId, cell]));
  assert.match(byCallId.get(`${tool.traceId}:${tool.spanId}`).outputDetail, /"answer": 42/);
  assert.equal(byCallId.get(`${otherTool.traceId}:${otherTool.spanId}`).outputDetail, undefined);
});

test('legacy tool records without call ids use trace-local name and order fallback', async () => {
  const records = await fixtureRecords('agent-loop-records.json');
  const spans = records.flatMap(record => (
    record.resourceSpans.flatMap(resource => (
      resource.scopeSpans.flatMap(scope => scope.spans)
    ))
  ));
  for (const span of spans) {
    span.attributes = span.attributes.filter(attribute => (
      attribute.key !== 'gen_ai.tool.call.id'
    ));
    for (const attribute of span.attributes) {
      if (
        attribute.key !== 'gen_ai.input.messages'
        && attribute.key !== 'gen_ai.output.messages'
      ) continue;
      const messages = JSON.parse(attribute.value.stringValue);
      for (const message of messages) {
        for (const part of message.parts) delete part.id;
      }
      attribute.value.stringValue = JSON.stringify(messages);
    }
  }

  const tool = cellsOf(projectOtelTrajectory(records)).find(cell => cell.kind === 'tool');
  assert.ok(tool);
  assert.match(tool.outputDetail, /"answer": 42/);
});

test('additive OpenJiuwen provenance identifies attachments before XML fallback', async () => {
  const records = await fixtureRecords('agent-loop-records.json');
  for (const record of records) {
    for (const resource of record.resourceSpans) {
      for (const scope of resource.scopeSpans) {
        for (const span of scope.spans) {
          const provenance = [];
          for (const attribute of span.attributes) {
            if (attribute.key !== 'gen_ai.input.messages') continue;
            const messages = JSON.parse(attribute.value.stringValue);
            for (const [index, message] of messages.entries()) {
              const attachment = message.parts.some(part => (
                part.type === 'text' && part.content?.includes('Dynamic context')
              ));
              if (!attachment) continue;
              message.parts = [{ type: 'text', content: 'metadata attachment' }];
              provenance.push({
                request_message_index: index + 1,
                input_message_index: index,
                kind: 'prompt_attachment',
                scope: 'request',
                items: [],
              });
            }
            attribute.value.stringValue = JSON.stringify(messages);
          }
          if (provenance.length > 0) {
            span.attributes.push({
              key: 'openjiuwen.gen_ai.input.message_provenance',
              value: { stringValue: JSON.stringify(provenance) },
            });
          }
        }
      }
    }
  }

  const attachments = cellsOf(projectOtelTrajectory(records))
    .filter(cell => cell.text === 'metadata attachment');
  assert.equal(attachments.length, 4);
  assert.ok(attachments.every(cell => (
    cell.kind === 'context'
      && cell.messageSource.role === 'user'
      && cell.messageSource.kind === 'prompt_attachment'
  )));
});

test('ordered snapshots preserve reintroductions while output replay expires after one inference', async () => {
  const snapshot = await projectFixture('behavior-edge-records.json');
  const cells = cellsOf(snapshot);
  const inputCells = cells.filter(cell => (
    cell.kind === 'system' || cell.kind === 'user' || cell.kind === 'context'
  ));

  assert.deepEqual(
    cells.filter(cell => cell.kind === 'system').map(cell => cell.text),
    ['Stable system'],
  );
  assert.deepEqual(
    cells.filter(cell => cell.kind === 'message').map(cell => cell.text),
    ['Same output', 'Same output', 'Same output', 'Final output', 'Unique output', 'End output'],
  );
  assert.equal(cells.filter(cell => cell.kind === 'user' && cell.text === 'A').length, 1);
  assert.equal(cells.filter(cell => cell.kind === 'user' && cell.text === 'B').length, 3);
  assert.equal(cells.filter(cell => cell.kind === 'user' && cell.text === 'C').length, 1);
  assert.deepEqual(
    cells.filter(cell => cell.kind === 'context' && cell.text === 'Same output')
      .map(cell => cell.messageSource.inputIndex),
    [3],
  );
  assert.ok(inputCells.every(cell => cell.timeSeconds === null));
  assert.deepEqual(
    snapshot.requests?.map(request => request.model),
    ['model-a', 'model-b', 'model-c', 'model-d', 'model-e', 'model-f'],
  );
});

test('adjacent assistant replay uses stable text and tool-call projections across shape changes', async () => {
  const snapshot = await projectFixture('output-replay-shape-records.json');
  const contextCells = cellsOf(snapshot).filter(cell => cell.kind === 'context');

  assert.deepEqual(contextCells.map(cell => cell.text), ['Reasoned answer']);
  assert.equal(contextCells[0]?.messageSource.role, 'assistant');
  assert.equal(contextCells[0]?.messageSource.inputIndex, 3);
  assert.ok(contextCells.every(cell => cell.timeSeconds === null));
});

test('tool-ancestor branches do not reset the physical main context chain', async () => {
  const records = await fixtureRecords('agent-loop-records.json');
  const spans = spansOf(records);
  const first = spans.find(span => span.spanId === '1000000000000001');
  const second = spans.find(span => span.spanId === '2000000000000002');
  const branchTool = spans.find(span => span.spanId === '3000000000000003');
  const branch = spans.find(span => span.spanId === '4000000000000004');
  const final = spans.find(span => span.spanId === '5000000000000005');
  assert.ok(first && second && branchTool && branch && final);

  for (const span of spans) {
    setStringAttribute(span, 'openjiuwen.execution.subject.id', 'subagent-physical-1');
  }
  setStringAttribute(first, 'gen_ai.input.messages', JSON.stringify([
    structuredMessage('user', 'Root A'),
  ]));
  setStringAttribute(first, 'gen_ai.output.messages', JSON.stringify([
    structuredMessage('assistant', 'Root answer A'),
  ]));
  setStringAttribute(second, 'gen_ai.input.messages', JSON.stringify([
    structuredMessage('user', 'Root A'),
    structuredMessage('assistant', 'Root answer A'),
    structuredMessage('user', 'Before branch'),
  ]));
  setStringAttribute(second, 'gen_ai.output.messages', JSON.stringify([
    structuredMessage('assistant', 'Before branch answer'),
  ]));
  branch.parentSpanId = branchTool.spanId;
  setStringAttribute(branch, 'gen_ai.input.messages', JSON.stringify([
    structuredMessage('user', 'Nested multimodal branch'),
  ]));
  setStringAttribute(branch, 'gen_ai.output.messages', JSON.stringify([
    structuredMessage('assistant', 'Nested answer'),
  ]));
  setStringAttribute(final, 'gen_ai.input.messages', JSON.stringify([
    structuredMessage('user', 'Root A'),
    structuredMessage('assistant', 'Root answer A'),
    structuredMessage('user', 'Before branch'),
    structuredMessage('assistant', 'Before branch answer'),
    structuredMessage('user', 'After branch'),
  ]));
  setStringAttribute(final, 'gen_ai.output.messages', JSON.stringify([
    structuredMessage('assistant', 'Final answer'),
  ]));

  const inputs = cellsOf(projectOtelTrajectory(records)).filter(cell => (
    cell.kind === 'user' || cell.kind === 'context'
  ));
  assert.deepEqual(inputs.map(cell => cell.text), [
    'Root A',
    'Before branch',
    'Nested multimodal branch',
    'After branch',
  ]);
});

test('nonstandard tool-call aliases are ignored beside canonical structured calls', async () => {
  const records = await fixtureRecords('core-contract-records.json');
  const inference = spansOf(records).find(span => span.spanId === '2000000000000000');
  assert.ok(inference);
  setStringAttribute(inference, 'gen_ai.output.messages', JSON.stringify([
    {
      role: 'assistant',
      parts: [
        { type: 'text', content: 'Core answer' },
        { type: 'tool_call', id: 'call-1', name: 'search', arguments: { q: 'next' } },
      ],
      tool_calls: [
        { id: 'call-1', name: 'search', arguments: { q: 'next' } },
      ],
    },
  ]));
  setStringAttribute(inference, 'gen_ai.tool_calls', JSON.stringify([
    { id: 'call-1', name: 'search', arguments: { q: 'next' } },
  ]));

  const assistant = cellsOf(projectOtelTrajectory(records)).find(cell => cell.kind === 'message');
  assert.ok(assistant);
  assert.equal(assistant.sourceBlocks.filter(block => block.type === 'tool-call').length, 1);
});

test('no-id canonical calls keep physical multiplicity across output messages', async () => {
  const records = await fixtureRecords('core-contract-records.json');
  const inference = spansOf(records).find(span => span.spanId === '2000000000000000');
  assert.ok(inference);
  const call = { type: 'tool_call', name: 'search', arguments: { q: 'same' } };
  setStringAttribute(inference, 'gen_ai.output.messages', JSON.stringify([
    {
      role: 'assistant',
      parts: [call],
    },
    { role: 'assistant', parts: [call] },
  ]));

  const assistant = cellsOf(projectOtelTrajectory(records)).find(cell => cell.kind === 'message');
  assert.ok(assistant);
  const calls = assistant.sourceBlocks.filter(block => block.type === 'tool-call');
  assert.equal(calls.length, 2);
});

test('provisional inference projects running lifecycle without a fabricated end time', async () => {
  const records = await fixtureRecords('standard-records.json');
  const inferenceRecord = records.find(record => record.resourceSpans.some(resource => (
    resource.scopeSpans.some(scope => scope.spans.some(span => (
      span.attributes.some(attribute => (
        attribute.key === 'openjiuwen.trajectory.record.kind'
          && attribute.value.stringValue === 'inference'
      ))
    )))
  )));
  assert.ok(inferenceRecord);
  const inferenceSpan = inferenceRecord.resourceSpans
    .flatMap(resource => resource.scopeSpans)
    .flatMap(scope => scope.spans)
    .find(span => span.attributes.some(attribute => (
      attribute.key === 'openjiuwen.trajectory.record.kind'
        && attribute.value.stringValue === 'inference'
    )));
  assert.ok(inferenceSpan);
  delete inferenceSpan.endTimeUnixNano;
  const identity = `${inferenceSpan.traceId}:${inferenceSpan.spanId}`;
  const snapshot = projectOtelTrajectory(records, {
    lifecycleByRecordId: new Map([[identity, 'running']]),
  });
  const assistant = cellsOf(snapshot).find(cell => cell.recordId === `${identity}:assistant`);
  const request = snapshot.requests?.find(candidate => candidate.status === 'running');

  assert.ok(assistant);
  assert.equal(assistant.status, 'running');
  assert.equal(assistant.timeSeconds, null);
  assert.equal(assistant.assistantMetrics.completedTime, null);
  assert.ok(request);
  assert.equal(request.completedAt, null);
});

function setDoubleAttribute(span, key, value) {
  const current = span.attributes.find(attribute => attribute.key === key);
  if (current === undefined) {
    span.attributes.push({ key, value: { doubleValue: value } });
    return;
  }
  current.value = { doubleValue: value };
}

function firstInferenceSpan(records) {
  return spansOf(records).find(span => span.attributes.some(attribute => (
    attribute.key === 'openjiuwen.trajectory.record.kind'
      && attribute.value.stringValue === 'inference'
  )));
}

test('assistant timing prefers time to first token over a framing-only first chunk', async () => {
  const records = await fixtureRecords('standard-records.json');
  const inferenceSpan = firstInferenceSpan(records);
  assert.ok(inferenceSpan);
  setDoubleAttribute(inferenceSpan, GEN_AI_ATTRIBUTES.GEN_AI_RESPONSE_TIME_TO_FIRST_CHUNK, 0.28);
  setDoubleAttribute(inferenceSpan, 'openjiuwen.gen_ai.response.time_to_first_token_ms', 4000);
  setDoubleAttribute(inferenceSpan, 'openjiuwen.gen_ai.response.time_to_first_byte_ms', 150);
  setIntAttribute(inferenceSpan, 'openjiuwen.request.retry_count', 1);
  const identity = `${inferenceSpan.traceId}:${inferenceSpan.spanId}`;

  const assistant = cellsOf(projectOtelTrajectory(records))
    .find(cell => cell.recordId === `${identity}:assistant`);

  assert.ok(assistant);
  const metrics = assistant.assistantMetrics;
  assert.equal(metrics.firstTokenTime - metrics.stepStartTime, 4000);
  assert.equal(metrics.firstByteTime - metrics.stepStartTime, 150);
  assert.equal(metrics.retryCount, 1);
});

test('assistant timing falls back to the first chunk when time to first token is absent', async () => {
  const records = await fixtureRecords('standard-records.json');
  const inferenceSpan = firstInferenceSpan(records);
  assert.ok(inferenceSpan);
  setDoubleAttribute(inferenceSpan, GEN_AI_ATTRIBUTES.GEN_AI_RESPONSE_TIME_TO_FIRST_CHUNK, 0.5);
  const identity = `${inferenceSpan.traceId}:${inferenceSpan.spanId}`;

  const assistant = cellsOf(projectOtelTrajectory(records))
    .find(cell => cell.recordId === `${identity}:assistant`);

  assert.ok(assistant);
  const metrics = assistant.assistantMetrics;
  assert.equal(metrics.firstTokenTime - metrics.stepStartTime, 500);
  assert.equal(metrics.firstByteTime, null);
  assert.equal(metrics.retryCount, null);
});

test('every inference keeps an independent request identity inside a shared step', async () => {
  const records = await fixtureRecords('agent-loop-records.json');
  for (const record of records) {
    for (const resource of record.resourceSpans) {
      for (const scope of resource.scopeSpans) {
        for (const span of scope.spans) {
          if (span.name === 'llm.call') {
            span.attributes.push({
              key: 'openjiuwen.inference.id',
              value: { stringValue: span.spanId },
            });
          }
          for (const attribute of span.attributes) {
            if (attribute.key !== 'openjiuwen.step.number') continue;
            attribute.value = { intValue: '1' };
          }
        }
      }
    }
  }
  const snapshot = projectOtelTrajectory(records);
  const assistants = cellsOf(snapshot).filter(cell => cell.kind === 'message');
  const requestIds = snapshot.requests?.map(request => request.recordId) ?? [];

  assert.equal(snapshot.turns[0].groups[0].title, 'Step 1');
  assert.equal(new Set(requestIds).size, requestIds.length);
  assert.ok(requestIds.every(recordId => typeof recordId === 'string'));
  assert.ok(requestIds.every(recordId => recordId.includes(':inference:')));
  assert.deepEqual(
    assistants.map(cell => cell.requestRecordId),
    requestIds,
  );

  const spans = spansOf(records);
  const secondInference = spans.find(span => span.spanId === '2000000000000002');
  const tool = spans.find(span => span.spanId === '3000000000000003');
  assert.ok(secondInference && tool);
  tool.parentSpanId = secondInference.spanId;
  const ownedSnapshot = projectOtelTrajectory(records);
  const ownedTool = cellsOf(ownedSnapshot).find(cell => cell.kind === 'tool');
  const owner = cellsOf(ownedSnapshot).find(cell => (
    cell.kind === 'message' && cell.recordId?.includes(secondInference.spanId)
  ));
  assert.ok(ownedTool && owner);
  assert.equal(ownedTool.requestRecordId, owner.requestRecordId);
});

function exceptionSpanEvent(attributes) {
  return {
    timeUnixNano: '1700000000000000000',
    name: 'exception',
    attributes: Object.entries(attributes).map(([key, value]) => ({
      key,
      value: { stringValue: value },
    })),
  };
}

async function errorProjection(spanId, { status, events }) {
  const records = await fixtureRecords('agent-loop-records.json');
  const span = spansOf(records).find(candidate => candidate.spanId === spanId);
  assert.ok(span, `expected span ${spanId} in fixture`);
  span.status = status;
  span.events = events;
  const snapshot = projectOtelTrajectory(records);
  const request = snapshot.requests?.find(candidate => (
    candidate.status === 'error' && candidate.error !== undefined
  ));
  const assistant = cellsOf(snapshot).find(cell => (
    cell.kind === 'message' && cell.recordId?.includes(spanId)
  ));
  return { snapshot, request, assistant };
}

test('a blank stream-timeout message falls back to the exception type', async () => {
  const { request, assistant } = await errorProjection('5000000000000005', {
    status: { code: 2, message: '' },
    events: [exceptionSpanEvent({
      'exception.message': '',
      'exception.type': 'TimeoutError',
      'exception.stacktrace': 'Traceback (most recent call last): ...',
    })],
  });

  assert.ok(request, 'failed request should carry an error reason');
  assert.equal(request.error, 'TimeoutError');
  assert.equal(assistant.isError, true);
  assert.equal(assistant.result, 'TimeoutError');
});

test('a recorded stream-timeout summary is shown verbatim', async () => {
  const summary = 'LLM stream timeout: stage=idle_chunk, timeout=60.0s, '
    + 'chunk_count=368, idle_elapsed=60.00s, total_elapsed=91.15s, model=GLM-5.3';
  const { request, assistant } = await errorProjection('5000000000000005', {
    status: { code: 2, message: summary },
    events: [exceptionSpanEvent({
      'exception.message': summary,
      'exception.type': 'TimeoutError',
      'exception.stacktrace': 'TimeoutError\n',
    })],
  });

  assert.equal(request.error, summary);
  assert.equal(assistant.result, summary);
});

test('a whitespace-only status message falls through to the exception reason', async () => {
  const { request } = await errorProjection('5000000000000005', {
    status: { code: 2, message: '   \n  ' },
    events: [exceptionSpanEvent({
      'exception.message': 'provider down',
      'exception.type': 'RuntimeError',
    })],
  });

  assert.ok(request);
  assert.equal(request.error, 'provider down');
});

test('the first informative exception message wins across multiple exception events', async () => {
  const { request } = await errorProjection('5000000000000005', {
    status: { code: 2, message: '' },
    events: [
      exceptionSpanEvent({ 'exception.message': '', 'exception.type': '' }),
      exceptionSpanEvent({ 'exception.message': 'provider down', 'exception.type': 'RuntimeError' }),
    ],
  });

  assert.ok(request);
  assert.equal(request.error, 'provider down');
});

test('without exception events the error.type attribute is the last fallback', async () => {
  const records = await fixtureRecords('agent-loop-records.json');
  const span = spansOf(records).find(candidate => candidate.spanId === '5000000000000005');
  assert.ok(span);
  span.status = { code: 2, message: '' };
  span.events = [];
  setStringAttribute(span, 'error.type', 'TimeoutError');

  const snapshot = projectOtelTrajectory(records);
  const request = snapshot.requests?.find(candidate => candidate.status === 'error');
  assert.ok(request);
  assert.equal(request.error, 'TimeoutError');
});

test('a HITL resume continues its turn across the trace boundary', () => {
  // The agent stops to ask (ask_user / permission / confirm); the answer comes
  // back as its own request and runs in its own trace, but the ReAct loop it
  // resumes is the same one, so both traces are one turn.
  const asked = v2Record({
    eventId: 'event-turn-asked',
    requestId: 'request-asked',
    sequence: 1,
    time: 1_000_000,
    traceId: '1'.repeat(32),
    turn: 4,
    turnId: 'turn-hitl',
    payload: contextCommit('window-asked', null, [
      contextMessage('message-asked', 'user', 'deploy it'),
    ], []),
  });
  const resumed = v2Record({
    eventId: 'event-turn-resumed',
    requestId: 'request-resumed',
    sequence: 2,
    time: 2_000_000,
    traceId: '2'.repeat(32),
    turn: 4,
    turnId: 'turn-hitl',
    payload: contextCommit('window-resumed', 'window-asked', [
      contextMessage('message-asked', 'user', 'deploy it'),
      contextMessage('message-answer', 'user', 'yes, go ahead'),
    ], [
      { op: 'insert', message_id: 'message-answer', index: 1, message: contextMessage('message-answer', 'user', 'yes, go ahead') },
    ]),
  });

  const snapshot = projectOtelTrajectory([asked, resumed]);

  assert.equal(snapshot.turns.length, 1);
  assert.equal(snapshot.turns[0].turn, 4);
});

test('distinct turn ids stay separate even when they claim one number', () => {
  // A session that lost its durable turn state restarts numbering, so two
  // distinct turns can both state number 1. The id is the identity, so they
  // stay apart; the number is shown as stated rather than rewritten to hide it.
  const first = v2Record({
    eventId: 'event-turn-first',
    requestId: 'request-first',
    sequence: 1,
    time: 1_000_000,
    traceId: '3'.repeat(32),
    turn: 1,
    turnId: 'turn-first',
    payload: contextCommit('window-first', null, [
      contextMessage('message-first', 'user', 'first ask'),
    ], []),
  });
  const second = v2Record({
    eventId: 'event-turn-second',
    requestId: 'request-second',
    sequence: 2,
    time: 2_000_000,
    traceId: '4'.repeat(32),
    turn: 1,
    turnId: 'turn-second',
    payload: contextCommit('window-second', null, [
      contextMessage('message-second', 'user', 'second ask'),
    ], []),
  });

  const snapshot = projectOtelTrajectory([first, second]);

  assert.equal(snapshot.turns.length, 2);
  assert.deepEqual(snapshot.turns.map(turn => turn.turn), [1, 1]);
});

function turnSpanRecord({ attributes, name, spanId, startTimeUnixNano, traceId }) {
  return {
    resourceSpans: [{
      scopeSpans: [{
        spans: [{
          traceId,
          spanId,
          name,
          startTimeUnixNano: String(startTimeUnixNano),
          endTimeUnixNano: String(startTimeUnixNano + 1_000),
          attributes,
        }],
      }],
    }],
  };
}

test('schema-v2 events in one shared trace land on the turns they state', () => {
  const traceId = '8'.repeat(32);
  const first = v2Record({
    eventId: 'event-shared-first',
    sequence: 1,
    traceId,
    turn: 1,
    turnId: 'member-turn-first',
    payload: contextCommit('window-shared-first', null, [
      contextMessage('message-shared-first', 'user', 'first task'),
    ], []),
  });
  const second = v2Record({
    eventId: 'event-shared-second',
    sequence: 2,
    traceId,
    turn: 2,
    turnId: 'member-turn-second',
    payload: contextCommit('window-shared-second', 'window-shared-first', [
      contextMessage('message-shared-first', 'user', 'first task'),
      contextMessage('message-shared-second', 'user', 'second task'),
    ], [
      { op: 'insert', message_id: 'message-shared-second', index: 1, message: contextMessage('message-shared-second', 'user', 'second task') },
    ]),
  });

  const snapshot = projectOtelTrajectory([first, second]);

  assert.deepEqual(snapshot.turns.map(turn => turn.turn), [1, 2]);
});

test('a team lane splits one shared trace into the member turns its spans state', () => {
  // A Team run keeps one trace for every member, and a member takes on several
  // turns inside it. Each round's spans state their own turn, and a span that
  // states none (a tool under the step) belongs to the turn of its ancestor.
  const traceId = '7'.repeat(32);
  const member = [
    v2Attribute('gen_ai.conversation.id', 'team-session'),
    v2Attribute('openjiuwen.execution.subject.id', 'team-member:team-session:alpha:researcher'),
    v2Attribute('openjiuwen.execution.subject.kind', 'team_member'),
  ];
  const memberRound = (index, turnId, startTimeUnixNano) => {
    const turn = [
      v2Attribute('openjiuwen.turn.id', turnId),
      v2Attribute('openjiuwen.turn.number', index, true),
    ];
    const roundSpanId = `a${index}`.padEnd(16, '0');
    const stepSpanId = `b${index}`.padEnd(16, '0');
    const round = turnSpanRecord({
      name: `agent.researcher.task_iteration.${index}`,
      spanId: roundSpanId,
      startTimeUnixNano,
      traceId,
      attributes: [...member, ...turn, v2Attribute('openjiuwen.trajectory.record.kind', 'agent')],
    });
    round.resourceSpans[0].scopeSpans[0].spans[0].parentSpanId = 'f'.repeat(16);
    const step = turnSpanRecord({
      name: 'agent.researcher.react_iteration.1',
      spanId: stepSpanId,
      startTimeUnixNano: startTimeUnixNano + 10,
      traceId,
      attributes: [
        ...member,
        ...turn,
        v2Attribute('openjiuwen.trajectory.record.kind', 'step'),
        v2Attribute('openjiuwen.step.number', 1, true),
      ],
    });
    step.resourceSpans[0].scopeSpans[0].spans[0].parentSpanId = roundSpanId;
    const inference = turnSpanRecord({
      name: 'llm.call',
      spanId: `c${index}`.padEnd(16, '0'),
      startTimeUnixNano: startTimeUnixNano + 20,
      traceId,
      attributes: [
        ...member,
        ...turn,
        v2Attribute('openjiuwen.trajectory.record.kind', 'inference'),
        v2Attribute('openjiuwen.step.number', 1, true),
        v2Attribute('openjiuwen.inference.id', `inference-round-${index}`),
        v2Attribute('gen_ai.output.messages', JSON.stringify([
          structuredMessage('assistant', `round ${index} answer`),
        ])),
      ],
    });
    inference.resourceSpans[0].scopeSpans[0].spans[0].parentSpanId = stepSpanId;
    // States no turn of its own: only its ancestry places it.
    const tool = turnSpanRecord({
      name: 'execute_tool search',
      spanId: `d${index}`.padEnd(16, '0'),
      startTimeUnixNano: startTimeUnixNano + 30,
      traceId,
      attributes: [
        ...member,
        v2Attribute('openjiuwen.trajectory.record.kind', 'tool'),
        v2Attribute('gen_ai.operation.name', 'execute_tool'),
        v2Attribute('gen_ai.tool.name', 'search'),
        v2Attribute('gen_ai.tool.call.result', `round ${index} result`),
        v2Attribute('openjiuwen.step.number', 1, true),
      ],
    });
    tool.resourceSpans[0].scopeSpans[0].spans[0].parentSpanId = stepSpanId;
    return [round, step, inference, tool];
  };

  const snapshot = projectOtelTrajectory([
    ...memberRound(1, 'member-turn-first', 1_000_000),
    ...memberRound(2, 'member-turn-second', 2_000_000),
  ]);

  assert.deepEqual(snapshot.turns.map(turn => turn.turn), [1, 2]);
  const cellText = turn => JSON.stringify(turn.groups.flatMap(group => group.cells));
  assert.match(cellText(snapshot.turns[0]), /round 1 answer/);
  assert.match(cellText(snapshot.turns[0]), /round 1 result/);
  assert.doesNotMatch(cellText(snapshot.turns[0]), /round 2/);
  assert.match(cellText(snapshot.turns[1]), /round 2 answer/);
  assert.match(cellText(snapshot.turns[1]), /round 2 result/);
});

test('a resumed tool rejoins the step the interrupt paused', () => {
  // The interrupt pauses step 4; the resume finishes that step's tool work in
  // its own trace, where no step span was reopened to take an id from. It must
  // land in step 4, not open a second "Step 4" beside it.
  const paused = turnSpanRecord({
    name: 'llm.call',
    spanId: 'aaaaaaaaaaaaaaa1',
    startTimeUnixNano: 1_000_000,
    traceId: '5'.repeat(32),
    attributes: [
      v2Attribute('gen_ai.conversation.id', 'session-resume'),
      v2Attribute('openjiuwen.trajectory.record.kind', 'inference'),
      v2Attribute('openjiuwen.turn.id', 'turn-paused'),
      v2Attribute('openjiuwen.turn.number', 3, true),
      v2Attribute('openjiuwen.step.number', 4, true),
      v2Attribute('openjiuwen.step.id', 'step-paused'),
      v2Attribute('openjiuwen.inference.id', 'inference-paused'),
      v2Attribute('gen_ai.output.messages', JSON.stringify([
        structuredMessage('assistant', 'checking with you first'),
      ])),
    ],
  });
  const replayed = turnSpanRecord({
    name: 'execute_tool search',
    spanId: 'bbbbbbbbbbbbbbb1',
    startTimeUnixNano: 5_000_000,
    traceId: '6'.repeat(32),
    attributes: [
      v2Attribute('gen_ai.conversation.id', 'session-resume'),
      v2Attribute('openjiuwen.trajectory.record.kind', 'tool'),
      v2Attribute('gen_ai.operation.name', 'execute_tool'),
      v2Attribute('gen_ai.tool.name', 'search'),
      v2Attribute('gen_ai.tool.call.id', 'call-resumed'),
      v2Attribute('openjiuwen.turn.id', 'turn-paused'),
      v2Attribute('openjiuwen.turn.number', 3, true),
      v2Attribute('openjiuwen.step.number', 4, true),
      v2Attribute('openjiuwen.step.id', 'step-paused'),
    ],
  });

  const snapshot = projectOtelTrajectory([paused, replayed]);

  assert.equal(snapshot.turns.length, 1);
  assert.deepEqual(snapshot.turns[0].groups.map(group => group.title), ['Step 4']);
});

test('a tool result is the tool message the model read, with the invocation return kept raw', () => {
  // The real shape of a bash call: the invocation returns a structured result,
  // and the harness renders only its content into the tool message the model
  // reads. Reading the raw return as the model's view misleads, so the Result
  // is the tool message and the raw return sits beside it.
  const traceId = '4'.repeat(32);
  const rawReturn = '{"success": true, "data": {"content": "Command: pwd\\nStdout: /tmp"}}';
  const modelView = 'Command: pwd\nStdout: /tmp';
  const toolSpan = (spanId, name, callId, result) => turnSpanRecord({
    name: `execute_tool ${name}`,
    spanId,
    startTimeUnixNano: 2_000_000,
    traceId,
    attributes: [
      v2Attribute('gen_ai.conversation.id', 'session-v2'),
      v2Attribute('openjiuwen.trajectory.record.kind', 'tool'),
      v2Attribute('gen_ai.operation.name', 'execute_tool'),
      v2Attribute('gen_ai.tool.name', name),
      ...(callId === undefined ? [] : [v2Attribute('gen_ai.tool.call.id', callId)]),
      v2Attribute('gen_ai.tool.call.result', result),
      v2Attribute('openjiuwen.turn.number', 1, true),
      v2Attribute('openjiuwen.step.number', 1, true),
    ],
  });
  const user = contextMessage('user-1', 'user', 'where am I');
  const toolMessage = {
    ...contextMessage('tool-1', 'tool', modelView, 'harness_internal'),
    tool_call_id: 'call-bash',
  };
  const baseline = v2Record({
    eventId: 'event-tool-baseline',
    sequence: 1,
    traceId,
    payload: contextCommit('window-1', null, [user], []),
  });
  const withToolResult = v2Record({
    eventId: 'event-tool-result',
    sequence: 2,
    traceId,
    payload: contextCommit('window-2', 'window-1', [user, toolMessage], [
      { op: 'insert', message_id: toolMessage.message_id, index: 1, message: toolMessage },
    ]),
  });
  // A later rewrite of the same message, such as a compaction trimming it,
  // does not change what the model read when it acted on the result.
  const trimmed = { ...toolMessage, content: '[trimmed]' };
  const rewritten = v2Record({
    eventId: 'event-tool-trimmed',
    sequence: 3,
    traceId,
    payload: contextCommit('window-3', 'window-2', [user, trimmed], [
      { op: 'replace', message_id: toolMessage.message_id, index: 1, message: trimmed },
    ]),
  });
  const records = [
    baseline,
    withToolResult,
    rewritten,
    toolSpan('ccccccccccccccc1', 'bash', 'call-bash', rawReturn),
    // A Team member's tool span names no call id, so no tool message can be
    // joined to it and it has only its raw return.
    toolSpan('ccccccccccccccc2', 'write_file', undefined, 'success=True data={}'),
  ];

  const reduction = createTrajectoryV2Reducer().apply(records.slice(0, 3));
  assert.equal(reduction.subjects.get('main').modelToolResults.get('call-bash'), modelView);

  const tools = cellsOf(projectOtelTrajectory(records)).filter(cell => cell.kind === 'tool');
  const bash = tools.find(cell => cell.text.startsWith('bash'));
  assert.equal(bash.outputDetail, modelView);
  assert.deepEqual(JSON.parse(bash.rawOutputDetail), JSON.parse(rawReturn));
  assert.equal(bash.result, modelView);
  const writeFile = tools.find(cell => cell.text.startsWith('write_file'));
  assert.equal(writeFile.outputDetail, undefined);
  assert.equal(writeFile.rawOutputDetail, 'success=True data={}');
  assert.equal(writeFile.result, 'success=True data={}');
});

test('schema-v2 rebuilds a window from a delta-only commit', () => {
  // Only the baseline states a complete window; every later commit carries its
  // change alone and the reader applies it onto the chain it already holds.
  const one = contextMessage('one', 'user', 'one');
  const two = contextMessage('two', 'user', 'two');
  const baseline = v2Record({
    eventId: 'event-1',
    sequence: 1,
    payload: contextCommit('window-1', null, [one], []),
  });
  const deltaOnly = v2Record({
    eventId: 'event-2',
    sequence: 2,
    payload: contextCommit('window-2', 'window-1', undefined, [
      { op: 'insert', message_id: 'two', index: 1, message: two },
    ]),
  });

  const projected = projectOtelTrajectory([baseline, deltaOnly], {
    v2Reducer: createTrajectoryV2Reducer(),
  });

  assert.deepEqual(cellsOf(projected).map(cell => cell.text), ['one', 'two']);
  assert.deepEqual(projected.diagnostics ?? [], []);
});

test('schema-v2 reports a delta-only commit whose base was never read', () => {
  // Without a stated window and without the base it applies onto, the chain is
  // broken here and the commit cannot be rendered.
  const two = contextMessage('two', 'user', 'two');
  const orphan = v2Record({
    eventId: 'event-2',
    sequence: 2,
    payload: contextCommit('window-2', 'never-read', undefined, [
      { op: 'insert', message_id: 'two', index: 0, message: two },
    ]),
  });

  const projected = projectOtelTrajectory([orphan], {
    v2Reducer: createTrajectoryV2Reducer(),
  });

  assert.deepEqual(cellsOf(projected).map(cell => cell.text), []);
  assert.ok((projected.diagnostics ?? []).some(item => item.code === 'v2.missing_base_window'));
});

function compactionAttemptRecord({
  sequence,
  compactionNumber,
  failed,
  turnId = 'turn-compaction-attempts',
  stepId = 'step-compaction-attempts',
  subjectId = 'main',
  traceId = '77777777777777777777777777777777',
}) {
  const time = sequence * 1_000_000;
  const attributes = [
    v2Attribute('gen_ai.operation.name', 'chat'),
    v2Attribute('gen_ai.conversation.id', 'session-compaction'),
    v2Attribute('openjiuwen.trajectory.record.kind', 'inference'),
    v2Attribute('openjiuwen.request.purpose', 'compaction'),
    v2Attribute('openjiuwen.compaction.number', compactionNumber, true),
    v2Attribute('openjiuwen.context.operation.id', `operation-${compactionNumber}`),
    v2Attribute('openjiuwen.execution.subject.id', subjectId),
    v2Attribute('openjiuwen.execution.subject.request.number', sequence, true),
    v2Attribute('openjiuwen.request.number', sequence, true),
    v2Attribute('openjiuwen.turn.id', turnId),
    v2Attribute('openjiuwen.step.id', stepId),
    v2Attribute('openjiuwen.step.number', 4, true),
    v2Attribute('openjiuwen.inference.id', `inference-compaction-${sequence}`),
  ];
  return {
    resourceSpans: [{
      scopeSpans: [{
        spans: [{
          traceId,
          spanId: String(sequence).padStart(16, '0'),
          name: 'chat',
          startTimeUnixNano: String(time),
          endTimeUnixNano: String(time + 1),
          attributes,
          status: failed
            ? { code: 2, message: "Error code: 429 - {'error': {'code': '429'}}" }
            : { code: 1 },
        }],
      }],
    }],
  };
}

test('every attempt of one compaction is shown under its own numbered group', () => {
  // The real shape behind a request number that appeared to skip: one
  // compaction the provider throttled four times before it succeeded.
  const records = [1, 2, 3, 4, 5].map(sequence => compactionAttemptRecord({
    sequence,
    compactionNumber: 2,
    failed: sequence < 5,
  }));
  const snapshot = projectOtelTrajectory(records);

  const groups = snapshot.turns.flatMap(turn => turn.groups)
    .filter(group => group.title.startsWith('Compaction'));
  assert.equal(groups.length, 1);
  assert.equal(groups[0].title, 'Compaction #2');
  // All five attempts survive; showing only the last one is what hid the
  // retries and made the surrounding request numbers look discontinuous.
  assert.equal(groups[0].cells.length, 5);
  assert.deepEqual(groups[0].cells.map(cell => cell.isError === true), [
    true, true, true, true, false,
  ]);
  // An attempt is a model call, not a reply: it marks its own request and
  // takes no assistant row.
  assert.ok(groups[0].cells.every(cell => cell.kind === 'compacted' && cell.requestOnly === true));
  assert.equal(new Set(groups[0].cells.map(cell => cell.requestRecordId)).size, 5);
  // Each request keeps its raw record for the request detail.
  const compactionRequests = snapshot.requests.filter(request => request.purpose === 'compaction');
  assert.equal(compactionRequests.length, 5);
  assert.ok(compactionRequests.every(request => typeof request.traceDetail === 'object'));
});

function withoutTurn(record) {
  for (const span of spansOf([record])) {
    span.attributes = span.attributes.filter(attribute => (
      attribute.key !== 'openjiuwen.turn.number' && attribute.key !== 'openjiuwen.turn.id'
    ));
  }
  return record;
}

test('a manual compaction shows between the turns it ran between, and its context opens the next turn', () => {
  // The real shape of a manual /compact between two chat turns: its run
  // names no turn, makes no conversational model call, and commits the window
  // its summary produced. It takes no turn number: its attempts and outcome
  // show between the turns, and the checkpoint it inserted shows at the start
  // of the next turn, where the model first reads it.
  const chatTrace = 'abababababababababababababababab';
  const compactTrace = '77777777777777777777777777777777';
  const nextTrace = 'cdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd';
  const user = contextMessage('message-user-1', 'user', 'first question');
  const memory = contextMessage(
    'message-memory',
    'user',
    '<memory_block_round>summary</memory_block_round>',
    'harness_internal',
  );
  const next = contextMessage('message-user-2', 'user', 'next question');
  const modelRequests = [{ request_id: 'request-compaction', inference_id: 'inference-compaction-2' }];

  const firstInference = legacyInferenceRecord({
    output: 'first answer',
    requestNumber: 1,
    spanId: 'a'.repeat(16),
    startTimeUnixNano: 1_000_000,
    stepId: 'step-chat-1',
    stepNumber: 1,
  });
  const firstCommit = v2Record({
    eventId: 'event-chat-1',
    sequence: 1,
    traceId: chatTrace,
    inferenceId: 'a'.repeat(16),
    turn: 1,
    payload: contextCommit('window-1', null, [user], []),
  });
  const attempt = withoutTurn(compactionAttemptRecord({
    sequence: 2,
    compactionNumber: 1,
    failed: false,
    traceId: compactTrace,
  }));
  const completed = withoutTurn(v2Record({
    eventId: 'event-manual-compaction',
    eventKind: 'compaction.completed',
    sequence: 2,
    time: 3_000_000,
    traceId: compactTrace,
    payload: {
      operation_id: 'operation-1',
      status: 'completed',
      model_requests: modelRequests,
      summary: 'Compressed 2 -> 1 messages',
      compact_summary: '<memory_block_round>summary</memory_block_round>',
    },
  }));
  const compactionCommit = withoutTurn(v2Record({
    eventId: 'event-manual-compaction-window',
    sequence: 3,
    time: 3_000_001,
    traceId: compactTrace,
    inferenceId: 'agent-run-span',
    payload: {
      ...contextCommit('window-2', 'window-1', [memory], [
        { op: 'remove', message_id: user.message_id, index: 0 },
        { op: 'insert', message_id: memory.message_id, index: 0, message: memory },
      ]),
      request_purpose: 'compaction',
      transition_kind: 'compaction',
      caused_by_operation_id: 'operation-1',
      input_window_id: 'window-1',
      output_window_id: 'window-2',
      model_requests: modelRequests,
    },
  }));
  const nextInference = legacyInferenceRecord({
    output: 'next answer',
    requestNumber: 3,
    spanId: 'c'.repeat(16),
    startTimeUnixNano: 4_000_000,
    stepId: 'step-chat-2',
    stepNumber: 1,
  });
  spansOf([nextInference])[0].traceId = nextTrace;
  setIntAttribute(spansOf([nextInference])[0], 'openjiuwen.turn.number', 2);
  const nextCommit = v2Record({
    eventId: 'event-chat-2',
    sequence: 4,
    traceId: nextTrace,
    inferenceId: 'c'.repeat(16),
    turn: 2,
    payload: contextCommit('window-3', 'window-2', [memory, next], [
      { op: 'insert', message_id: next.message_id, index: 1, message: next },
    ]),
  });

  const snapshot = projectOtelTrajectory([
    nextCommit, nextInference, compactionCommit, completed, attempt, firstCommit, firstInference,
  ]);

  assert.deepEqual(snapshot.diagnostics ?? [], []);
  // The chat turns keep their own numbering; the compaction takes none.
  assert.deepEqual(snapshot.turns.map(turn => turn.turn), [1, null, 2]);
  const between = snapshot.turns[1];
  assert.deepEqual(between.groups.map(group => group.title), ['Compaction #1']);
  // The COMPACTED outcome marks the compaction's model request; the request
  // itself takes no assistant row.
  assert.deepEqual(between.groups[0].cells.map(cell => cell.kind), ['compacted']);
  assert.equal(
    between.groups[0].cells[0].requestRecordId,
    `${compactTrace}:inference:inference-compaction-2`,
  );
  const nextTurnInputs = snapshot.turns[2].groups
    .flatMap(group => group.cells)
    .filter(cell => cell.kind !== 'message')
    .map(cell => [cell.kind, cell.text]);
  assert.deepEqual(nextTurnInputs, [
    ['context', '<memory_block_round>summary</memory_block_round>'],
    ['user', 'next question'],
  ]);
});

test('a compaction inside a conversation turn still follows that turn between turns', () => {
  const trace = 'abababababababababababababababab';
  const inference = legacyInferenceRecord({
    output: 'answer',
    requestNumber: 1,
    spanId: 'a'.repeat(16),
    startTimeUnixNano: 1_000_000,
    stepId: 'step-chat-1',
    stepNumber: 1,
  });
  const attempt = compactionAttemptRecord({
    sequence: 5,
    compactionNumber: 1,
    failed: false,
    traceId: trace,
  });

  const snapshot = projectOtelTrajectory([attempt, inference]);

  assert.deepEqual(
    snapshot.turns.map(turn => [turn.turn, turn.groups.map(group => group.title)]),
    [[1, ['Step 1']], [null, ['Compaction #1']]],
  );
});

test('each compaction of one manual run is its own group marking its own request', () => {
  // The real shape of a manual /compact that ran two processors back to back:
  // two operations, each with one model call and one outcome. They used to
  // share one group as "Attempt 1" and "Attempt 2" assistant rows, and only
  // the group's first row marked a request.
  const trace = '77777777777777777777777777777777';
  const records = [
    [1, 2, 'Compressed 103 -> 92 messages'],
    [2, 3, 'Compressed 92 -> 8 messages'],
  ].flatMap(([compactionNumber, sequence, summary]) => [
    withoutTurn(compactionAttemptRecord({
      sequence,
      compactionNumber,
      failed: false,
      traceId: trace,
    })),
    withoutTurn(v2Record({
      eventId: `event-compaction-${compactionNumber}`,
      eventKind: 'compaction.completed',
      sequence: compactionNumber,
      time: sequence * 1_000_000 + 500_000,
      traceId: trace,
      payload: {
        operation_id: `operation-${compactionNumber}`,
        status: 'completed',
        model_requests: [{ request_id: `request-${sequence}`, inference_id: `inference-compaction-${sequence}` }],
        summary,
        compact_summary: `summary ${compactionNumber}`,
      },
    })),
  ]);

  const snapshot = projectOtelTrajectory(records);

  assert.deepEqual(snapshot.turns.map(turn => turn.turn), [null]);
  const groups = snapshot.turns[0].groups;
  assert.deepEqual(groups.map(group => group.title), ['Compaction #1', 'Compaction #2']);
  assert.deepEqual(groups.map(group => group.cells.map(cell => [cell.kind, cell.requestRecordId])), [
    [['compacted', `${trace}:inference:inference-compaction-2`]],
    [['compacted', `${trace}:inference:inference-compaction-3`]],
  ]);
});

test('a compaction still groups when its number is absent', () => {
  const records = [compactionAttemptRecord({ sequence: 1, compactionNumber: 0, failed: false })];
  const snapshot = projectOtelTrajectory(records);
  const groups = snapshot.turns.flatMap(turn => turn.groups)
    .filter(group => group.title.startsWith('Compaction'));

  assert.equal(groups.length, 1);
  assert.equal(groups[0].title, 'Compaction');
});

test('content the store no longer holds is told apart from a silent model', () => {
  const spanId = 'f'.repeat(16);
  const traceId = 'abababababababababababababababab';
  const record = legacyInferenceRecord({
    output: 'never rebuilt',
    requestNumber: 1,
    spanId,
    startTimeUnixNano: 1_000_000,
    stepId: 'step-1',
    stepNumber: 1,
  });
  // What storage leaves behind when the content a record refers to is gone:
  // the reference itself, which no reader can turn back into messages.
  const attributes = record.resourceSpans[0].scopeSpans[0].spans[0].attributes;
  const output = attributes.find(entry => entry.key === 'gen_ai.output.messages');
  output.value = { stringValue: `@oj-seq:1:${'a'.repeat(64)}:1` };

  const messageText = snapshot => cellsOf(snapshot)
    .filter(cell => cell.kind === 'message')
    .map(cell => cell.text);

  const silent = messageText(projectOtelTrajectory([record]));
  const expired = messageText(projectOtelTrajectory([record], {
    unresolvedAttributesByRecordId: new Map([
      [`${traceId}:${spanId}`, ['gen_ai.output.messages']],
    ]),
  }));

  assert.ok(silent.includes('No output content'), `got ${JSON.stringify(silent)}`);
  assert.ok(
    expired.includes('Output content is no longer stored'),
    `got ${JSON.stringify(expired)}`,
  );
});

test('an inference rebuilt without its request is told apart from a silent model', () => {
  const record = legacyInferenceRecord({
    output: 'never rebuilt',
    requestNumber: 1,
    spanId: 'e'.repeat(16),
    startTimeUnixNano: 1_000_000,
    stepId: 'step-1',
    stepNumber: 1,
  });
  // A harness whose request logs never arrived reports the reply alone; here
  // it had not yet seen any of the reply's content.
  const attributes = record.resourceSpans[0].scopeSpans[0].spans[0].attributes;
  const output = attributes.find(entry => entry.key === 'gen_ai.output.messages');
  output.value = { stringValue: JSON.stringify([{ role: 'assistant', parts: [] }]) };
  attributes.push({ key: 'openjiuwen.inference.input_observed', value: { boolValue: false } });

  const assistant = cellsOf(projectOtelTrajectory([record])).find(cell => cell.kind === 'message');

  assert.equal(assistant.text, 'Output not observed (request logs did not arrive)');
  assert.equal(assistant.assistantMetrics.inputObserved, false);
});

test('a resumed run does not present the messages it resumed with as newly said', () => {
  // A restart commits a baseline: the whole window, not the change. Every
  // message the run resumed with is in it, so without comparing against the
  // epoch before, the user sees their old messages again next to the new one.
  const askedBefore = {
    ...contextMessage('msg-first', 'user', 'the first thing asked'),
    source_kind: 'query',
  };
  const askedNow = {
    ...contextMessage('msg-second', 'user', askedBefore.content),
    source_kind: 'query',
  };
  const records = [
    v2Record({
      eventId: 'event-1',
      sequence: 1,
      sequenceEpoch: 'epoch-1',
      turn: 1,
      payload: contextCommit('window-1', null, [askedBefore], []),
    }),
    v2Record({
      eventId: 'event-2',
      sequence: 1,
      sequenceEpoch: 'epoch-2',
      turn: 2,
      payload: contextCommit('window-2', null, [askedBefore, askedNow], []),
    }),
  ];

  const snapshot = projectOtelTrajectory(records);
  const userMessageIds = cellsOf(snapshot)
    .filter(cell => cell.kind === 'user')
    .map(cell => cell.messageSource.messageId);

  // Each message appears once. Presenting the baseline as all-new would show
  // the first one twice, which is what a reader saw after every restart.
  assert.deepEqual(userMessageIds, ['msg-first', 'msg-second']);
});

test('tool payload unwraps a recorded invocation signature to the model arguments', async () => {
  const records = await fixtureRecords('agent-loop-records.json');
  const tool = spansOf(records).find(span => span.name === 'tool.search');
  assert.ok(tool);
  setStringAttribute(
    tool,
    'gen_ai.tool.call.arguments',
    '[[{"command":"pwd","description":"show cwd"}],{"session":"session:legacy"}]',
  );

  const cell = cellsOf(projectOtelTrajectory(records)).find(candidate => candidate.kind === 'tool');
  assert.ok(cell);
  assert.deepEqual(JSON.parse(cell.inputDetail), { command: 'pwd', description: 'show cwd' });
});

test('tool payload stays as recorded when the wrapper is not an invocation signature', async () => {
  const records = await fixtureRecords('agent-loop-records.json');
  const tool = spansOf(records).find(span => span.name === 'tool.search');
  assert.ok(tool);
  setStringAttribute(
    tool,
    'gen_ai.tool.call.arguments',
    '[[{"command":"pwd"}],{"user":"u1"}]',
  );

  const cell = cellsOf(projectOtelTrajectory(records)).find(candidate => candidate.kind === 'tool');
  assert.ok(cell);
  assert.deepEqual(JSON.parse(cell.inputDetail), [[{ command: 'pwd' }], { user: 'u1' }]);
});

test('a turn that failed before its first model call is still drawn, with its reason', () => {
  // An external CLI member throttled at the gateway never reaches a model
  // call, so the turn records nothing but the span it ran on. Dropping it
  // left the turn numbers around it skipping, with no sign a turn had run.
  const traceId = '5'.repeat(32);
  const member = [
    v2Attribute('gen_ai.conversation.id', 'team-session'),
    v2Attribute('openjiuwen.execution.subject.id', 'team-member:team-session:alpha:codex-coder'),
    v2Attribute('openjiuwen.execution.subject.kind', 'team_member'),
  ];
  const failed = turnSpanRecord({
    name: 'invoke_agent Codex',
    spanId: 'a1'.padEnd(16, '0'),
    startTimeUnixNano: 1_000_000_000,
    traceId,
    attributes: [
      ...member,
      v2Attribute('openjiuwen.turn.id', 'turn-failed'),
      v2Attribute('openjiuwen.turn.number', 1, true),
      v2Attribute('openjiuwen.trajectory.record.kind', 'turn'),
      v2Attribute('openjiuwen.trace.root', 'true'),
      v2Attribute('gen_ai.operation.name', 'invoke_agent'),
      v2Attribute('openjiuwen.span.input', '<team-inbound from="team-leader">start</team-inbound>'),
    ],
  });
  failed.resourceSpans[0].scopeSpans[0].spans[0].status = {
    code: 2,
    message: 'exceeded retry limit, last status: 429 Too Many Requests',
  };
  const answered = turnSpanRecord({
    name: 'llm.call',
    spanId: 'b2'.padEnd(16, '0'),
    startTimeUnixNano: 2_000_000_000,
    traceId,
    attributes: [
      ...member,
      v2Attribute('openjiuwen.turn.id', 'turn-answered'),
      v2Attribute('openjiuwen.turn.number', 2, true),
      v2Attribute('openjiuwen.trajectory.record.kind', 'inference'),
      v2Attribute('openjiuwen.step.number', 1, true),
      v2Attribute('openjiuwen.inference.id', 'inference-answered'),
      v2Attribute('gen_ai.output.messages', JSON.stringify([structuredMessage('assistant', 'done')])),
    ],
  });

  const snapshot = projectOtelTrajectory([failed, answered]);

  assert.deepEqual(snapshot.turns.map(turn => turn.turn), [1, 2]);
  const cells = snapshot.turns[0].groups.flatMap(group => group.cells);
  assert.deepEqual(cells.map(cell => cell.kind), ['user', 'message']);
  assert.equal(cells[0].text, '<team-inbound from="team-leader">start</team-inbound>');
  assert.equal(cells[1].status, 'error');
  assert.equal(cells[1].text, 'exceeded retry limit, last status: 429 Too Many Requests');
});

test('a turn that answered and then failed shows the failure after what it did', () => {
  // The call the gateway throttled produced no response body, so nothing was
  // reported for it and no row of this turn carries the failure. A native run
  // states it on the record that hit it; an external CLI states it only on the
  // span the turn ran on, which opened with the turn — so the row belongs at
  // the end, not ahead of everything the turn went on to do.
  const traceId = '6'.repeat(32);
  const member = [
    v2Attribute('gen_ai.conversation.id', 'team-session'),
    v2Attribute('openjiuwen.execution.subject.id', 'team-member:team-session:alpha:codex-coder'),
    v2Attribute('openjiuwen.execution.subject.kind', 'team_member'),
    v2Attribute('openjiuwen.turn.id', 'turn-throttled'),
    v2Attribute('openjiuwen.turn.number', 1, true),
  ];
  const answered = turnSpanRecord({
    name: 'llm.call',
    spanId: 'c1'.padEnd(16, '0'),
    startTimeUnixNano: 1_000_000_000,
    traceId,
    attributes: [
      ...member,
      v2Attribute('openjiuwen.trajectory.record.kind', 'inference'),
      v2Attribute('openjiuwen.step.number', 1, true),
      v2Attribute('openjiuwen.inference.id', 'inference-throttled'),
      v2Attribute('gen_ai.output.messages', JSON.stringify([structuredMessage('assistant', 'on it')])),
    ],
  });
  const round = turnSpanRecord({
    name: 'invoke_agent Codex',
    spanId: 'c2'.padEnd(16, '0'),
    startTimeUnixNano: 900_000_000,
    traceId,
    attributes: [
      ...member,
      v2Attribute('openjiuwen.trajectory.record.kind', 'turn'),
      v2Attribute('openjiuwen.trace.root', 'true'),
      v2Attribute('gen_ai.operation.name', 'invoke_agent'),
      v2Attribute('openjiuwen.span.input', '<team-inbound from="team-leader">start</team-inbound>'),
    ],
  });
  const roundSpan = round.resourceSpans[0].scopeSpans[0].spans[0];
  roundSpan.endTimeUnixNano = String(3_000_000_000);
  roundSpan.status = { code: 2, message: 'exceeded retry limit, last status: 429 Too Many Requests' };

  const cells = cellsOf(projectOtelTrajectory([round, answered]));

  const failure = cells[cells.length - 1];
  assert.equal(failure.status, 'error');
  assert.equal(failure.text, 'exceeded retry limit, last status: 429 Too Many Requests');
  // The turn already shows what it was handed, on the call that read it.
  assert.equal(cells.filter(cell => cell.text.startsWith('<team-inbound')).length, 0);
});

function recordingJsonParse(run) {
  const parsed = [];
  const original = JSON.parse;
  JSON.parse = function recordedParse(text, reviver) {
    parsed.push(text);
    return original.call(this, text, reviver);
  };
  try {
    run();
  } finally {
    JSON.parse = original;
  }
  return parsed;
}

test('a span that no model call reads never parses the request it restates', () => {
  const history = JSON.stringify([structuredMessage('user', 'restated history only')]);
  const tools = JSON.stringify([{ name: 'restated_tool_only', parameters: {} }]);
  const instructions = JSON.stringify([{ type: 'text', content: 'restated instructions only' }]);
  const record = {
    resourceSpans: [{
      scopeSpans: [{
        spans: [{
          traceId: 'cdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd',
          spanId: '0000000000000001',
          name: 'execute_tool bash',
          startTimeUnixNano: '1000',
          endTimeUnixNano: '2000',
          attributes: [
            v2Attribute('gen_ai.conversation.id', 'lazy-session'),
            v2Attribute('gen_ai.tool.name', 'bash'),
            v2Attribute('gen_ai.input.messages', history),
            v2Attribute('gen_ai.tool.definitions', tools),
            v2Attribute('gen_ai.system_instructions', instructions),
          ],
        }],
      }],
    }],
  };

  const parsed = recordingJsonParse(() => projectOtelTrajectory([record]));

  assert.equal(parsed.includes(history), false);
  assert.equal(parsed.includes(tools), false);
  assert.equal(parsed.includes(instructions), false);
});

test('model calls restating the same tool list parse it once', () => {
  const tools = JSON.stringify([{
    name: 'shared_tool_list_probe',
    description: 'stated by every call',
    parameters: { type: 'object' },
  }]);
  const records = [1, 2].map(requestNumber => {
    const record = legacyInferenceRecord({
      output: `answer ${requestNumber}`,
      requestNumber,
      spanId: `000000000000000${requestNumber}`,
      startTimeUnixNano: requestNumber * 10_000,
      stepId: `step-${requestNumber}`,
      stepNumber: requestNumber,
    });
    setStringAttribute(spansOf([record])[0], 'gen_ai.tool.definitions', tools);
    return record;
  });

  const parsed = recordingJsonParse(() => projectOtelTrajectory(records));

  assert.equal(parsed.filter(text => text === tools).length, 1);
});

test('projecting a schema-v2 record never reads an attribute it does not use', () => {
  // A value stated by reference assembles its whole history on each read;
  // looking up the event kind or subject must not read every other value.
  let reads = 0;
  const restated = {};
  Object.defineProperty(restated, 'stringValue', {
    enumerable: true,
    get: () => {
      reads += 1;
      return '[]';
    },
  });
  const record = v2Record({
    eventId: 'event-restated',
    sequence: 1,
    payload: contextCommit('window-restated', null, [
      contextMessage('m1', 'user', 'hello', 'external_user'),
    ], []),
  });
  spansOf([record])[0].attributes.push({ key: 'openjiuwen.test.restated', value: restated });

  projectOtelTrajectory([record], { v2Reducer: createTrajectoryV2Reducer() });

  assert.equal(reads, 0);
});


function goalRequest(sequence, purpose, answer, { failed = false, subjectId = 'leader', attempt = 1 } = {}) {
  const record = compactionAttemptRecord({ sequence, compactionNumber: 0, failed, subjectId });
  const span = spansOf([record])[0];
  setStringAttribute(span, 'openjiuwen.request.purpose', purpose);
  setStringAttribute(span, 'openjiuwen.goal.id', 'goal-1');
  span.attributes.push(v2Attribute('openjiuwen.goal.attempt.number', attempt, true));
  setStringAttribute(span, 'openjiuwen.goal.assessment.id', `assessment-${sequence}`);
  setStringAttribute(span, 'openjiuwen.goal.strategy', 'hybrid');
  setStringAttribute(span, 'gen_ai.system_instructions', JSON.stringify([{ type: 'text', content: purpose === 'goal_assessment' ? 'ASSESSOR ONLY' : 'EXECUTOR ONLY' }]));
  setStringAttribute(span, 'gen_ai.input.messages', JSON.stringify([{ role: 'user', parts: [{ type: 'text', content: purpose === 'goal_assessment' ? 'judge the work' : 'deliver the work' }] }]));
  setStringAttribute(span, 'gen_ai.output.messages', JSON.stringify([{ role: 'assistant', parts: [{ type: 'text', content: answer }] }]));
  span.attributes.push(v2Attribute('gen_ai.usage.input_tokens', 11, true));
  span.attributes.push(v2Attribute('gen_ai.usage.output_tokens', 3, true));
  return record;
}

test('goal assessor has its own request and input baseline without entering execution steps', () => {
  const before = goalRequest(1, 'assistant', 'first output');
  const assessment = goalRequest(2, 'goal_assessment', '{"status":"continue","evidence":"missing report"}');
  const after = goalRequest(3, 'assistant', 'report delivered');
  const snapshot = projectOtelTrajectory([before, assessment, after]);
  const main = cellsOf(snapshot);
  assert.equal(snapshot.requests.length, 2);
  assert.ok(main.some(cell => cell.text === 'first output'));
  assert.ok(main.some(cell => cell.text === 'report delivered'));
  assert.ok(!main.some(cell => (cell.text ?? '').includes('ASSESSOR ONLY')));
  assert.ok(!main.some(cell => (cell.text ?? '').includes('missing report')));
  assert.ok(snapshot.turns[0].groups.some(group => group.title.includes('Goal #1')));
  assert.equal(snapshot.goalAssessments.length, 1);
  const isolated = snapshot.goalAssessments[0];
  assert.equal(isolated.result, 'continue');
  assert.equal(isolated.attempt, 1);
  assert.equal(isolated.goalId, 'goal-1');
  assert.equal(isolated.strategy, 'hybrid');
  assert.equal(isolated.request.purpose, 'goal_assessment');
  assert.ok(isolated.request.traceDetail);
  assert.ok(cellsOf(isolated).some(cell => (cell.text ?? '').includes('ASSESSOR ONLY')));
  assert.ok(cellsOf(isolated).some(cell => (cell.text ?? '').includes('missing report')));
  assert.equal(isolated.request.usage.input, 11);
  assert.equal(isolated.request.usage.output, 3);
});

test('multiple goal rounds and failed evaluator requests remain isolated on replay', () => {
  const records = [
    goalRequest(1, 'assistant', 'work'),
    goalRequest(2, 'goal_assessment', '{"status":"continue","evidence":"more work"}'),
    goalRequest(3, 'assistant', 'more work done', { attempt: 2 }),
    goalRequest(4, 'goal_assessment', '', { failed: true, attempt: 2 }),
    goalRequest(5, 'goal_assessment', '{"status":"complete","evidence":"all done"}', { attempt: 2 }),
  ];
  const projector = createTrajectoryV2Reducer();
  projectOtelTrajectory(records.slice(0, 3), { v2Reducer: projector });
  const live = projectOtelTrajectory(records, { v2Reducer: projector });
  const replay = projectOtelTrajectory(records);
  assert.deepEqual(live, replay);
  assert.equal(live.requests.length, 2);
  assert.equal(live.goalAssessments.length, 3);
  assert.equal(live.goalAssessments[1].request.status, 'error');
  assert.equal(live.goalAssessments[2].result, 'complete');
});
