import assert from 'node:assert/strict';
import { test } from 'node:test';

const {
  MENTION_ESCAPE,
  buildMemberConversationItems,
  buildMemberMentionQuery,
  buildMemberToolExecutions,
} = await import('../node_modules/.cache/team-member-chat/memberConversation.js');
const {
  MEMBER_DETAIL_VIEW_MODE_STORAGE_KEY,
  readMemberDetailViewMode,
  writeMemberDetailViewMode,
} = await import('../node_modules/.cache/team-member-chat/memberDetailViewMode.js');
const {
  memberToolCallFields,
} = await import('../node_modules/.cache/team-member-chat/teamMemberExecutionMerge.js');

const t = (key, options) => (options && Object.keys(options).length ? `${key}:${JSON.stringify(options)}` : key);

function teamEvent(id, event) {
  return {
    id,
    role: 'system',
    content: `team.event:${JSON.stringify({ event })}`,
    timestamp: new Date(event.timestamp).toISOString(),
  };
}

function p2p(id, from, to, content, timestamp, extra = {}) {
  return teamEvent(id, {
    type: 'team.message.p2p',
    message_id: id,
    from_member: from,
    to_member: to,
    content,
    timestamp,
    ...extra,
  });
}

function execution(id, kind, timestamp, extra = {}) {
  return { id, member_id: 'codex-dev', kind, timestamp, title: kind, ...extra };
}

const kinds = (items) => items.map((item) => (item.type === 'message' ? `${item.type}:${item.message.role}` : item.type));

test('projects user, member messages, tools and finals in chronological order', () => {
  const messages = [
    p2p('m1', 'user', 'codex-dev', 'please check the repo', 1_000),
    p2p('m2', 'codex-dev', 'team_leader', 'done checking', 5_000),
    p2p('m3', 'claude-dev', 'team_leader', 'unrelated', 2_000),
  ];
  const executionEvents = [
    execution('c1', 'tool_call', 2_000, { tool_name: 'bash', tool_call_id: 'call-1', content: '{"command":"ls","description":"List repo"}' }),
    execution('r1', 'tool_result', 2_500, { tool_name: 'bash', tool_call_id: 'call-1', content: 'README.md', tool_success: true }),
    execution('c2', 'tool_call', 3_000, { tool_name: 'bash', tool_call_id: 'call-2', content: '{"command":"cat README.md"}' }),
    execution('f1', 'final', 6_000, { content: 'All good.' }),
  ];

  const items = buildMemberConversationItems({ memberId: 'codex-dev', messages, executionEvents, t });

  assert.deepEqual(kinds(items), ['message:user', 'toolGroup', 'message:system', 'message:system']);
  assert.equal(items[0].message.content, 'please check the repo');
  // consecutive tool calls fold into one tool group, paired with their results
  assert.equal(items[1].executions.length, 2);
  assert.equal(items[1].executions[0].toolCall.description, 'List repo');
  assert.equal(items[1].executions[0].status, 'completed');
  assert.equal(items[1].executions[0].result.result, 'README.md');
  // member's own p2p stays a team.event card; the final becomes a team-member bubble
  assert.ok(items[2].message.content.startsWith('team.event:'));
  assert.ok(items[3].message.id.startsWith('team-member-codex-dev@final-'));
  assert.equal(items[3].message.content, 'All good.');
  // user message opens a new turn
  assert.equal(items[0].turnId, -1);
  assert.equal(items[1].turnId, 1);
});

test('member avatar shows once per consecutive run of the same speaker', () => {
  const messages = [
    p2p('m1', 'codex-dev', 'team_leader', 'first', 1_000),
    p2p('m2', 'codex-dev', 'team_leader', 'second', 2_000),
    p2p('m3', 'team_leader', 'codex-dev', 'reply', 3_000),
  ];
  const items = buildMemberConversationItems({ memberId: 'codex-dev', messages, executionEvents: [], t });
  assert.deepEqual(items.map((item) => item.showAvatar), [true, false, true]);
});

test('skips display projections and finals already shown as member messages', () => {
  const messages = [
    p2p('m1', 'codex-dev', 'user', 'hello user', 1_000, { projection_source: 'send_message' }),
    p2p('m2', 'codex-dev', 'team_leader', 'Report ready', 2_000),
  ];
  const executionEvents = [
    execution('f1', 'final', 2_100, { content: 'Report  ready' }),
    execution('f2', 'final', 3_000, { content: 'dup', title: '成员回复' }),
  ];
  const items = buildMemberConversationItems({ memberId: 'codex-dev', messages, executionEvents, t });
  assert.equal(items.length, 1);
  assert.ok(items[0].message.content.includes('Report ready'));
});

