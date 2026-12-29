import assert from 'node:assert/strict';
import test from 'node:test';

import {
  bindPendingPermissionCard,
  clearPermissionQuestions,
  consumePendingQuestion,
  dropAnsweredAskUserQuestions,
  enqueuePendingQuestions,
  isAnsweredAskUserQuestion,
  isQuestionAnswered,
  isStaleSwarmflowHumanReply,
  markQuestionsAnswered,
  markTeamApprovalAnswered,
  pendingQuestionIdentity,
  shouldClearPermissionQuestionsForLifecycleEvent,
  swarmflowHumanQuestions,
} from '../node_modules/.cache/pending-question-queue/pendingQuestionQueue.mjs';

function permission(cardId, text = cardId) {
  return {
    request_id: 'resume-request',
    source: 'permission_interrupt',
    questions: [{
      header: '权限审批',
      question: text,
      options: [{ label: '本次允许' }, { label: '拒绝' }],
      card_id: cardId,
    }],
  };
}

test('keeps one backend-addressed permission card per queue entry', () => {
  const first = permission('card-a');
  const second = permission('card-b');
  const queue = enqueuePendingQuestions(enqueuePendingQuestions([], first), second);

  assert.deepEqual(queue, [first, second]);
  assert.equal(pendingQuestionIdentity(first), 'permission\u0000card-a');
  assert.equal(pendingQuestionIdentity(second), 'permission\u0000card-b');
});

test('updates one card in place and consumes only that card', () => {
  const first = permission('card-a', 'old');
  const second = permission('card-b');
  const queue = enqueuePendingQuestions(enqueuePendingQuestions([], first), second);
  const updated = enqueuePendingQuestions(queue, permission('card-a', 'new'));

  assert.equal(updated[0].questions[0].question, 'new');
  assert.equal(updated[1].questions[0].card_id, 'card-b');
  assert.deepEqual(consumePendingQuestion(updated, updated[0]), [second]);
});

test('rejects malformed and multi-question permission payloads', () => {
  assert.deepEqual(enqueuePendingQuestions([], permission('')), []);
  assert.deepEqual(enqueuePendingQuestions([], permission('x'.repeat(513))), []);
  assert.deepEqual(
    enqueuePendingQuestions([], {
      ...permission('card-a'),
      questions: [permission('card-a').questions[0], permission('card-b').questions[0]],
    }),
    [],
  );
});

test('binds one answer to the backend card and rejects batches', () => {
  const answer = [{ selected_options: ['本次允许'], card_id: 'caller' }];
  assert.deepEqual(bindPendingPermissionCard(answer, permission('card-a').questions), [
    { selected_options: ['本次允许'], card_id: 'card-a' },
  ]);
  assert.deepEqual(
    bindPendingPermissionCard([answer[0], answer[0]], [
      permission('card-a').questions[0],
      permission('card-b').questions[0],
    ]),
    [],
  );
});

test('permission cleanup preserves ordinary ask-user cards', () => {
  const askUser = {
    request_id: 'ask-request',
    source: 'ask_user_interrupt',
    questions: [{ header: 'Question', question: 'Continue?', options: [] }],
  };
  const queue = enqueuePendingQuestions(
    enqueuePendingQuestions([], permission('card-a')),
    askUser,
  );
  assert.deepEqual(clearPermissionQuestions(queue), [askUser]);
});

test('lifecycle cleanup requires a terminal successful event', () => {
  assert.equal(shouldClearPermissionQuestionsForLifecycleEvent('retract'), true);
  assert.equal(shouldClearPermissionQuestionsForLifecycleEvent('pause', true), false);
  assert.equal(shouldClearPermissionQuestionsForLifecycleEvent('cancel', false), false);
  assert.equal(shouldClearPermissionQuestionsForLifecycleEvent('cancel', true), true);
  assert.equal(shouldClearPermissionQuestionsForLifecycleEvent('supplement', true), true);
});

test('ordinary confirmations retain request-scoped identity', () => {
  const confirm = {
    request_id: 'confirm-1',
    source: 'confirm_interrupt',
    questions: [{ question: 'Switch mode?', options: [] }],
  };
  assert.equal(
    pendingQuestionIdentity(confirm),
    'interaction\u0000confirm_interrupt\u0000confirm-1',
  );
});

function legacy(count = 1) {
  return {
    request_id: 'legacy-request', source: 'permission_interrupt',
    questions: Array.from({ length: count }, (_, index) => ({
      question: `Permission ${index}`, options: [{ value: 'allow_once', label: 'Allow once' }],
    })),
  };
}

