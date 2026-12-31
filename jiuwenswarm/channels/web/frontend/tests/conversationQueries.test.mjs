/** 对话定位：用户提问列表的派生规则与修订号订阅（设计 D-20261230-0311，DQ-V-08）。 */

import assert from 'node:assert/strict';
import test from 'node:test';

import {
  CONVERSATION_QUERY_PREVIEW_LIMIT,
  conversationQueriesFingerprint,
  forgetConversationQueries,
  getActiveConversationQuery,
  getConversationQueriesRevision,
  notifyConversationQueriesChanged,
  selectConversationQueries,
  setActiveConversationQuery,
  subscribeActiveConversationQuery,
  subscribeConversationQueries,
} from '../node_modules/.cache/conversation-navigator/conversationNavigator.js';
import { getMessageRenderKey } from '../node_modules/.cache/conversation-navigator/conversationNavigator.js';

const ts = (seconds) => new Date(1_700_000_000_000 + seconds * 1000).toISOString();
const user = (id, content, extra = {}) => ({ id, role: 'user', content, timestamp: ts(0), ...extra });
const assistant = (id, content) => ({ id, role: 'assistant', content, timestamp: ts(1) });

test('only real user questions are listed, in the order of the messages', () => {
  const messages = [
    user('q1', 'first question'),
    assistant('a1', 'answer'),
    user('a2ui', JSON.stringify({ type: 'a2ui.client_event', payload: {} })),
    user('compact', '/compact done', { isCompactTaskStatus: true }),
    user('heartbeat', 'check the queue', { automation: { run_id: 'run-1' } }),
    user('cross', 'background request', { crossSession: { sourceSessionId: 'other' } }),
    user('slash', '/help output', { isCommandOutput: true }),
    user('delegated', 'report from a sub-agent', { presentation: 'tool_result' }),
    user('q2', 'second   question\n\twith whitespace', {
      mediaItems: [{ id: 'm1' }, { id: 'm2' }],
      fileItems: [{ id: 'f1' }],
    }),
    user('extra', 'make it shorter', {
      supplementalInput: { executionId: 'execution-1', streamMessageId: 'a1', streamOffset: 3 },
    }),
    user('forked', 'inherited from the parent session', { forkedFromSessionId: 'parent' }),
    assistant('a2', 'final answer'),
  ];
  const queries = selectConversationQueries(messages);
  assert.deepEqual(queries.map((query) => query.id), ['q1', 'q2', 'extra', 'forked']);
  assert.deepEqual(queries.map((query) => query.supplemental), [false, false, true, false]);
  assert.deepEqual(queries.map((query) => query.attachments), [0, 3, 0, 0]);
  assert.equal(queries[1].text, 'second question with whitespace');
  assert.equal(queries[0].timestamp, ts(0));
  assert.ok(queries.every((query) => query.historyBatchSeq === undefined), 'live messages carry no batch');
});

test('the key of a query is the key of its timeline row, including messages without a render key', () => {
  const messages = [user('live', 'live question'), user('legacy', 'legacy question')];
  const [live, legacy] = selectConversationQueries(messages);
  assert.equal(live.key, getMessageRenderKey(messages[0]));
  assert.equal(legacy.key, getMessageRenderKey(messages[1]));
  assert.match(legacy.key, /^legacy-message-\d+$/);
  const explicit = selectConversationQueries([user('id', 'text', { renderKey: 'render-key' })]);
  assert.equal(explicit[0].key, 'render-key', 'the id is kept beside the render key');
  assert.equal(explicit[0].id, 'id');
});

