import assert from 'node:assert/strict';
import { test } from 'node:test';

const {
  FINAL_EVENT_DUPLICATE_WINDOW_MS,
  createExecutionEventStore,
  executionEventStoreFromList,
  executionEventStoreToList,
  executionToolKey,
  isBrowserToolExecutionEvent,
  isDuplicateFinalExecutionEvent,
  mergeRestoredExecutionEvents,
  resolveMemberToolOwner,
  selectMemberExecutionEvents,
  upsertExecutionEventStore,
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

test('upsert without explicit limit keeps all events past 300 so member tool counts never decrease', () => {
  let events = [];
  for (let i = 0; i < 360; i += 1) {
    events = upsertTeamMemberExecutionEvent(
      events,
      ev(`call-${i}`, 'tool_call', 1_000 + i, {
        member_id: i < 5 ? 'alice' : 'bob',
        tool_call_id: `tc-${i}`,
        tool_name: 'bash',
      }),
    );
  }
  const aliceCalls = events.filter((e) => e.member_id === 'alice' && e.kind === 'tool_call');
  const bobCalls = events.filter((e) => e.member_id === 'bob' && e.kind === 'tool_call');
  assert.equal(aliceCalls.length, 5);
  assert.equal(bobCalls.length, 355);
  assert.equal(events.length, 360);
});

test('indexed ExecutionEventStore preserves unrelated member slice references across streaming updates', () => {
  let store = createExecutionEventStore();
  store = upsertExecutionEventStore(
    store,
    ev('a-call-1', 'tool_call', 1_000, { member_id: 'alice', tool_call_id: 't1', tool_name: 'bash' }),
  );
  store = upsertExecutionEventStore(
    store,
    ev('b-final-1', 'final', 2_000, { member_id: 'bob', content: 'Hello' }),
  );
  const aliceIdsBefore = store.idsByMember.alice;
  const aliceEventsBefore = selectMemberExecutionEvents(store, 'alice');
  const bobEventsBefore = selectMemberExecutionEvents(store, 'bob');

  // Streaming delta for bob updates only bob's slice and byId entry.
  store = upsertExecutionEventStore(
    store,
    ev('b-final-1', 'final', 2_100, { member_id: 'bob', content: 'Hello world' }),
  );

  assert.equal(store.idsByMember.alice, aliceIdsBefore);
  assert.equal(selectMemberExecutionEvents(store, 'alice'), aliceEventsBefore);
  assert.notEqual(selectMemberExecutionEvents(store, 'bob'), bobEventsBefore);
  assert.equal(store.byId['b-final-1'].content, 'Hello world');
  assert.equal(store.toolCountByMember.alice, 1);
  assert.equal(store.toolCountByMember.bob ?? 0, 0);
});

test('indexed ExecutionEventStore deduplicates tools, finals, and half-built replays identically to list upsert', () => {
  let store = createExecutionEventStore();
  store = upsertExecutionEventStore(store, ev('final-live', 'final', 1_000, { content: 'Report ready' }));
  store = upsertExecutionEventStore(
    store,
    ev('final-replay', 'final', 900_000, { content: 'Report', replayed: true }),
  );
  assert.equal(store.idsByMember['codex-dev'].length, 2);
  store = upsertExecutionEventStore(
    store,
    ev('final-replay', 'final', 900_000, { content: 'Report ready', replayed: true }),
  );
  assert.deepEqual(store.idsByMember['codex-dev'], ['final-live']);
  assert.equal(store.byId['final-replay'], undefined);
  assert.equal(store.byId['final-live'].timestamp, 1_000);
  assert.equal('replayed' in store.byId['final-live'], false);

  store = upsertExecutionEventStore(
    store,
    ev('call-live', 'tool_call', 2_000, { tool_call_id: 'x', tool_name: 'bash', content: 'ls' }),
  );
  store = upsertExecutionEventStore(
    store,
    ev('call-replay', 'tool_call', 900_000, {
      tool_call_id: 'x',
      tool_name: 'bash',
      content: 'ls -la',
      replayed: true,
    }),
  );
  assert.equal(store.toolCountByMember['codex-dev'], 1);
  assert.equal(store.byId['call-live'].content, 'ls -la');
  assert.equal(store.byId['call-live'].timestamp, 2_000);
  assert.equal(store.byId['call-replay'], undefined);
  assert.equal(
    store.toolKeyIndex[executionToolKey(store.byId['call-live'])],
    'call-live',
  );
  assert.equal(executionEventStoreToList(store).length, 2);
});

test('indexed ExecutionEventStore tracks browser tool activity flag in O(1) on write and rebuild', () => {
  let store = createExecutionEventStore();
  assert.equal(store.hasBrowserToolEvent, false);
  assert.equal(isBrowserToolExecutionEvent(ev('c1', 'tool_call', 1_000, { tool_name: 'bash' })), false);
  assert.equal(isBrowserToolExecutionEvent(ev('c2', 'tool_call', 1_000, { tool_name: 'browser_navigate' })), true);

  store = upsertExecutionEventStore(store, ev('c1', 'tool_call', 1_000, { tool_name: 'bash' }));
  assert.equal(store.hasBrowserToolEvent, false);

  store = upsertExecutionEventStore(store, ev('c2', 'tool_call', 2_000, { tool_name: 'browser_navigate' }));
  assert.equal(store.hasBrowserToolEvent, true);

  const rebuilt = executionEventStoreFromList([
    ev('c3', 'tool_call', 3_000, { tool_name: 'read_file' }),
  ]);
  assert.equal(rebuilt.hasBrowserToolEvent, false);

  const rebuiltWithBrowser = executionEventStoreFromList([
    ev('c4', 'tool_call', 4_000, { tool_name: 'browser_click' }),
  ]);
  assert.equal(rebuiltWithBrowser.hasBrowserToolEvent, true);
});

test('indexed ExecutionEventStore retains >300 events across multiple members on batch restore without eviction', () => {
  const history = [];
  for (let i = 0; i < 200; i += 1) {
    history.push(
      ev(`m1-call-${i}`, 'tool_call', 1_000 + i, {
        member_id: 'member-1',
        tool_call_id: `m1-${i}`,
        tool_name: 'bash',
      }),
    );
  }
  for (let i = 0; i < 200; i += 1) {
    history.push(
      ev(`m2-call-${i}`, 'tool_call', 2_000 + i, {
        member_id: 'member-2',
        tool_call_id: `m2-${i}`,
        tool_name: 'read_file',
      }),
    );
  }
  const store = executionEventStoreFromList(history);
  assert.equal(store.toolCountByMember['member-1'], 200);
  assert.equal(store.toolCountByMember['member-2'], 200);
  assert.equal(selectMemberExecutionEvents(store, 'member-1').length, 200);
  assert.equal(selectMemberExecutionEvents(store, 'member-2').length, 200);
  assert.equal(executionEventStoreToList(store).length, 400);
});

test('batch executionEventStoreFromList matches incremental upsertExecutionEventStore across dedup, replay, explicit limit, and tool owner lookup', () => {
  const inputNewestFirst = [
    ev('replay-final-1', 'final', 9_000, { content: 'Done  here', replayed: true }),
    ev('replay-final-1', 'final', 8_500, { content: 'Done', replayed: true }),
    ev('live-final-1', 'final', 5_000, { content: 'Done here' }),
    ev('call-replay', 'tool_call', 6_000, {
      tool_call_id: 'tc-1',
      tool_name: 'bash',
      tool_request_id: 'req-1',
      content: 'ls',
      replayed: true,
    }),
    ev('call-live', 'tool_call', 2_000, {
      tool_call_id: 'tc-1',
      tool_name: 'bash',
      tool_request_id: 'req-1',
    }),
    ev('other-call', 'tool_call', 1_000, {
      member_id: 'other',
      tool_call_id: 'tc-2',
      tool_name: 'browser_navigate',
      tool_request_id: 'req-2',
    }),
  ];

  const batchStore = executionEventStoreFromList(inputNewestFirst);
  let incrementalStore = createExecutionEventStore();
  for (let i = inputNewestFirst.length - 1; i >= 0; i -= 1) {
    incrementalStore = upsertExecutionEventStore(incrementalStore, inputNewestFirst[i]);
  }
  assert.deepEqual(executionEventStoreToList(batchStore), executionEventStoreToList(incrementalStore));
  assert.deepEqual(batchStore.toolCountByMember, incrementalStore.toolCountByMember);
  assert.deepEqual(batchStore.toolKeyIndex, incrementalStore.toolKeyIndex);
  assert.deepEqual(batchStore.toolCallIdIndex, incrementalStore.toolCallIdIndex);
  assert.deepEqual(batchStore.finalIndex, incrementalStore.finalIndex);
  assert.equal(batchStore.hasBrowserToolEvent, true);

  // resolveMemberToolOwner reads toolCallIdIndex in O(1) and matches flat-list behavior.
  assert.equal(resolveMemberToolOwner(batchStore, { request_id: 'req-1' }, 'tc-1'), 'codex-dev');
  assert.equal(resolveMemberToolOwner(batchStore, { request_id: 'req-2' }, 'tc-2'), 'other');
  assert.equal(resolveMemberToolOwner(batchStore, { request_id: 'req-other' }, 'tc-1'), undefined);

  // Explicit limit in batch mode evicts oldest events cleanly and updates browser flag.
  const capped = executionEventStoreFromList(inputNewestFirst, 2);
  assert.equal(capped.orderedIds.length, 2);
  assert.equal(capped.hasBrowserToolEvent, false);
  assert.equal(capped.toolCountByMember.other ?? 0, 0);
  assert.equal(resolveMemberToolOwner(capped, { request_id: 'req-2' }, 'tc-2'), undefined);
});