for (const count of [1, 2]) {
  test(`legacy ${count}-question permission retains request identity and answers`, () => {
    const payload = legacy(count);
    const queue = enqueuePendingQuestions([], payload);
    assert.deepEqual(queue, [payload]);
    assert.equal(pendingQuestionIdentity(payload), 'interaction\u0000permission_interrupt\u0000legacy-request');
    const updated = { ...payload, questions: payload.questions.map((q) => ({ ...q, question: 'updated' })) };
    assert.deepEqual(enqueuePendingQuestions(queue, updated), [updated]);
    assert.deepEqual(consumePendingQuestion([updated, permission('smart')], payload), [permission('smart')]);
    const answers = payload.questions.map((_, index) => ({
      selected_options: [index ? 'reject' : 'allow_once'], custom_input: `answer ${index}`, card_id: 'forged',
    }));
    assert.deepEqual(bindPendingPermissionCard(answers, payload.questions), answers.map(({ card_id, ...rest }) => rest));
    assert.equal(answers[0].card_id, 'forged');
    // A partial legacy answer preserves the existing SDK answer collection semantics.
    assert.equal(bindPendingPermissionCard(answers.slice(0, 1), payload.questions).length, 1);
  });
}

for (const size of [128, 129, 512]) {
  test(`call-ID alias of ${size} characters retains identity and binding`, () => {
    const callId = 'c'.repeat(size);
    const payload = { ...permission(callId), request_id: callId };
    assert.equal(enqueuePendingQuestions([], payload).length, 1);
    assert.deepEqual(bindPendingPermissionCard([{ selected_options: ['allow_once'] }], payload.questions), [
      { selected_options: ['allow_once'], card_id: callId },
    ]);
  });
}

for (const card of [undefined, null, '', ' ', 12, {}, 'x'.repeat(513)]) {
  test(`an explicit invalid card (${String(card)}) never downgrades to legacy`, () => {
    const payload = permission(card);
    assert.deepEqual(enqueuePendingQuestions([], payload), []);
    assert.deepEqual(bindPendingPermissionCard([{ selected_options: ['allow_once'] }], payload.questions), []);
  });
}

test('mixed cards, missing questions, and invalid legacy request identities fail closed', () => {
  for (const questions of [[], [null], [permission('smart').questions[0], legacy().questions[0]]]) {
    assert.deepEqual(enqueuePendingQuestions([], { ...legacy(), questions }), []);
    assert.deepEqual(bindPendingPermissionCard([{ selected_options: ['allow_once'] }], questions), []);
  }
  for (const request_id of ['', ' ', null, 12, 'x'.repeat(513)]) {
    assert.deepEqual(enqueuePendingQuestions([], { ...legacy(), request_id }), []);
  }
});

function askUser(requestId) {
  return {
    request_id: requestId,
    source: 'ask_user_interrupt',
    questions: [{ header: '调研对象', question: '指什么？', options: [{ label: 'A' }] }],
  };
}

test('answered ask_user questions are recognised per session and dropped from the queue', () => {
  const answered = askUser('call-answered');
  const pending = askUser('call-pending');
  markQuestionsAnswered('session-a', ['call-answered']);

  assert.equal(isAnsweredAskUserQuestion('session-a', answered), true);
  assert.equal(isAnsweredAskUserQuestion('session-a', pending), false);
  assert.equal(isAnsweredAskUserQuestion('session-b', answered), false);
  assert.deepEqual(dropAnsweredAskUserQuestions('session-a', [answered, pending]), [pending]);
});

test('history can query answered request ids without a source while live filtering stays source-specific', () => {
  markQuestionsAnswered('history-source-query', ['answered-without-source']);
  assert.equal(isQuestionAnswered('history-source-query', 'answered-without-source'), true);
  assert.equal(isQuestionAnswered('other-source-query', 'answered-without-source'), false);
  assert.equal(isQuestionAnswered('history-source-query', 'unknown'), false);
  assert.equal(isAnsweredAskUserQuestion('history-source-query', {
    request_id: 'answered-without-source', questions: [],
  }), false);
  assert.equal(isAnsweredAskUserQuestion('history-source-query', {
    ...permission('source-query'), request_id: 'answered-without-source',
  }), false);
});

test('answered request ids only filter ask_user questions', () => {
  markQuestionsAnswered('session-a', ['resume-request']);
  const card = permission('card-a');

  assert.equal(isAnsweredAskUserQuestion('session-a', card), false);
  assert.deepEqual(dropAnsweredAskUserQuestions('session-a', [card]), [card]);
});

