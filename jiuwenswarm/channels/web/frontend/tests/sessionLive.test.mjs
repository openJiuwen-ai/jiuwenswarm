import assert from 'node:assert/strict';
import test from 'node:test';
import { mergeLiveTeamMessagesDuringHistory } from '../node_modules/.cache/session-live/sessionLive.mjs';

const at = (second) => `2026-11-30T00:00:${String(second).padStart(2, '0')}.000Z`;

const user = (content = 'hi', id = 'user-1', second = 0) => ({
  id, role: 'user', content, timestamp: at(second),
});

const flatAssistant = (content, id = 'message-2', second = 2) => ({
  id, role: 'assistant', content, timestamp: at(second),
});

const leader = (content = 'hello', id = 'team-leader-1', second = 2) => ({
  id,
  role: 'system',
  content: `team.leader:${JSON.stringify({ content, timestamp: 1 })}`,
  timestamp: at(second),
});

const member = (content = 'member reply', id = 'team-member-alice@1', second = 3) => ({
  id, role: 'assistant', content, timestamp: at(second),
});

// Real wire broadcast envelope: {event_type, session_id, event:{content}}.
const teamEvent = (content = 'broadcast reply', id = 'event-1', second = 4, fromMember = 'alice') => ({
  id,
  role: 'system',
  content: `team.event:${JSON.stringify({
    event_type: 'team.event',
    session_id: 'session-1',
    event: {
      type: 'team.message.broadcast',
      message_id: id,
      from_member: fromMember,
      content,
      timestamp: 1,
    },
  })}`,
  timestamp: at(second),
});

// Legacy flat payload kept for compatibility with older persisted data.
const legacyTeamEvent = (content = 'broadcast reply', id = 'event-legacy-1', second = 4) => ({
  id,
  role: 'system',
  content: `team.event:${JSON.stringify({ content, from: 'alice' })}`,
  timestamp: at(second),
});

test('a live leader bubble replaces its flat history counterpart', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), flatAssistant('hello')],
    [user(), leader('hello')],
  );
  assert.deepEqual(result.map((message) => message.id), ['user-1', 'team-leader-1']);
  assert.equal(result[1].content.startsWith('team.leader:'), true);
});

test('a live member bubble is preserved instead of the flat row', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), flatAssistant('member reply', 'message-3', 3)],
    [user(), member()],
  );
  assert.deepEqual(result.map((message) => message.id), ['user-1', 'team-member-alice@1']);
});

test('team event bubbles are matched by their nested event text', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), flatAssistant('broadcast reply', 'message-4', 4)],
    [user(), teamEvent()],
  );
  assert.deepEqual(result.map((message) => message.id), ['user-1', 'event-1']);
});

test('legacy flat team event payloads still match their flat row', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), flatAssistant('broadcast reply', 'message-4', 4)],
    [user(), legacyTeamEvent()],
  );
  assert.deepEqual(result.map((message) => message.id), ['user-1', 'event-legacy-1']);
});

test('a wire team event dedupes against an already restored member row', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), member('broadcast reply', 'team-member-alice@event-1', 4)],
    [user(), teamEvent()],
  );
  assert.deepEqual(result.map((message) => message.id), ['user-1', 'team-member-alice@event-1']);
});

test('non-team conversations are returned unchanged', () => {
  const restored = [user(), flatAssistant('plain answer')];
  const result = mergeLiveTeamMessagesDuringHistory(restored, [user(), flatAssistant('plain answer')]);
  assert.deepEqual(result, restored);
});

test('an unmatched live team bubble is appended', () => {
  const result = mergeLiveTeamMessagesDuringHistory([user()], [user(), leader('new answer')]);
  assert.deepEqual(result.map((message) => message.id), ['user-1', 'team-leader-1']);
});

test('an already restored team bubble is not duplicated', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), leader('hello')],
    [user(), leader('hello')],
  );
  assert.deepEqual(result.map((message) => message.id), ['user-1', 'team-leader-1']);
});

test('team bubbles from a previous turn are not resurrected', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [
      user('first', 'user-1', 0),
      flatAssistant('old answer', 'message-1', 1),
      user('second', 'user-2', 5),
      flatAssistant('second answer', 'message-2', 6),
    ],
    [
      leader('old answer', 'team-leader-old', 1),
      user('second', 'user-2', 5),
      leader('second answer', 'team-leader-new', 6),
    ],
  );
  assert.deepEqual(result.map((message) => message.id), [
    'user-1', 'message-1', 'user-2', 'team-leader-new',
  ]);
});

