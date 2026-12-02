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

const teamEvent = (content = 'broadcast reply', id = 'event-1', second = 4) => ({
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

test('team event bubbles are matched by their payload text', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), flatAssistant('broadcast reply', 'message-4', 4)],
    [user(), teamEvent()],
  );
  assert.deepEqual(result.map((message) => message.id), ['user-1', 'event-1']);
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

test('whitespace differences still match the flat history row', () => {
  const result = mergeLiveTeamMessagesDuringHistory(
    [user(), flatAssistant('hello world')],
    [user(), leader('  hello   world  ')],
  );
  assert.deepEqual(result.map((message) => message.id), ['user-1', 'team-leader-1']);
});
