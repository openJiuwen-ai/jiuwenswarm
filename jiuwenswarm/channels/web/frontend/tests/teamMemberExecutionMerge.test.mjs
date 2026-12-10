import assert from 'node:assert/strict';
import { test } from 'node:test';

const {
  FINAL_EVENT_DUPLICATE_WINDOW_MS,
  isDuplicateFinalExecutionEvent,
  mergeRestoredExecutionEvents,
  upsertTeamMemberExecutionEvent,
} = await import('../node_modules/.cache/team-member-chat/teamMemberExecutionMerge.js');

const ev = (id, kind, timestamp, extra = {}) => ({ id, member_id: 'codex-dev', kind, timestamp, title: kind, ...extra });

test('replayed final with the same content merges into the original regardless of time', () => {
  const original = ev('final-live', 'final', 1_000, { content: 'All  good.' });
  const replayed = ev('final-replay', 'final', 1_000 + 10 * FINAL_EVENT_DUPLICATE_WINDOW_MS, {
    content: 'All good.',
    replayed: true,
  });
  assert.equal(isDuplicateFinalExecutionEvent(original, replayed), true);
  const merged = upsertTeamMemberExecutionEvent([original], replayed);
  assert.equal(merged.length, 1);
  assert.equal(merged[0].id, 'final-live');
  assert.equal(merged[0].timestamp, 1_000);
  assert.equal('replayed' in merged[0], false);
});

test('non-replayed finals only merge inside the time window', () => {
  const a = ev('a', 'final', 1_000, { content: 'same' });
  const near = ev('b', 'final', 1_000 + FINAL_EVENT_DUPLICATE_WINDOW_MS, { content: 'same' });
  const far = ev('c', 'final', 2_000 + FINAL_EVENT_DUPLICATE_WINDOW_MS, { content: 'same' });
  assert.equal(isDuplicateFinalExecutionEvent(a, near), true);
  assert.equal(isDuplicateFinalExecutionEvent(a, far), false);
  assert.equal(upsertTeamMemberExecutionEvent([a], far).length, 2);
  // same id is a streaming update, not a duplicate
  assert.equal(isDuplicateFinalExecutionEvent(a, { ...a, content: 'same' }), false);
  // other members never collide
  assert.equal(isDuplicateFinalExecutionEvent(a, { ...near, member_id: 'other' }), false);
});

test('a half-built replay final is dropped once it completes as a duplicate', () => {
  const original = ev('final-live', 'final', 1_000, { content: 'Report ready' });
  // replay deltas first created a partial final under their own id
  const partial = ev('final-replay', 'final', 900_000, { content: 'Report', replayed: true });
  let events = upsertTeamMemberExecutionEvent([original], partial);
  assert.equal(events.length, 2);
  events = upsertTeamMemberExecutionEvent(events, { ...partial, content: 'Report ready' });
  assert.deepEqual(events.map((item) => item.id), ['final-live']);
  assert.equal(events[0].timestamp, 1_000);
});

test('tool events merge by tool_call_id and keep the earliest time and first id', () => {
  const call = ev('call-live', 'tool_call', 2_000, { tool_call_id: 'x', tool_name: 'bash', content: 'ls' });
  const replay = ev('call-replay', 'tool_call', 900_000, {
    tool_call_id: 'x',
    tool_name: 'bash',
    content: 'ls -la',
    replayed: true,
  });
  const merged = upsertTeamMemberExecutionEvent([call], replay);
  assert.equal(merged.length, 1);
  assert.equal(merged[0].id, 'call-live');
  assert.equal(merged[0].timestamp, 2_000);
  assert.equal(merged[0].content, 'ls -la');
  assert.equal('replayed' in merged[0], false);
  // call and result with the same id stay separate
  const result = ev('res', 'tool_result', 2_500, { tool_call_id: 'x', content: 'ok' });
  assert.equal(upsertTeamMemberExecutionEvent(merged, result).length, 2);
});

test('undefined fields in a patch do not erase existing values', () => {
  const call = ev('c', 'tool_call', 2_000, { tool_call_id: 'x', tool_name: 'bash' });
  const merged = upsertTeamMemberExecutionEvent([call], ev('c', 'tool_call', 3_000, { tool_name: undefined }));
  assert.equal(merged[0].tool_name, 'bash');
});

test('upsert keeps newest first and respects the limit', () => {
  let events = [];
  for (let i = 0; i < 5; i += 1) events = upsertTeamMemberExecutionEvent(events, ev(`d${i}`, 'delta', i), 3);
  assert.deepEqual(events.map((item) => item.id), ['d4', 'd3', 'd2']);
});

test('restored history wins over live copies of the same events', () => {
  const history = [
    ev('h-final', 'final', 5_000, { content: 'Done.' }),
    ev('h-call', 'tool_call', 2_000, { tool_call_id: 'x', tool_name: 'bash' }),
  ];
  const live = [
    ev('l-new', 'final', 9_000, { content: 'Next step.' }),
    ev('l-final', 'final', 800_000, { content: 'Done.', replayed: true }),
    ev('l-call', 'tool_call', 800_000, { tool_call_id: 'x', tool_name: 'bash', replayed: true }),
  ];
  const merged = mergeRestoredExecutionEvents(history, live);
  const byId = Object.fromEntries(merged.map((item) => [item.id, item]));
  assert.deepEqual(Object.keys(byId).sort(), ['h-call', 'h-final', 'l-new']);
  assert.equal(byId['h-call'].timestamp, 2_000);
  assert.equal(byId['h-final'].timestamp, 5_000);
  // inputs are not mutated
  assert.equal(history.length, 2);
  assert.equal(live.length, 3);
});