test('empty scheduler handoffs become a system notice instead of a blank card', () => {
  const messages = [
    p2p('m1', 'team_leader', 'codex-dev', '', 1_000, {
      handoff: { kind: 'assign', task_id: 't-1', task_title: 'Write docs' },
    }),
  ];
  const items = buildMemberConversationItems({ memberId: 'codex-dev', messages, executionEvents: [], t });
  assert.equal(items.length, 1);
  assert.equal(items[0].message.role, 'system');
  assert.equal(items[0].showAvatar, false);
  assert.ok(items[0].message.content.includes('「Write docs」'));
  assert.ok(!items[0].message.content.startsWith('team.event:'));
});

test('pending input shows until the team echo arrives', () => {
  const pending = [{ id: 'p1', content: 'ping', sentAt: 10_000 }];
  const before = buildMemberConversationItems({ memberId: 'codex-dev', messages: [], executionEvents: [], pending, t });
  assert.equal(before.length, 1);
  assert.equal(before[0].message.role, 'user');
  assert.equal(before[0].message.isAcceptedPending, true);

  const echoed = buildMemberConversationItems({
    memberId: 'codex-dev',
    messages: [p2p('m1', 'user', 'codex-dev', 'ping', 9_000)],
    executionEvents: [],
    pending,
    t,
  });
  assert.equal(echoed.length, 1);
  assert.equal(echoed[0].message.id, 'member-chat-user-m1');

  // an older identical message does not swallow a new pending one
  const stale = buildMemberConversationItems({
    memberId: 'codex-dev',
    messages: [p2p('m0', 'user', 'codex-dev', 'ping', 1_000)],
    executionEvents: [],
    pending,
    t,
  });
  assert.equal(stale.length, 2);
});

test('tool calls without results are pending only while the member runs', () => {
  const events = [execution('c1', 'tool_call', 1_000, { tool_name: 'bash', tool_call_id: 'x', content: 'ls' })];
  assert.equal(buildMemberToolExecutions('codex-dev', events, true)[0].status, 'pending');
  assert.equal(buildMemberToolExecutions('codex-dev', events, false)[0].status, 'completed');
  const failed = [
    ...events,
    execution('r1', 'tool_result', 1_500, { tool_name: 'bash', tool_call_id: 'x', content: 'boom', tool_success: false }),
  ];
  assert.equal(buildMemberToolExecutions('codex-dev', failed, true)[0].status, 'error');
  assert.equal(buildMemberToolExecutions('other', failed, true).length, 0);
});

test('real member tool calls from memberToolCallFields finish after the member stops', () => {
  const call = execution('c1', 'tool_call', 1_000, {
    tool_name: 'bash',
    tool_call_id: 'call-1',
    content: 'ls',
    ...memberToolCallFields({}, { id: 'call-1', name: 'bash', arguments: '{}' }),
  });
  assert.equal(call.tool_update_only, false);
  assert.equal(buildMemberToolExecutions('codex-dev', [call], true)[0].status, 'pending');
  assert.equal(buildMemberToolExecutions('codex-dev', [call], false)[0].status, 'completed');
});

test('reviewer state and update-only patches do not keep finished member tools running', () => {
  const call = execution('c1', 'tool_call', 1_000, {
    tool_name: 'bash',
    tool_call_id: 'call-1',
    content: 'ls',
    ...memberToolCallFields(
      {},
      { id: 'call-1', name: 'bash', arguments: '{}', reviewer: { reviewer_status: 'in_progress' } },
    ),
  });
  const patch = execution('u1', 'tool_call', 1_100, {
    tool_call_id: 'call-1',
    tool_reviewer: { final_reviewer_status: 'approved' },
    tool_update_only: true,
  });
  assert.equal(buildMemberToolExecutions('codex-dev', [call, patch], false).length, 1);
  assert.equal(buildMemberToolExecutions('codex-dev', [call], true)[0].status, 'pending');
  assert.equal(buildMemberToolExecutions('codex-dev', [call], false)[0].status, 'completed');

  const approved = { ...call, tool_reviewer: { final_reviewer_status: 'approved' } };
  assert.equal(buildMemberToolExecutions('codex-dev', [approved], false)[0].status, 'completed');
  const denied = { ...call, tool_reviewer: { final_reviewer_status: 'denied' } };
  assert.equal(buildMemberToolExecutions('codex-dev', [denied], false)[0].status, 'error');
});

