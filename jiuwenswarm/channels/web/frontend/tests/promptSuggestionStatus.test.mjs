import assert from 'node:assert/strict';
import test from 'node:test';

import {
  committedBusyEndsSuggestion,
  nextCommittedRevision,
  readCommittedRevision,
} from '../node_modules/.cache/prompt-suggestion-status/promptSuggestionStatus.mjs';

test('reads the committed revision from the status payload', () => {
  assert.equal(readCommittedRevision({ runtime_state_revision: 4 }), 4);
  assert.equal(readCommittedRevision({ metadata: { runtime_state_revision: 2 } }), 2);
  assert.equal(readCommittedRevision({ is_processing: true }), null);
});

test('a replayed busy frame does not end the suggestion', () => {
  assert.equal(committedBusyEndsSuggestion(1, undefined), false);
  assert.equal(committedBusyEndsSuggestion(1, 4), false);
  assert.equal(committedBusyEndsSuggestion(4, 4), false);
});

test('replay before the snapshot does not turn later frames into a new turn', () => {
  let known;
  for (const revision of [1, 2, 4]) {
    assert.equal(committedBusyEndsSuggestion(revision, known), false);
    known = nextCommittedRevision(known, revision);
  }
  assert.equal(known, undefined);
});

test('a newer busy frame still ends the previous suggestion', () => {
  assert.equal(committedBusyEndsSuggestion(5, 4), true);
  assert.equal(committedBusyEndsSuggestion(null, 4), true);
});

test('the session baseline only moves forward until a snapshot resets it', () => {
  assert.equal(nextCommittedRevision(undefined, 1), undefined);
  assert.equal(nextCommittedRevision(4, 1), 4);
  assert.equal(nextCommittedRevision(4, 5), 5);
  assert.equal(nextCommittedRevision(4, null), 4);
});
