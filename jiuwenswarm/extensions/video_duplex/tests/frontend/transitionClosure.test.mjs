import assert from 'node:assert/strict';
import test from 'node:test';
import { loadModules } from './testSupport.mjs';

const { DuplexFailureState, DUPLEX_STATES, DUPLEX_FAILURE_RULES } = await loadModules(['duplexFailure.ts']);

test('every registered failure operation has a valid successor or an explicit confirmation path', () => {
  for (const [domain, rules] of Object.entries(DUPLEX_FAILURE_RULES)) {
    for (const [operation, rule] of Object.entries(rules)) {
      const state = new DuplexFailureState();
      state.transition(domain, DUPLEX_STATES[domain].find(name=>name!=='unknown' && name!=='awaiting_confirmation'));
      const failure = state.failure(domain,operation,'unclassified diagnostic');
      assert.notEqual(failure.resolution,'untracked',`${domain}:${operation}`);
      assert.equal(failure.transitionConfirmed,true);
      assert.ok(DUPLEX_STATES[domain].includes(failure.to));
      if (failure.resolution==='waiting') assert.ok(rule.observe?.length,`${domain}:${operation}`);
    }
  }
});

test('missing rules and missing state records are diagnostic gaps, never invented waiting states', () => {
  const state=new DuplexFailureState();state.transition('screen','capturing');
  const absentRule=state.failure('screen','unregistered_operation','failure');
  assert.equal(absentRule.resolution,'untracked');
  assert.equal(absentRule.trackingIssue,'missing_rule');
  assert.equal(absentRule.to,'diagnostic_gap');
  assert.equal(absentRule.waitingFor,undefined);
  const absentState=new DuplexFailureState().failure('screen','encode_frame','failure');
  assert.equal(absentState.trackingIssue,'missing_state');
  assert.equal(absentState.resolution,'untracked');
});

test('a socket error enters confirmation and its close observation completes the same failure', () => {
  const updates=[];const state=new DuplexFailureState(undefined,value=>updates.push(value));
  state.transition('connection','ready');
  const failure=state.failure('connection','socket_error','network error');
  assert.equal(failure.to,'awaiting_confirmation');
  assert.equal(failure.resolution,'waiting');
  state.transition('connection','closed');
  assert.equal(updates.length,1);
  assert.equal(updates[0].id,failure.id);
  assert.equal(updates[0].from,'ready');
  assert.equal(updates[0].to,'closed');
  assert.equal(updates[0].revision,1);
  assert.equal(updates[0].detail,failure.detail);
  assert.equal(updates[0].resolution,'confirmed');
  state.transition('connection','ready');assert.equal(updates.length,1);
});

test('response and playback observations only update their own correlation ID', () => {
  for (const [domain,operation,from] of [['response','provider_event','generating'],['playback','decode_audio','playing']]) {
    const updates=[];const state=new DuplexFailureState(undefined,value=>updates.push(value));
    state.transition(domain,from);
    const failure=state.failure(domain,operation,'service error',undefined,undefined,'response-a');
    state.transition(domain,'idle','response-b');assert.equal(updates.length,0);
    state.transition(domain,'idle','response-a');
    assert.equal(updates.length,1);assert.equal(updates[0].id,failure.id);
    assert.equal(updates[0].from,from);assert.equal(updates[0].to,'idle');
  }
});

test('history retries do not confirm persistence; only the same event receipt does', () => {
  const updates=[];const state=new DuplexFailureState({sessionId:'chat-a'},value=>updates.push(value));
  state.transition('history','persisting');
  const failure=state.failure('history','persist_history','timeout',undefined,undefined,'event-a');
  assert.equal(failure.resolution,'waiting');
  state.transition('history','accepting','event-a');
  state.transition('history','ready','event-b');assert.equal(updates.length,0);
  state.transition('history','ready','event-a');
  assert.equal(updates[0].id,failure.id);assert.equal(updates[0].to,'ready');
  assert.equal(updates[0].scope.sessionId,'chat-a');
});

test('ambiguous task control waits for the exact job without changing the observed task state', () => {
  const updates=[];const state=new DuplexFailureState(undefined,value=>updates.push(value));
  state.transition('task','running');
  const failure=state.failure('task','cancel','REQUEST_TIMEOUT',undefined,undefined,'job-a');
  assert.equal(failure.to,'awaiting_confirmation');
  assert.equal(state.current('task'),'running');
  state.transition('task','cancelled','job-b');assert.equal(updates.length,0);
  state.transition('task','cancelling','job-a');
  assert.equal(updates[0].id,failure.id);assert.equal(updates[0].to,'cancelling');
  assert.equal(updates[0].result,'timeout');
});

test('local validation, failed responses and failed ASR have deterministic successors', () => {
  for (const [domain,operation,from,to] of [
    ['task','execute_task','submitting','rejected'],
    ['response','response_failed','generating','idle'],
    ['input','transcribe','transcribing','capturing'],
    ['input','request_microphone','permission','stopped'],
  ]) {
    const state=new DuplexFailureState();state.transition(domain,from);
    const failure=state.failure(domain,operation,'failure');
    assert.equal(failure.to,to);assert.equal(failure.resolution,'confirmed');
  }
});