test('history messages keep their batch and the preview is folded and truncated', () => {
  const long = 'x'.repeat(CONVERSATION_QUERY_PREVIEW_LIMIT + 10);
  const [query] = selectConversationQueries([user('h1', `  ${long}  `, { historyBatchSeq: 3 })]);
  assert.equal(query.historyBatchSeq, 3);
  assert.equal(query.text, 'x'.repeat(CONVERSATION_QUERY_PREVIEW_LIMIT) + '…');
  assert.equal(query.text.length, CONVERSATION_QUERY_PREVIEW_LIMIT + 1);
  const [exact] = selectConversationQueries([user('h2', 'y'.repeat(CONVERSATION_QUERY_PREVIEW_LIMIT))]);
  assert.equal(exact.text, 'y'.repeat(CONVERSATION_QUERY_PREVIEW_LIMIT), 'a preview at the limit is not cut');
  assert.equal(selectConversationQueries([]).length, 0);
});

test('the fingerprint follows the question set and its previews, not assistant streaming', () => {
  const q1 = user('q1', 'hello', { renderKey: 'row-q1' });
  const q2 = user('q2', 'next', { renderKey: 'row-q2' });
  const before = selectConversationQueries([q1, assistant('a1', 'streaming')]);
  const streamed = selectConversationQueries([q1, assistant('a1', 'streaming and more')]);
  assert.equal(conversationQueriesFingerprint(streamed), conversationQueriesFingerprint(before));
  const rewritten = selectConversationQueries([user('q1', 'rewritten', { renderKey: 'row-q1' }), assistant('a1', 'streaming')]);
  assert.notEqual(conversationQueriesFingerprint(rewritten), conversationQueriesFingerprint(before));
  const appended = selectConversationQueries([q1, assistant('a1', 'streaming'), q2]);
  assert.notEqual(conversationQueriesFingerprint(appended), conversationQueriesFingerprint(before));
});

test('a change notifies the subscribers of that session once with a growing revision', () => {
  const seen = [];
  const other = [];
  const stop = subscribeConversationQueries('s1', () => seen.push(getConversationQueriesRevision('s1')));
  const stopOther = subscribeConversationQueries('s2', () => other.push(getConversationQueriesRevision('s2')));
  assert.equal(getConversationQueriesRevision('s1'), 0);
  const first = notifyConversationQueriesChanged('s1');
  const second = notifyConversationQueriesChanged('s1');
  assert.equal(first, seen[0]);
  assert.equal(second, seen[1]);
  assert.ok(second > first, 'a revision is larger than every earlier one of its session');
  assert.deepEqual(other, [], 'another session is not notified');
  stop();
  notifyConversationQueriesChanged('s1');
  assert.deepEqual(seen, [first, second], 'an unsubscribed listener hears nothing more');
  stopOther();
});

test('revisions of long-gone sessions are dropped, and a deleted session starts over', () => {
  const revisions = [];
  for (let index = 0; index < 25; index += 1) revisions.push(notifyConversationQueriesChanged(`old-${index}`));
  assert.equal(getConversationQueriesRevision('old-0'), 0, 'the oldest sessions are evicted');
  assert.ok(getConversationQueriesRevision('old-24') > 0);
  const afterEviction = notifyConversationQueriesChanged('old-0');
  assert.ok(afterEviction > Math.max(...revisions), 'an evicted session still gets a larger revision than before');
  forgetConversationQueries('old-24');
  assert.equal(getConversationQueriesRevision('old-24'), 0);
});

test('the question at the reading position is kept per session and announced only when it changes', () => {
  const seen = [];
  const stop = subscribeActiveConversationQuery('s1', () => seen.push(getActiveConversationQuery('s1')));
  assert.equal(getActiveConversationQuery('s1'), null);
  setActiveConversationQuery('s1', 'q-1');
  setActiveConversationQuery('s1', 'q-1');
  setActiveConversationQuery('s2', 'other');
  assert.deepEqual(seen, ['q-1'], 'another session and an unchanged value notify nobody');
  setActiveConversationQuery('s1', null);
  assert.deepEqual(seen, ['q-1', null]);
  stop();
  setActiveConversationQuery('s1', 'q-2');
  assert.deepEqual(seen, ['q-1', null]);
  assert.equal(getActiveConversationQuery('s2'), 'other');
});