test('a live bubble replaces the current turn row, not an earlier identical row', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [
      user('first', 'user-1', 0),
      flatAssistant('已完成', 'message-1', 1),
      user('second', 'user-2', 5),
      flatAssistant('已完成', 'message-2', 6),
    ],
    [
      user('first', 'user-1', 0),
      flatAssistant('已完成', 'message-1', 1),
      user('second', 'user-2', 5),
      member('已完成', 'team-member-alice@2', 6),
    ],
  );
  assert.deepEqual(result.map((message) => message.id), [
    'user-1', 'message-1', 'user-2', 'team-member-alice@2',
  ]);
});

test('a previous-turn team bubble does not swallow the current live bubble', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [
      user('first', 'user-1', 0),
      leader('已完成', 'team-leader-old', 1),
      user('second', 'user-2', 5),
    ],
    [
      user('second', 'user-2', 5),
      member('已完成', 'team-member-alice@2', 6),
    ],
  );
  assert.deepEqual(result.map((message) => message.id), [
    'user-1', 'team-leader-old', 'user-2', 'team-member-alice@2',
  ]);
});

test('whitespace differences still match the flat history row', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), flatAssistant('hello world')],
    [user(), leader('  hello   world  ')],
  );
  assert.deepEqual(result.map((message) => message.id), ['user-1', 'team-leader-1']);
});

test('two live bubbles with identical text both survive a single flat history row', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), flatAssistant('收到', 'message-2', 2)],
    [
      user(),
      member('收到', 'team-member-alice@a', 3),
      member('收到', 'team-member-bob@b', 4),
    ],
  );
  assert.deepEqual(result.map((message) => message.id), [
    'user-1', 'team-member-alice@a', 'team-member-bob@b',
  ]);
});

test('two live bubbles with identical text both survive when history has no flat row', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user()],
    [
      user(),
      member('收到', 'team-member-alice@a', 3),
      member('收到', 'team-member-bob@b', 4),
    ],
  );
  assert.deepEqual(result.map((message) => message.id), [
    'user-1', 'team-member-alice@a', 'team-member-bob@b',
  ]);
});

test('a restored team row from another member does not swallow the live bubble', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), member('收到', 'team-member-alice@hist', 3)],
    [
      user(),
      member('收到', 'team-member-alice@live', 3),
      member('收到', 'team-member-bob@live', 4),
    ],
  );
  assert.deepEqual(result.map((message) => message.id), [
    'user-1', 'team-member-alice@hist', 'team-member-bob@live',
  ]);
});

test('a leader repeating a member answer is not dropped', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), flatAssistant('已完成', 'message-2', 2)],
    [
      user(),
      member('已完成', 'team-member-alice@1', 3),
      leader('已完成', 'team-leader-1', 4),
    ],
  );
  assert.deepEqual(result.map((message) => message.id), [
    'user-1', 'team-member-alice@1', 'team-leader-1',
  ]);
});

test('two live broadcasts with identical text from different members both survive', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), flatAssistant('收到', 'message-2', 2)],
    [
      user(),
      teamEvent('收到', 'event-alice', 3, 'alice'),
      teamEvent('收到', 'event-bob', 4, 'bob'),
    ],
  );
  assert.deepEqual(result.map((message) => message.id), [
    'user-1', 'event-alice', 'event-bob',
  ]);
});

test('a restored team row consumes only one same-sender live duplicate', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), member('收到', 'team-member-alice@hist', 3)],
    [
      user(),
      member('收到', 'team-member-alice@a', 4),
      member('收到', 'team-member-alice@b', 5),
    ],
  );
  assert.deepEqual(result.map((message) => message.id), [
    'user-1', 'team-member-alice@hist', 'team-member-alice@b',
  ]);
});

test('an id-matched restored row does not swallow a new same-sender bubble', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), member('收到', 'team-member-alice@1', 3)],
    [
      user(),
      member('收到', 'team-member-alice@1', 3),
      member('收到', 'team-member-alice@2', 4),
    ],
  );
  assert.deepEqual(result.map((message) => message.id), [
    'user-1', 'team-member-alice@1', 'team-member-alice@2',
  ]);
});