test('mention query addresses the member as the user', () => {
  assert.equal(buildMemberMentionQuery('codex-dev', '  hi there \n'), '@codex-dev hi there');
  assert.equal(buildMemberMentionQuery('codex-dev', '   '), '');
  assert.equal(buildMemberMentionQuery('', 'hi'), '');
});

test('mentions inside the body are escaped so only the target member receives it', () => {
  const query = buildMemberMentionQuery('jiuwen-dev-1', '@claude-dev-1 说过的方案，参考 @codex-dev 的结论 a@b.com');
  assert.equal(
    query,
    `@jiuwen-dev-1 ${MENTION_ESCAPE}@claude-dev-1 说过的方案，参考 ${MENTION_ESCAPE}@codex-dev 的结论 a@b.com`,
  );
  // core 的收件人规则：行首连续 @x，或正文中前面不是非空白的 @x
  const leading = query.match(/^(?:@(\S+)\s+)+/)[0].trim().split(/\s+/);
  assert.deepEqual(leading, ['@jiuwen-dev-1']);
  const inline = [...query.matchAll(/(?<!\S)@(\S+)\s+/g)].map((m) => m[1]);
  assert.deepEqual(inline, ['jiuwen-dev-1']);
  // @ after punctuation or CJK text is not a recipient for core, but the mention chip would match it
  assert.equal(
    buildMemberMentionQuery('jiuwen-dev-1', '请回复，@claude-dev-1 无关；参考@codex-dev'),
    `@jiuwen-dev-1 请回复，${MENTION_ESCAPE}@claude-dev-1 无关；参考${MENTION_ESCAPE}@codex-dev`,
  );
  assert.equal(buildMemberMentionQuery('jiuwen-dev-1', 'mail x_y.z+1@b.com'), '@jiuwen-dev-1 mail x_y.z+1@b.com');
});

test('escaped echo still matches the pending message', () => {
  const pending = [{ id: 'p1', content: '看看 @claude-dev 的结论', sentAt: 10_000 }];
  const items = buildMemberConversationItems({
    memberId: 'codex-dev',
    messages: [p2p('m1', 'user', 'codex-dev', `看看 ${MENTION_ESCAPE}@claude-dev 的结论`, 10_200)],
    executionEvents: [],
    pending,
    t,
  });
  assert.equal(items.length, 1);
  assert.equal(items[0].message.id, 'member-chat-user-m1');
});

test('file outputs become member bubbles carrying file cards', () => {
  const executionEvents = [
    execution('f1', 'file', 2_000, {
      content: 'report.md',
      files: [{ name: 'report.md', size: 12, download_url: '/files/report.md', path: '/ws/report.md' }],
    }),
    execution('f2', 'file', 3_000, { files: [] }),
    { ...execution('f3', 'file', 4_000, { files: [{ name: 'x' }] }), member_id: 'other' },
  ];
  const items = buildMemberConversationItems({ memberId: 'codex-dev', messages: [], executionEvents, t });
  assert.equal(items.length, 1);
  assert.ok(items[0].message.id.startsWith('team-member-codex-dev@file-'));
  assert.equal(items[0].message.content, '');
  assert.deepEqual(items[0].message.fileItems, [
    { name: 'report.md', size: 12, mime_type: '', download_url: '/files/report.md', download_token: '', path: '/ws/report.md' },
  ]);
});

test('view mode is remembered globally and defaults to list', () => {
  const store = new Map();
  const storage = { getItem: (key) => store.get(key) ?? null, setItem: (key, value) => store.set(key, value) };
  assert.equal(readMemberDetailViewMode(storage), 'list');
  writeMemberDetailViewMode('chat', storage);
  assert.equal(store.get(MEMBER_DETAIL_VIEW_MODE_STORAGE_KEY), 'chat');
  assert.equal(readMemberDetailViewMode(storage), 'chat');
  const broken = { getItem: () => { throw new Error('denied'); }, setItem: () => { throw new Error('denied'); } };
  assert.equal(readMemberDetailViewMode(broken), 'list');
  assert.doesNotThrow(() => writeMemberDetailViewMode('chat', broken));
  assert.equal(readMemberDetailViewMode(null), 'list');
});

test('a shared call id does not transfer the skill between members', () => {
  const events = ['alice', 'bob'].map((member_id, index) => ({
    member_id, kind: 'tool_call', tool_name: 'bash', tool_call_id: 'same', timestamp: 100,
    ...memberToolCallFields({}, { arguments: {}, source_skill: index ? undefined : 'clock' }),
  }));
  assert.equal(buildMemberToolExecutions('alice', events)[0].toolCall.source_skill, 'clock');
  assert.equal(buildMemberToolExecutions('bob', events)[0].toolCall.source_skill, undefined);
});