test('answered request ids ignore blank values and stay bounded', () => {
  markQuestionsAnswered('session-a', ['', ' ']);
  assert.equal(isAnsweredAskUserQuestion('session-a', askUser('')), false);

  markQuestionsAnswered('session-bounded', ['call-oldest']);
  markQuestionsAnswered('session-bounded', Array.from({ length: 600 }, (_, i) => `call-${i}`));
  assert.equal(isAnsweredAskUserQuestion('session-bounded', askUser('call-oldest')), false);
  assert.equal(isAnsweredAskUserQuestion('session-bounded', askUser('call-599')), true);
});

test('a re-delivered question replaces the stored interrupt id', () => {
  const ask = (interruptId) => ({
    request_id: 'ask-request',
    source: 'ask_user_interrupt',
    interruptId,
    questions: [{ header: 'Question', question: 'Continue?', options: [] }],
  });
  const queue = enqueuePendingQuestions(enqueuePendingQuestions([], ask('a')), ask('b'));
  assert.equal(queue.length, 1);
  assert.equal(queue[0].interruptId, 'b');
});

test('not_active is recognised only on the reply receipt carrying ok:false', () => {
  assert.equal(isStaleSwarmflowHumanReply({ error: 'not_active', ok: false }), true);
  assert.equal(isStaleSwarmflowHumanReply({ error: 'not_active' }), false);
  assert.equal(isStaleSwarmflowHumanReply({ error: 'not_active', ok: true }), false);
  assert.equal(isStaleSwarmflowHumanReply({ error: 'not_active', success: false }), false);
  assert.equal(isStaleSwarmflowHumanReply({ error: 'gate_closed', ok: false }), false);
  assert.equal(isStaleSwarmflowHumanReply({ error: 'Team is initializing, please try again later', ok: false }), false);
  assert.equal(isStaleSwarmflowHumanReply({ error: 404, ok: false }), false);
  assert.equal(isStaleSwarmflowHumanReply({}), false);
});

test('a stale swarmflow reply clears only swarmflow human cards', () => {
  const human = {
    request_id: 'swarmflow:wf_x:Ask:human:0',
    source: 'swarmflow_human',
    questions: [{ header: 'Confirmation', question: 'Continue?', options: [{ label: 'Yes' }] }],
  };
  const ask = askUser('call-keep');
  const card = permission('card-keep');

  assert.deepEqual(swarmflowHumanQuestions([human, ask, card]), [human]);
  assert.deepEqual(swarmflowHumanQuestions([ask, card]), []);
});

test('late team snapshots cannot reopen a consumed skill card or suppress a different pause', () => {
  const question = {
    source: 'permission_interrupt', request_id: 'load', interruptId: 'pause-1',
    questions: [{ question: 'Load skill?' }],
    skill_approval_card: { kind: 'skill_approval', agent_scope_id: 'team:alice' },
  };
  const sibling = { ...question, skill_approval_card: { ...question.skill_approval_card, agent_scope_id: 'team:bob' } };
  const next = { ...question, interruptId: 'pause-2' };
  const ordinary = { ...question, skill_approval_card: undefined };
  const queue = [question, sibling, next, ordinary].reduce(enqueuePendingQuestions, []);
  assert.equal(queue.length, 4);
  markTeamApprovalAnswered('team-session', question);
  assert.equal(isAnsweredAskUserQuestion('team-session', { ...question }), true);
  assert.equal(isAnsweredAskUserQuestion('another-session', question), false);
  assert.deepEqual(dropAnsweredAskUserQuestions('team-session', queue), [sibling, next, ordinary]);
  markTeamApprovalAnswered('team-session', ordinary);
  assert.equal(isAnsweredAskUserQuestion('team-session', ordinary), false);
});

test('manual team tool approvals keep separate member and interrupt identities across replay', () => {
  const card = {
    source: 'permission_interrupt', request_id: 'write', interruptId: 'one',
    questions: [{ question: 'Write?' }], teamApprovalOwner: 'alice',
  };
  const second = { ...card, interruptId: 'two', teamApprovalOwner: 'bob' };
  const next = { ...card, interruptId: 'three' };
  const queue = [card, second, next, { ...card }].reduce(enqueuePendingQuestions, []);
  assert.deepEqual(queue, [card, second, next]);
  markTeamApprovalAnswered('manual-team', card);
  assert.deepEqual(dropAnsweredAskUserQuestions('manual-team', queue), [second, next]);
  assert.equal(isAnsweredAskUserQuestion('manual-other', card), false);
  assert.equal(isAnsweredAskUserQuestion('manual-team', { ...card, teamApprovalOwner: undefined }), false);
});
