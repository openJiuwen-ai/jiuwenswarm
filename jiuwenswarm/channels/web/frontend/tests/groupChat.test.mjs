import assert from 'node:assert/strict';
import test from 'node:test';
import { filterGroupMembers, matchesMemberQuery, groupTimeline, groupMemberCandidates, groupMessageContent, executionResult, isBackgroundRefreshTimeout, isGroupPermissionQuestion, isGroupQuestionEvent, mergeMessages, mergeExecutions, newMember, selectedMentions, safeAttachmentUrl, updateAttachments, formatFileSize } from '../node_modules/.cache/group-chat/features/groupChat/state.js';
import { parseChatRoute, chatRoutePath } from '../node_modules/.cache/group-chat/multi-session/routing/route.js';

const message = (id, timestamp, content = id) => ({ message_id: id, timestamp, content });
const execution = (id, revision, status = 'running') => ({ execution_id: id, revision, status, created_at: 10 });

test('early organization cards follow their own prompt across acceptance and history refresh', () => {
  const card = { ...execution('a-card', 1), execution_kind: 'organization', organization_plan_id: 'request' };
  const pending = { ...message('optimistic', 9000), pending: true, client_message_id: 'request' };
  const accepted = { ...message('z-prompt', 11000), client_message_id: 'request' };
  assert.deepEqual(groupTimeline([pending], [card]).map((item) => item.id), ['optimistic', 'a-card']);
  const messages = mergeMessages([pending], [accepted, message('later', 12000)]);
  assert.deepEqual(groupTimeline(messages, [card]).map((item) => item.id), ['z-prompt', 'a-card', 'later']);
  assert.deepEqual(groupTimeline([accepted], [{ ...card, revision: 2, updated_at: 20 }]).map((item) => item.id),
    ['z-prompt', 'a-card']);
  assert.deepEqual(groupTimeline([], [card]).map((item) => item.id), ['a-card']);
  for (const execution_kind of ['agent', 'team', 'organization']) {
    const ordinary = { ...card, execution_kind, organization_plan_id: execution_kind === 'organization' ? null : 'request' };
    assert.deepEqual(groupTimeline([accepted], [ordinary]).map((item) => item.id), ['a-card', 'z-prompt']);
  }
  const otherCard = { ...card, execution_id: 'other-card', organization_plan_id: 'other' };
  assert.deepEqual(groupTimeline([accepted], [otherCard, card]).map((item) => item.id),
    ['other-card', 'z-prompt', 'a-card']);
});

test('background refresh retries timeouts without masking initial load or other failures', () => {
  const timeout = Object.assign(new Error('Request timed out'), { code: 'REQUEST_TIMEOUT' });
  assert.equal(isBackgroundRefreshTimeout(timeout, true), true);
  assert.equal(isBackgroundRefreshTimeout(timeout, false), false);
  assert.equal(isBackgroundRefreshTimeout(new Error('Not found'), true), false);
  assert.equal(isBackgroundRefreshTimeout(null, true), false);
});

test('delivered attachment paths display as filenames without rewriting other content', () => {
  const result = groupMessageContent({ ...message('result', 10, 'Guide: /private/team/guide.md; source: /project/src'),
    attachments: [{ name: 'guide.md', path: '/private/team/guide.md' }],
  });
  assert.equal(result, 'Guide: guide.md; source: /project/src');
  assert.equal(groupMessageContent(message('text', 10, 'Normal reply')), 'Normal reply');
});

test('history and live messages merge once in chronological order', () => {
  const result = mergeMessages([message('b', 20)], [message('a', 10), message('b', 20), message('c', 20)]);
  assert.deepEqual(result.map((item) => item.message_id), ['a', 'b', 'c']);
});

test('old snapshots and duplicate events cannot roll back an execution', () => {
  const current = [execution('task', 4, 'completed')];
  assert.equal(mergeExecutions(current, [execution('task', 3)])[0].status, 'completed');
  assert.equal(mergeExecutions(current, [execution('task', 4)])[0].status, 'completed');
  assert.equal(mergeExecutions(current, [execution('task', 5, 'cancelled')])[0].status, 'cancelled');
  assert.equal(mergeExecutions(current, [execution('other', 1)]).length, 2);
});

test('persisted acceptance replaces only its optimistic message', () => {
  const pending = { ...message('pending-one', 10), client_message_id: 'one', pending: true };
  const other = { ...message('pending-two', 11), client_message_id: 'two', pending: true };
  const saved = { ...message('saved-one', 12), client_message_id: 'one' };
  const result = mergeMessages([pending, other], [saved]);
  assert.deepEqual(result.map((item) => item.message_id), ['pending-two', 'saved-one']);
  assert.equal(result[0].pending, true);
});

test('display names are never used as core member identities', () => {
  const a = newMember('agent_template', '专家/一', '小九');
  const b = newMember('agent_group', 'team', '小九');
  assert.match(a.member_name, /^[a-z][a-z0-9-]*$/);
  assert.notEqual(a.member_name, b.member_name);
  assert.equal(a.id, '专家/一');
  assert.deepEqual(selectedMentions('@小九 请分析', [a.member_name], [a, b]), [a.member_name]);
  assert.deepEqual(selectedMentions('请分析', [a.member_name], [a, b]), []);
  assert.deepEqual(selectedMentions('@小九', [], [a, b]), []);
  assert.deepEqual(selectedMentions('@小九2', [a.member_name], [a]), []);
  assert.deepEqual(selectedMentions('@小九，请分析', [a.member_name], [a]), [a.member_name]);
});

test('group member search never matches internal member ids', () => {
  const members = [
    { kind: 'agent_group', id: 'team-ad', member_name: 'member-3ad9f1c2-77b4-4d0e-9f5a-1c2b3d4e5f60', display_name: '商业策划专家团' },
    { kind: 'agent_group', id: 'team-ad-2', member_name: 'member-8b7fad21-5c6d-4e3f-a0b1-c2d3e4f5a6b7', display_name: '小红书爆款打造专家团' },
    { kind: 'agent_template', id: 'expert-grace', member_name: 'member-11c3d5e7-9f20-4a6b-8c1d-2e3f4a5b6c7d', display_name: 'Grace' },
  ];
  // Regression for #6318: a query that only occurs inside member_name must not return any row.
  assert.deepEqual(filterGroupMembers(members, 'ad'), []);
  const fallback = { ...members[0], display_name: '' };
  assert.deepEqual(filterGroupMembers([fallback, ...members], 'ad'), [fallback]);
  assert.deepEqual(filterGroupMembers(members, 'GRACE').map((member) => member.display_name), ['Grace']);
  assert.deepEqual(filterGroupMembers(members, '专家团').map((member) => member.display_name),
    ['商业策划专家团', '小红书爆款打造专家团']);
  assert.deepEqual(filterGroupMembers(members, '   '), members);
  assert.equal(matchesMemberQuery('Me', 'me'), true);
  assert.equal(matchesMemberQuery('我', '  '), true);
  assert.equal(matchesMemberQuery('Me', 'ad'), false);
});

test('group routes support refresh, IDs and existing chat routes', () => {
  assert.deepEqual(parseChatRoute('/groups'), { kind: 'group-chat' });
  const route = { kind: 'group-chat', groupId: 'group/中文' };
  assert.deepEqual(parseChatRoute(chatRoutePath(route)), route);
  assert.deepEqual(parseChatRoute('/chat/new'), { kind: 'chat-new' });
  assert.deepEqual(parseChatRoute('/chat/session'), { kind: 'chat-session', sessionId: 'session' });
  assert.deepEqual(parseChatRoute('/system-plugin-recovery'), { kind: 'chat-new' });
});

test('attachment links reject executable and protocol-relative URLs', () => {
  assert.equal(safeAttachmentUrl('javascript:alert(1)'), undefined);
  assert.equal(safeAttachmentUrl('//example.com/file'), undefined);
  assert.equal(safeAttachmentUrl('/\\example.com/file'), undefined);
  assert.equal(safeAttachmentUrl('data:text/html,evil'), undefined);
  assert.equal(safeAttachmentUrl('/file-api/raw-file?path=a'), '/file-api/raw-file?path=a');
  assert.equal(safeAttachmentUrl('https://example.com/report.md'), 'https://example.com/report.md');
});

test('group permission question helpers accept group-owned permission cards and reject raw team frames', () => {
  assert.equal(isGroupPermissionQuestion({ source: 'permission_interrupt' }), true);
  assert.equal(isGroupPermissionQuestion({ source: 'confirm_interrupt' }), true);
  assert.equal(isGroupPermissionQuestion({ source: 'ask_user_interrupt' }), false);
  assert.equal(isGroupPermissionQuestion({ source: 'colleague_permission' }), false);
  assert.equal(isGroupPermissionQuestion(undefined), false);

  assert.equal(isGroupQuestionEvent({ source: 'permission_interrupt', group_id: 'group-1' }, 'group-1'), true);
  assert.equal(isGroupQuestionEvent({ source: 'confirm_interrupt', group_id: 'group-1' }, 'group-1'), true);
  assert.equal(isGroupQuestionEvent({ source: 'permission_interrupt', session_id: 'group-1' }, 'group-1'), false);
  assert.equal(isGroupQuestionEvent({ source: 'permission_interrupt', group_id: 'group-2' }, 'group-1'), false);
  assert.equal(isGroupQuestionEvent({ source: 'ask_user_interrupt', session_id: 'group-1' }, 'group-1'), true);
  assert.equal(isGroupQuestionEvent({ source: 'colleague_permission', session_id: 'group-1' }, 'group-1'), true);
});

const { build } = await import('esbuild');
const clientBundle = await build({
  entryPoints: ['src/features/groupChat/client.ts'], bundle: true, platform: 'node', format: 'esm', write: false,
  plugins: [{
    name: 'group-chat-transport',
    setup(builder) {
      builder.onResolve({ filter: /services\/webClient$/ }, () => ({ path: 'transport', namespace: 'test' }));
      builder.onLoad({ filter: /.*/, namespace: 'test' }, () => ({
        contents: `
          const handlers = new Map();
          export const webClient = { on(name, handler) {
            const list = handlers.get(name) || new Set(); list.add(handler); handlers.set(name, list);
            return () => list.delete(handler);
          }};
          globalThis.groupChatTransport = {
            calls: [],
            emit(name, payload) { for (const handler of handlers.get(name) || []) handler({ payload }); },
            listeners() { return [...handlers.values()].reduce((sum, list) => sum + list.size, 0); },
          };
          export const webRequest = async (method, params, options) => {
            options?.onRequestId?.('request-one');
            const call = { method, params, options }; globalThis.groupChatTransport.calls.push(call); return call;
          };
        `,
      }));
    },
  }],
});
const { groupChatClient } = await import(`data:text/javascript;base64,${Buffer.from(clientBundle.outputFiles[0].text).toString('base64')}`);

globalThis.window = { setTimeout, clearTimeout };

test('send waits for persisted acceptance and ignores other groups and messages', async () => {
  const transport = globalThis.groupChatTransport;
  const input = {
    query: '评审', mentions: ['review'], client_message_id: 'stable-id', intent: 'task',
    model_selection: { type: 'model_group', id: 'grp-fast', route_id: 'route-main' },
  };
  let accepted = false;
  const pending = groupChatClient.send('group-one', input).then(() => { accepted = true; });
  const sent = transport.calls.at(-1);
  assert.equal(sent.method, 'chat.send');
  assert.deepEqual(sent.params, { group_id: 'group-one', ...input, mode: 'team', type: 'group_chat' });
  assert.equal(sent.options.isStream, true);
  assert.equal(sent.options.timeoutMs, 60000);
  await Promise.resolve();
  assert.equal(accepted, false);
  transport.emit('team.group_message.accepted', {
    session_id: 'group-other', message: { client_message_id: 'stable-id' },
  });
  transport.emit('team.group_message.accepted', {
    session_id: 'group-one', message: { client_message_id: 'other-id' },
  });
  assert.equal(accepted, false);
  transport.emit('team.group_message.accepted', {
    session_id: 'group-one', message: { client_message_id: 'stable-id' },
  });
  await pending;
  assert.equal(sent.options.signal.aborted, true);
  assert.equal(transport.listeners(), 0);
});

test('active team acceptance releases sending without waiting for the team result', async () => {
  const transport = globalThis.groupChatTransport;
  const pending = groupChatClient.send('group-one', {
    query: '继续', mentions: ['review'], client_message_id: 'active-id', intent: 'chat',
  });
  transport.emit('team.group_message.accepted', {
    session_id: 'group-one', client_message_id: 'active-id',
  });
  await pending;
  assert.equal(transport.listeners(), 0);
});

test('failed sends keep the stable ID for retry and release event listeners', async () => {
  const transport = globalThis.groupChatTransport;
  const input = { query: '评审', mentions: ['review'], client_message_id: 'retry-id', intent: 'chat' };
  const first = groupChatClient.send('group-one', input);
  transport.emit('chat.error', { rid: 'request-one', error: 'delivery failed' });
  await assert.rejects(first, /delivery failed/);
  assert.equal(transport.listeners(), 0);
  const retry = groupChatClient.send('group-one', input);
  assert.equal(transport.calls.at(-1).params.client_message_id, 'retry-id');
  transport.emit('team.group_message.accepted', {
    session_id: 'group-one', message: { client_message_id: 'retry-id' },
  });
  await retry;
  assert.equal(transport.listeners(), 0);
});

test('management uses group APIs and keeps pagination and member request IDs', async () => {
  const removed = await groupChatClient.delete('group-one');
  assert.equal(removed.method, 'group.delete');
  const history = await groupChatClient.history('group-one', { limit: 50, offset: 150 });
  assert.deepEqual(history.params, { group_id: 'group-one', limit: 50, offset: 150 });
  const tasks = await groupChatClient.executions('group-one', { limit: 200, offset: 200 });
  assert.equal(tasks.method, 'group.execution.list');
  assert.equal(tasks.params.offset, 200);
  const member = { kind: 'agent_group', id: 'review-team', member_name: 'review' };
  const added = await groupChatClient.addMember('group-one', member, 'stable-add');
  assert.deepEqual(added.params, { group_id: 'group-one', member, client_request_id: 'stable-add' });
  const memberRemoved = await groupChatClient.removeMember('group-one', 'review', 'stable-remove');
  assert.equal(memberRemoved.method, 'group.member.remove');
  assert.deepEqual(memberRemoved.params, { group_id: 'group-one', member_name: 'review', client_request_id: 'stable-remove' });
});

test('stop and retry target only the selected group execution', async () => {
  for (const action of ['stop', 'retry']) {
    const control = { execution_id: 'task-one', action };
    const result = await groupChatClient.controlTask('group-one', control);
    assert.equal(result.method, 'group.update');
    assert.deepEqual(result.params, { group_id: 'group-one', execution_control: control });
  }
});

test('task results match exact execution or message IDs and the actual member', () => {
  const task = { ...execution('task-one', 3), member_name: 'review', message_id: 'result-one' };
  const unrelated = { ...message('other', 10), sender: 'review', execution_id: 'task-other' };
  const wrongSender = { ...message('result-one', 20), sender: 'someone-else' };
  assert.equal(executionResult(task, [unrelated, wrongSender]), undefined);
  const result = { ...message('result-one', 30), sender: 'review' };
  assert.equal(executionResult(task, [unrelated, result]), result);
  const live = { ...message('live', 40), sender: 'review', execution_id: 'task-one' };
  assert.equal(executionResult(task, [live]), live);
  assert.equal(mergeMessages([live], [message('live', 40)])[0].execution_id, 'task-one');
});

const { pathToFileURL } = await import('node:url');
const { resolve } = await import('node:path');
const { createElement } = await import('react');
const { renderToStaticMarkup } = await import('react-dom/server');

const chatEntriesPath = 'node_modules/.cache/group-chat/chatEntries.mjs';
await build({
  entryPoints: ['src/features/jiuwenmate/chatEntries.ts'], outfile: chatEntriesPath,
  bundle: true, platform: 'node', format: 'esm',
});
const { mergeChatEntries } = await import(pathToFileURL(resolve(chatEntriesPath)).href);

test('chat sidebar interleaves colleague conversations and groups by recency with pinned rows apart', () => {
  const at = (iso) => Date.parse(iso) / 1000;
  const records = [
    { agentId: 'xiaojiu', id: 'old', updatedAt: '2026-10-29T08:00:00.000Z' },
    { agentId: 'xiaojiu', id: 'pinned', pinned: true, updatedAt: '2026-10-01T08:00:00.000Z' },
  ];
  const groups = [
    { group_id: 'travel', session_id: 'travel', created_at: at('2026-10-20T00:00:00Z'), updated_at: at('2026-10-29T09:00:00Z') },
    { group_id: 'audit', session_id: 'audit', created_at: at('2026-10-28T00:00:00Z'), updated_at: 0 },
  ];
  const { pinned, others } = mergeChatEntries(records, groups, new Set(['audit']));
  assert.deepEqual(pinned.map((entry) => entry.key), ['group:audit', 'xiaojiu:pinned']);
  assert.deepEqual(others.map((entry) => entry.key), ['group:travel', 'xiaojiu:old']);
  assert.equal(others[0].kind, 'group');
  assert.equal(mergeChatEntries([], [], new Set()).others.length, 0);
});

test('installed Hub experts and teams submit runtime package IDs while preserving catalog identities', () => {
  const agent = {
    id: 'hub-expert', runtimePackageName: 'academic-writing', installed: true, enabled: true,
    displayName: '论文专家', description: '', avatarUrl: null,
  };
  const stock = {
    id: 'bfe646c3776744c88dab339295e3d269', name: 'stock-market-analysis', installed: true,
    capabilities: { canUse: true }, displayName: '股市分析专家团', description: '', avatarUrl: null,
  };
  const travel = { ...stock, id: '32c223d69b834c35b40bc3935c6f9f67', name: 'travel-planning' };
  const choices = groupMemberCandidates([agent], [stock, travel]);
  assert.deepEqual(choices.map((choice) => choice.packageId), [
    'academic-writing', 'stock-market-analysis', 'travel-planning',
  ]);
  assert.equal(choices[1].id, stock.id);
  const members = choices.map((choice) => newMember(choice.kind, choice.packageId, choice.name));
  assert.deepEqual(members.map((member) => member.id), [
    'academic-writing', 'stock-market-analysis', 'travel-planning',
  ]);
  assert.equal(groupMemberCandidates([], [{ ...stock, installed: false }]).length, 0);
  assert.equal(groupMemberCandidates([{ ...agent, enabled: false }], []).length, 0);
});

test('file rename and delete call the group file APIs with the attachment path', async () => {
  const rename = await groupChatClient.renameFile('group-one', '/ws/out/a.md', 'final.md');
  assert.equal(rename.method, 'group.file.rename');
  assert.deepEqual(rename.params, { group_id: 'group-one', path: '/ws/out/a.md', name: 'final.md' });
  const removal = await groupChatClient.deleteFile('group-one', '/ws/out/a.md');
  assert.equal(removal.method, 'group.file.delete');
  assert.deepEqual(removal.params, { group_id: 'group-one', path: '/ws/out/a.md' });
  const cleared = await groupChatClient.clearHistory('group-one');
  assert.equal(cleared.method, 'group.history.clear');
  assert.deepEqual(cleared.params, { group_id: 'group-one' });
});

test('confirmed file changes update loaded messages and keep untouched records identical', () => {
  const kept = { id: 'kept', attachments: [{ name: 'b.md', path: '/b.md' }] };
  const records = [{ id: 'one', attachments: [{ name: 'a.md', path: '/a.md' }, { name: 'b.md', path: '/b.md' }] }, kept];
  records[0].attachments[0].download_url = '/old-download';
  const renamed = updateAttachments(records, '/a.md', 'final.md', '/final.md');
  assert.deepEqual(renamed[0].attachments.map((file) => file.name), ['final.md', 'b.md']);
  assert.equal(renamed[0].attachments[0].path, '/final.md');
  assert.equal(renamed[0].attachments[0].download_url, undefined);
  assert.equal(renamed[1], kept);
  const removed = updateAttachments(records, '/b.md', null);
  assert.deepEqual(removed.map((record) => record.attachments.length), [1, 0]);
  assert.equal(records[0].attachments.length, 2);
});

test('file sizes use compact units', () => {
  assert.equal(formatFileSize(512), '512B');
  assert.equal(formatFileSize(231546), '226.12K');
  assert.equal(formatFileSize(5 * 1024 * 1024), '5M');
  // 边界前 1 字节取整后必须进位，不能显示成 1024K / 1024M
  assert.equal(formatFileSize(1024 * 1024 - 1), '1M');
  assert.equal(formatFileSize(1024 * 1024 * 1024 - 1), '1G');
});

test('question answers resume through the owning group without exposing private sessions', async () => {
  const answers = [{ question: 'Budget?', selected_options: ['Low'], custom_input: '' }];
  const result = await groupChatClient.answer('group-one', 'question-one', answers);
  assert.equal(result.method, 'chat.send');
  assert.deepEqual(result.params, {
    group_id: 'group-one', query: '', source: 'ask_user_interrupt', request_id: 'question-one', answers,
  });
});

const executionBuild = {
  entryPoints: ['src/features/groupChat/ExecutionCard.tsx'],
  bundle: true, platform: 'node', format: 'esm', jsx: 'automatic', external: ['react', 'react/jsx-runtime', 'lucide-react'],
  plugins: [{ name: 'execution-translations', setup(plugin) {
    plugin.onResolve({ filter: /^react-i18next$/ }, () => ({ path: 'translations', namespace: 'execution-test' }));
    plugin.onLoad({ filter: /.*/, namespace: 'execution-test' }, () => ({
      contents: 'export const useTranslation = () => ({ t: (key) => key });', loader: 'js',
    }));
  } }],
};

const cardFile = 'node_modules/.cache/group-chat/ExecutionCard.mjs';
await build({ ...executionBuild, outfile: cardFile });
const { ExecutionCard } = await import(pathToFileURL(resolve(cardFile)).href);

test('organization stages are isolated from ordinary cards and terminal states', () => {
  const render = (record) => renderToStaticMarkup(createElement(ExecutionCard, { execution: record }));
  for (const stage of ['starting', 'processing', 'executing', 'summarizing']) {
    for (const tasks of [{}, { child: 'in_progress' }, { child: 'completed' }]) {
      const record = { ...execution('org', 1), execution_kind: 'organization', tasks, organization_stage: stage };
      if (Object.keys(tasks).length > 0) {
        assert.doesNotMatch(render(record), /groupChat.organizationStage|group-chat-organization-status|group-chat-organization-stage/);
        assert.match(render(record), /group-chat-subtask-status/);
      } else {
        assert.match(render(record), new RegExp(`groupChat.organizationStage.${stage}`));
      }
      for (const status of ['completed', 'failed', 'cancelled', 'queued']) {
        assert.doesNotMatch(render({ ...record, status }), /groupChat.organizationStage/);
      }
      for (const execution_kind of ['agent', 'team']) {
        const ordinary = { ...record, execution_kind };
        assert.equal(render(ordinary), render({ ...ordinary, organization_stage: undefined }));
      }
      assert.equal(render({ ...record, organization_stage: 'unknown' }),
        render({ ...record, organization_stage: undefined }));
    }
  }
});

test('execution cards show compact titles, real child names and state counts without internal instructions', () => {
  const html = renderToStaticMarkup(createElement(ExecutionCard, { execution: {
    ...execution('one', 1), title: '杭州三天两晚行程规划。INTERNAL_INSTRUCTIONS', display_name: 'Travel team',
    tasks: { plan: 'in_progress', budget: 'completed', booking: 'failed' },
    task_details: {
      plan: { title: '制定三天行程', content: 'PRIVATE_LONG_INSTRUCTION', member_id: 'planner' },
      budget: { title: '核算预算', member_id: 'accountant' }, booking: { title: '确认预订', member_id: 'booking' },
    },
  } }));
  assert.match(html, /制定三天行程/);
  assert.match(html, /核算预算/);
  assert.match(html, /data-variant="total">groupChat.counts.total <b>3/);
  assert.match(html, /data-variant="completed">groupChat.counts.completed <b>1/);
  assert.match(html, /data-variant="failed">groupChat.counts.failed <b>1/);
  assert.doesNotMatch(html, /INTERNAL_INSTRUCTIONS|PRIVATE_LONG_INSTRUCTION|50%/);
});

test('no child data does not create fake subtasks or show raw task text', () => {
  const html = renderToStaticMarkup(createElement(ExecutionCard, { execution: {
    ...execution('one', 1), task: '简短标题。PRIVATE_TASK_CONTENT', tasks: {},
  } }));
  assert.match(html, /data-testid="group-chat-execution-summary"/);
  assert.match(html, /data-testid="group-chat-execution-task" title="简短标题">简短标题</);
  assert.doesNotMatch(html, /PRIVATE_TASK_CONTENT|data-testid="group-chat-subtask"|groupChat.noSubtasks/);
});


test('external experts preserve their runtime labels without changing member names', () => {
  const base = { installed: true, enabled: true, displayName: '开发专家', description: '', avatarUrl: null };
  const choices = groupMemberCandidates([
    { ...base, id: 'claude', runtimePackageName: 'claude', runtime: { provider_name: 'claudecode' } },
    { ...base, id: 'codex', runtimePackageName: 'codex', runtime: { provider_name: 'codex' } },
    { ...base, id: 'native', runtimePackageName: 'native' },
  ], []);
  assert.deepEqual(choices.map((item) => item.providerLabel), ['Claude Code', 'Codex', undefined]);
  assert.ok(choices.every((item) => item.name === base.displayName));
});


test('single expert cards show execution status without subtask statistics', () => {
  for (const status of ['queued', 'running', 'completed', 'failed', 'cancelled', 'timed_out', 'interrupted']) {
    const markup = renderToStaticMarkup(createElement(ExecutionCard, {
      execution: { ...execution('single', 1, status), execution_kind: 'agent', display_name: 'Research expert',
        title: '对大学城咖啡消费市场进行完整调研并提出市场定位建议。后续详细任务说明',
      },
      result: { message_id: 'report' },
    }));
    assert.match(markup, /Research expert/);
    assert.match(markup, new RegExp(`data-testid="group-chat-execution-status" data-variant="${status}"`));
    assert.match(markup, /data-testid="group-chat-execution-title"[^>]*><span>对大学城咖啡消费市场进行完整调研并提出市场定位建议<\/span>/);
    assert.match(markup, /data-testid="group-chat-execution-task"[^>]*>对大学城咖啡消费市场进行完整调研并提出市场定位建议</);
    assert.match(markup, /title="对大学城咖啡消费市场进行完整调研并提出市场定位建议。后续详细任务说明"/);
    assert.match(markup, /data-testid="group-chat-execution-summary"/);
    assert.match(markup, /role="status"><svg/);
    assert.doesNotMatch(markup, /group-chat-task-counts|group-chat-no-subtasks|groupChat.noSubtasks/);
    assert.match(markup, /href="#group-chat-message-report"/);
  }
});

test('a team without subtasks uses the single-row layout until its first subtask arrives', () => {
  const brief = '杭州有哪些合适年轻人玩的地方。这是一个简单问答场景，不需要完整旅行规划链路';
  const render = (status, tasks = {}) => renderToStaticMarkup(createElement(ExecutionCard, {
    execution: { ...execution('team', 1, status), execution_kind: 'team', display_name: '旅行规划专家团',
      task: brief, tasks, task_details: { research: { title: 'Research' } } },
    result: status === 'completed' ? { message_id: 'final' } : undefined,
  }));
  for (const status of ['queued', 'running', 'completed', 'failed', 'cancelled']) {
    const empty = render(status);
    assert.match(empty, /data-testid="group-chat-execution-summary"/);
    assert.match(empty, /旅行规划专家团/);
    assert.match(empty, new RegExp(`data-testid="group-chat-execution-status" data-variant="${status}"`));
    assert.doesNotMatch(empty, /group-chat-task-counts|group-chat-no-subtasks|groupChat.noSubtasks|groupChat.generatingTasks/);
    // The delegation brief after the first sentence stays hidden, including on hover.
    assert.doesNotMatch(empty, /简单问答场景/);
  }
  assert.match(render('completed'), /href="#group-chat-message-final"/);
  const populated = render('running', { research: 'in_progress' });
  assert.match(populated, /group-chat-task-counts/);
  assert.match(populated, /data-testid="group-chat-subtask" data-variant="research"/);
  assert.doesNotMatch(populated, /group-chat-execution-summary|groupChat.noSubtasks/);
});

test('organization cards keep subtask statistics and their empty state', () => {
  const record = { ...execution('org', 1), execution_kind: 'organization' };
  const empty = renderToStaticMarkup(createElement(ExecutionCard, { execution: record }));
  assert.match(empty, /group-chat-task-counts/);
  assert.match(empty, /groupChat.noSubtasks/);
  assert.match(empty, /groupChat.generatingTasks/);
  assert.doesNotMatch(empty, /group-chat-execution-summary/);
  const populated = renderToStaticMarkup(createElement(ExecutionCard, {
    execution: { ...record, tasks: { research: 'completed' }, task_details: { research: { title: 'Research' } } },
  }));
  assert.match(populated, /data-testid="group-chat-subtask" data-variant="research"/);
  assert.doesNotMatch(populated, /groupChat.noSubtasks/);
});


test('pasted mentions resolve unique experts and teams without a picker selection', () => {
  const expert = newMember('agent_template', 'expert', '市场调研专家');
  const team = newMember('agent_group', 'team', '财务管理专家团');
  const members = [expert, team];
  assert.deepEqual(selectedMentions('请@市场调研专家 分析，@财务管理专家团。', [], members),
    [expert.member_name, team.member_name]);
  assert.deepEqual(selectedMentions('@市场调研专家2', [], members), []);
  assert.deepEqual(selectedMentions('@市场调研专家 @市场调研专家', [], members), [expert.member_name]);
  assert.deepEqual(selectedMentions('@已移除专家', [], members), []);
  assert.deepEqual(selectedMentions('已删除提及', [expert.member_name], members), []);
});


test('new team cards expose the full parent task name on hover while waiting for subtasks', () => {
  const title = '按照已冻结的需求开发完整的房屋搭建装修小游戏';
  const render = (status, tasks = {}) => renderToStaticMarkup(createElement(ExecutionCard, {
    execution: { ...execution('new-team', 1, status), execution_kind: 'team', title, tasks },
  }));
  const initial = render('running');
  assert.ok(initial.includes(`data-testid="group-chat-execution-title" title="${title}"`));
  assert.match(initial, /data-testid="group-chat-execution-status" data-variant="running"/);
  for (const status of ['running', 'completed', 'failed']) {
    assert.doesNotMatch(render(status), /groupChat.generatingTasks/);
  }
  assert.doesNotMatch(render('running', { child: 'in_progress' }), /groupChat.generatingTasks/);
});


test('subtasks keep the team name while the assigned teammate arrives and changes', () => {
  const render = (status, member_id) => renderToStaticMarkup(createElement(ExecutionCard, {
    execution: {
      ...execution('team-assignees', 1), execution_kind: 'team',
      member_name: 'team-owner', display_name: '商业策划顾问团', tasks: { plan: status },
      task_details: { plan: { title: '制定方案', member_id } },
    },
  }));
  assert.match(render('pending'), /商业策划顾问团<\/small>/);
  assert.match(render('pending', 'team-owner'), /商业策划顾问团<\/small>/);
  assert.match(render('in_progress', 'strategy-planner'), /商业策划顾问团｜strategy-planner<\/small>/);
  assert.match(render('completed', 'bp-editor'), /商业策划顾问团｜bp-editor<\/small>/);
});

test('switching groups preserves sent-message eligibility for pending mention bubbles', async () => {
  const { groupSessionSentIds } = await import('../node_modules/.cache/group-chat/features/groupChat/state.js');
  const firstMount = groupSessionSentIds('pending-group-a');
  firstMount.add('awaiting-reply');
  assert.equal(groupSessionSentIds('pending-group-b').has('awaiting-reply'), false);
  const remount = groupSessionSentIds('pending-group-a');
  assert.equal(remount.has('awaiting-reply'), true);
  remount.clear();
  assert.equal(groupSessionSentIds('pending-group-a').has('awaiting-reply'), false);
});

test('pending mention bubbles recover from unfinished executions after a refresh', async () => {
  const { pendingMentionReplies } = await import('../node_modules/.cache/group-chat/features/groupChat/state.js');
  const members = [{ member_name: 'alice', display_name: 'Alice' }, { member_name: 'bob', display_name: 'Bob' }];
  const ask = (id, at, mentions) => ({
    message_id: id, client_message_id: `client-${id}`, sender: 'user', content: 'question', timestamp: at, mentions,
  });
  const run = (id, member, createdAt, status) => ({ execution_id: id, member_name: member, created_at: createdAt, status });
  const waiting = (pending) => Object.fromEntries([...pending].map(([id, items]) =>
    [id, items.map((item) => `${item.memberName}:${item.execution?.execution_id ?? '-'}`)]));
  const fresh = new Set();

  // After a refresh nothing was sent from this page: unfinished executions restore the bubble.
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000, ['alice', 'bob'])], [run('e1', 'alice', 2, 'running')], members, fresh,
  )), { m1: ['alice:e1'] });
  // A finished execution clears it; an old ask with no execution never reappears.
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000, ['alice'])], [run('e1', 'alice', 2, 'completed')], members, fresh,
  )), {});
  // The bubble follows the execution: a message the member posts while it runs does not clear it.
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000, ['alice']), { ...ask('r1', 3000, []), sender: 'alice' }],
    [run('e1', 'alice', 2, 'running')], members, new Set(['client-m1']),
  )), { m1: ['alice:e1'] });
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000, ['alice']), { ...ask('r1', 3000, []), sender: 'alice' }],
    [run('e1', 'alice', 2, 'running')], members, fresh,
  )), { m1: ['alice:e1'] });
  // Without an execution the member answered directly, so its reply clears the bubble.
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000, ['alice']), { ...ask('r1', 3000, []), sender: 'alice' }], [], members, new Set(['client-m1']),
  )), {});
  // One execution belongs only to the latest ask before it, so older asks do not duplicate the bubble.
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000, ['alice']), ask('m2', 5000, ['alice'])], [run('e1', 'alice', 6, 'running')], members, fresh,
  )), { m2: ['alice:e1'] });
  // A newer execution must not revive an answered ask sent from the same page.
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000, ['alice']), { ...ask('r1', 3000, []), sender: 'alice' }, ask('m2', 5000, ['alice'])],
    [run('e1', 'alice', 6, 'running')], members, new Set(['client-m1', 'client-m2']),
  )), { m2: ['alice:e1'] });
  // A message sent from this page waits even before its execution exists.
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000, ['alice'])], [], members, new Set(['client-m1']),
  )), { m1: ['alice:-'] });
});

test('an organization execution settles every member mentioned in its triggering ask', async () => {
  const { pendingMentionReplies } = await import('../node_modules/.cache/group-chat/features/groupChat/state.js');
  const members = ['alice', 'bob', 'carol'].map((name) => ({ member_name: name, display_name: name }));
  const ask = (id, at, mentions) => ({
    message_id: id, client_message_id: `client-${id}`, sender: 'user', content: 'question', timestamp: at, mentions,
  });
  const org = (id, owner, createdAt, status) => ({
    execution_id: id, execution_kind: 'organization', member_name: null, owner_member: owner, created_at: createdAt, status,
  });
  const waiting = (pending) => Object.fromEntries([...pending].map(([id, items]) =>
    [id, items.map((item) => `${item.memberName}:${item.execution?.execution_id ?? '-'}`)]));
  const sent = new Set(['client-m1', 'client-m2']);

  // Non-owner participants follow the organization card instead of waiting forever as "dispatching".
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000, ['alice', 'bob'])], [org('o1', 'alice', 2, 'running')], members, sent,
  )), { m1: ['alice:o1', 'bob:o1'] });
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000, ['alice', 'bob'])], [org('o1', 'alice', 2, 'completed')], members, sent,
  )), {});
  // The organization belongs only to its triggering ask; a member asked separately keeps its own bubble.
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000, ['alice', 'bob']), ask('m2', 1500, ['carol'])],
    [org('o1', 'alice', 2, 'completed')], members, sent,
  )), { m2: ['carol:-'] });
});

test('the group chat model is selectable only before the chat starts', async () => {
  const { groupModelLocked } = await import('../node_modules/.cache/group-chat/features/groupChat/state.js');
  assert.equal(groupModelLocked([], [], false), false);
  assert.equal(groupModelLocked([{ message_id: 'm1', sender: 'user', timestamp: 1 }], [], false), true);
  assert.equal(groupModelLocked([], [{ execution_id: 'e1', status: 'running', created_at: 1 }], false), true);
  // Older pages not loaded yet still mean the chat has already run.
  assert.equal(groupModelLocked([], [], true), true);
});

test('organization mentions show only their owner and follow the exact request through completion', async () => {
  const { pendingMentionReplies, mentionExecutionPhase } = await import('../node_modules/.cache/group-chat/features/groupChat/state.js');
  const members = ['finance', 'ppt', 'ops'].map((member_name) => ({ member_name, kind: 'agent_group' }));
  const ask = (id) => ({ message_id: id, client_message_id: id, sender: 'user', timestamp: 1000,
    content: 'prepare report', mentions: ['finance', 'ppt', 'ops'] });
  const run = { execution_id: 'org-run', execution_kind: 'organization', organization_plan_id: 'ask',
    owner_member: 'finance', created_at: 0.5, status: 'running', tasks: {}, organization_stage: 'starting' };
  const sent = new Set(['ask', 'next']);
  const pending = (messages, executions, ids = sent) => pendingMentionReplies(messages, executions, members, ids);
  const initial = pending([ask('ask')], []).get('ask');
  assert.equal(initial.length, 1);
  assert.equal(initial[0].memberName, 'finance');
  assert.equal(initial[0].organization, true);
  assert.equal(mentionExecutionPhase(undefined, true).key, 'organizationPending');
  assert.equal(pending([{ ...ask('ask'), pending: true }], []).size, 0);
  const refreshed = pending([ask('ask')], [run], new Set()).get('ask');
  assert.equal(refreshed.length, 1);
  assert.equal(refreshed[0].execution, run);
  for (const organization_stage of ['starting', 'processing', 'executing', undefined]) {
    assert.equal(mentionExecutionPhase({ ...run, organization_stage, progress: { completed: 0, total: 0 } }, true).key,
      'organizationReceived');
  }
  assert.deepEqual(mentionExecutionPhase({ ...run, progress: { completed: 0, total: 3 } }, true),
    { key: 'executing', completed: 0, total: 3 });
  assert.deepEqual(mentionExecutionPhase({ ...run, progress: { completed: 1, total: 3 } }, true),
    { key: 'executing', completed: 1, total: 3 });
  assert.equal(mentionExecutionPhase({ ...run, organization_stage: 'summarizing' }, true).key, 'organizationSummarizing');
  const next = pending([ask('ask'), ask('next')], [run]);
  assert.equal(next.get('ask')[0].execution, run);
  assert.equal(next.get('next')[0].execution, undefined);
  for (const sender of ['finance', 'ppt']) {
    assert.equal(pending([ask('ask'), { ...ask('reply'), sender, timestamp: 2000 }], [run]).get('ask').length, 1);
  }
  const result = { ...ask('result'), sender: 'finance', execution_id: run.execution_id, timestamp: 2000 };
  assert.equal(pending([ask('ask'), result], [run]).size, 0);
  for (const status of ['completed', 'failed', 'cancelled', 'interrupted', 'timed_out', 'stopped']) {
    assert.equal(pending([ask('ask')], [{ ...run, status }]).size, 0);
  }
  assert.equal(pending([ask('ask')], [{ ...run, owner_member: 'ppt' }]).get('ask')[0].memberName, 'ppt');
});

test('single experts, single teams and mixed mentions keep their existing per-member bubbles', async () => {
  const { pendingMentionReplies, mentionExecutionPhase } = await import('../node_modules/.cache/group-chat/features/groupChat/state.js');
  const members = [{ member_name: 'expert', kind: 'agent_template' },
    { member_name: 'finance', kind: 'agent_group' }, { member_name: 'ppt', kind: 'agent_group' }];
  for (const mentions of [['expert'], ['finance'], ['expert', 'finance', 'ppt']]) {
    const ask = { message_id: 'ask', client_message_id: 'ask', sender: 'user', timestamp: 1000, content: '', mentions };
    const pending = pendingMentionReplies([ask], [], members, new Set(['ask'])).get('ask');
    assert.deepEqual(pending.map((item) => item.memberName), mentions);
    assert.ok(pending.every((item) => !item.organization));
  }
  assert.equal(mentionExecutionPhase(undefined).key, 'dispatching');
  assert.equal(mentionExecutionPhase({ status: 'planning' }).key, 'planning');
});

test('owner routing restores pending chat and closes only its exact request after reply', async () => {
  const { pendingMentionReplies, mentionExecutionPhase } = await import('../node_modules/.cache/group-chat/features/groupChat/state.js');
  const members = ['owner', 'other'].map((member_name) => ({ member_name, kind: 'agent_group' }));
  const ask = (id) => ({ ...message(id, 1000), client_message_id: id, sender: 'user', mentions: ['owner', 'other'] });
  const routes = ['one', 'two'].map((plan_id) => ({ plan_id, owner_member: 'owner', members: ['owner', 'other'], status: 'pending' }));
  const ownerReply = { ...message('reply', 2000), sender: 'owner' };
  const pending = (rs) => pendingMentionReplies([ask('one'), ask('two'), ownerReply], [], members, new Set(), rs);
  assert.equal(pending(routes).size, 2);
  assert.equal(pending(routes).get('one')[0].memberName, 'owner');
  assert.equal(mentionExecutionPhase(undefined, true, routes[0]).key, 'organizationPending');
  assert.equal(mentionExecutionPhase(undefined, true, { ...routes[0], status: 'clarification' }).key, 'organizationClarification');
  assert.equal(mentionExecutionPhase(undefined, true, { ...routes[0], status: 'task' }).key, 'organizationReceived');
  assert.equal(mentionExecutionPhase(undefined, true, { ...routes[0], status: 'failed' }).key, 'organizationFailed');
  const finished = [{ ...routes[0], status: 'completed', reply_message_id: 'reply' }, routes[1]];
  assert.deepEqual([...pending(finished).keys()], ['two']);
  assert.equal(pending([{ ...routes[0], status: 'failed' }]).get('one')[0].route.status, 'failed');
});


test('organization expert boards are collapsed and keep top-level counts unchanged', () => {
  const details = { chapter: { title: '商业评估', member_id: '商业策划专家团', expert_tasks: [
    { task_id: 'research', title: '市场调研', assignee: 'market_analyst', status: 'in_progress' },
    { task_id: 'risk', title: '风险评估', assignee: 'risk_expert', status: 'completed' },
  ] } };
  const record = { ...execution('nested', 1), execution_kind: 'organization',
    tasks: { chapter: 'in_progress' }, task_details: details };
  const html = renderToStaticMarkup(createElement(ExecutionCard, { execution: record }));
  assert.match(html, /<details[^>]*data-testid="group-chat-expert-tasks"/);
  assert.doesNotMatch(html, /<details[^>]*\bopen(?:=|\s|>)/);
  assert.match(html, /<summary[^>]*data-testid="group-chat-expert-tasks-toggle"/);
  assert.match(html, /市场调研/);
  assert.match(html, /market_analyst/);
  assert.match(html, /group-chat-expert-task-status[^>]*data-variant="in_progress"/);
  assert.match(html, /group-chat-expert-task-status[^>]*data-variant="completed"/);
  assert.match(html, /data-variant="total">groupChat.counts.total <b>1/);
  for (const kind of ['agent', 'team']) {
    const render = (task_details) => renderToStaticMarkup(createElement(ExecutionCard, {
      execution: { ...record, execution_kind: kind, task_details },
    }));
    assert.equal(render(details), render({ chapter: { title: '商业评估', member_id: '商业策划专家团' } }));
  }
});


test('empty and unavailable expert boards have distinct messages', () => {
  const render = (detail) => renderToStaticMarkup(createElement(ExecutionCard, { execution: {
    ...execution('nested', 1), execution_kind: 'organization', tasks: { chapter: 'in_progress' },
    task_details: { chapter: detail },
  } }));
  assert.match(render({ expert_tasks: [] }), /group-chat-expert-tasks-empty/);
  const unavailable = render({ expert_tasks: [], expert_tasks_unavailable: true });
  assert.match(unavailable, /group-chat-expert-tasks-unavailable/);
  assert.doesNotMatch(unavailable, /group-chat-expert-tasks-empty/);
  assert.doesNotMatch(render({ title: 'Historical card' }), /group-chat-expert-tasks-toggle/);
});

test('only interrupted organization cards explain runtime loss', () => {
  const render = (kind, status) => renderToStaticMarkup(createElement(ExecutionCard, { execution: {
    execution_id: 'lost', execution_kind: kind, member_name: null, title: 'Task', task: 'Task',
    status, error_code: 'ORGANIZATION_RUNTIME_LOST', tasks: { child: 'interrupted' },
    task_details: { child: { title: 'Child', status: 'interrupted' } },
  } }));
  assert.match(render('organization', 'interrupted'), /group-chat-organization-interrupted/);
  assert.doesNotMatch(render('organization', 'running'), /group-chat-organization-interrupted/);
  for (const kind of ['team', 'agent']) {
    assert.doesNotMatch(render(kind, 'interrupted'), /group-chat-organization-interrupted/);
  }
});

test('members notified by the auto-reply judgement wait like mentioned ones, each on its own', async () => {
  const { pendingMentionReplies } = await import('../node_modules/.cache/group-chat/features/groupChat/state.js');
  const members = [
    { member_name: 'lab', display_name: 'Lab', kind: 'agent_group' },
    { member_name: 'studio', display_name: 'Studio', kind: 'agent_group' },
    { member_name: 'mate', display_name: 'Mate', kind: 'colleague' },
  ];
  const ask = (id, at, mentions = []) => ({
    message_id: id, client_message_id: `client-${id}`, sender: 'user', content: 'question', timestamp: at, mentions,
  });
  const waiting = (pending) => Object.fromEntries([...pending].map(([id, items]) =>
    [id, items.map((item) => `${item.memberName}${item.organization ? ':org' : ''}`)]));
  const sent = new Set(['client-m1']);
  const decided = (status, notified) => ({ m1: { status, notified } });

  // Two notified expert teams answer separately; only explicit mentions form an organization.
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000)], [], members, sent, [], decided('notified', ['lab', 'studio', 'mate']), 5000,
  )), { m1: ['lab', 'studio', 'mate'] });
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000, ['lab', 'studio'])], [], members, sent, [], decided('notified', ['mate']), 5000,
  )), { m1: ['lab:org'] });
  // A reply clears that member only; undecided or empty judgements leave nothing waiting.
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000), { ...ask('r1', 2000), sender: 'lab' }], [], members, sent, [],
    decided('notified', ['lab', 'mate']), 5000,
  )), { m1: ['mate'] });
  for (const status of ['pending', 'none', 'failed']) {
    assert.deepEqual(waiting(pendingMentionReplies([ask('m1', 1000)], [], members, sent, [], decided(status, []))), {});
  }
  assert.deepEqual(waiting(pendingMentionReplies([ask('m1', 1000)], [], members, sent)), {});
  // A notified member may stay silent; its bubble ends after the wait, while a mentioned member keeps waiting.
  const late = 1000 + 3 * 60 * 1000 + 1;
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000)], [], members, sent, [], decided('notified', ['mate']), late - 2,
  )), { m1: ['mate'] });
  assert.deepEqual(waiting(pendingMentionReplies(
    [ask('m1', 1000)], [], members, sent, [], decided('notified', ['mate']), late,
  )), {});
  assert.deepEqual(waiting(pendingMentionReplies([ask('m1', 1000, ['mate'])], [], members, sent, [], {}, late)),
    { m1: ['mate'] });
});

test('a joint auto-reply decision shows only its owner before and after the candidate arrives', async () => {
  const { pendingMentionReplies, autoReplyNotice, AUTO_REPLY_WAIT_MS } = await import('../node_modules/.cache/group-chat/features/groupChat/state.js');
  const members = [{ member_name: 'finance', kind: 'agent_group', display_name: 'Finance' },
    { member_name: 'ppt', kind: 'agent_group' }, { member_name: 'expert', kind: 'agent_template' }];
  const ask = { message_id: 'm1', client_message_id: 'ask', sender: 'user', timestamp: 1000, content: 'report', mentions: [] };
  const joint = { m1: { status: 'notified', notified: ['finance'], organization: { owner: 'finance', members: ['finance', 'ppt'] } } };
  const pending = (replies, routes = [], now = 2000, sent = new Set()) =>
    pendingMentionReplies([ask], [], members, sent, routes, replies, now).get('m1');

  // The candidate event may arrive after the decision; other teams never get a bubble of their own.
  const early = pending(joint);
  assert.deepEqual(early.map((item) => [item.memberName, item.organization]), [['finance', true]]);
  const route = { plan_id: 'ask', owner_member: 'finance', members: ['finance', 'ppt'], status: 'pending' };
  assert.deepEqual(pending(joint, [route]).map((item) => [item.memberName, item.route]), [['finance', route]]);
  // A decision whose candidate never appears stops waiting like any other auto reply.
  assert.equal(pending(joint, [], 1000 + AUTO_REPLY_WAIT_MS + 1), undefined);

  // Separate notifications keep one independent bubble per member.
  const separate = pending({ m1: { status: 'notified', notified: ['finance', 'ppt'] } }, [], 2000, new Set(['ask']));
  assert.deepEqual(separate.map((item) => [item.memberName, Boolean(item.organization)]), [['finance', false], ['ppt', false]]);

  assert.deepEqual(autoReplyNotice(joint.m1, members, ', '),
    { key: 'groupChat.autoReply.coordinated', values: { owner: 'Finance', names: 'Finance, ppt' } });
  assert.deepEqual(autoReplyNotice({ status: 'notified', notified: ['finance', 'expert'] }, members, ', '),
    { key: 'groupChat.autoReply.notified', values: { names: 'Finance, expert' } });
  assert.deepEqual(autoReplyNotice({ status: 'none', notified: [] }, members, ', '), { key: 'groupChat.autoReply.none' });
});

test('removed member stops pending mention placeholders and detects active work accurately', async () => {
  const { pendingMentionReplies, memberHasActiveWork, autoReplyNotice } = await import('../node_modules/.cache/group-chat/features/groupChat/state.js');
  const activeMembers = [{ member_name: 'writer', kind: 'agent_template', display_name: 'Writer' }];
  const formerMembers = [{ member_name: 'xiaojiu', kind: 'colleague', display_name: '小九' }];
  const ask = { message_id: 'm1', client_message_id: 'ask-1', sender: 'user', timestamp: 1000, content: '@小九 帮我看看', mentions: ['xiaojiu'] };

  // Departed member with no running execution no longer stays pending.
  assert.equal(pendingMentionReplies([ask], [], activeMembers, new Set(['ask-1'])).get('m1'), undefined);

  // History auto-reply notice preserves departed member display_name when former_members is included.
  assert.deepEqual(
    autoReplyNotice({ status: 'notified', notified: ['xiaojiu'] }, [...activeMembers, ...formerMembers], '、'),
    { key: 'groupChat.autoReply.notified', values: { names: '小九' } },
  );

  // Active work detection covers running executions and non-terminal organization routes.
  assert.equal(memberHasActiveWork('writer', [{ execution_id: 'e1', member_name: 'writer', status: 'running' }], []), true);
  assert.equal(memberHasActiveWork('writer', [{ execution_id: 'e1', member_name: 'writer', status: 'completed' }], []), false);
  assert.equal(memberHasActiveWork('lab', [], [{ plan_id: 'p1', owner_member: 'studio', members: ['studio', 'lab'], status: 'pending' }]), true);
  assert.equal(memberHasActiveWork('lab', [], [{ plan_id: 'p1', owner_member: 'studio', members: ['studio', 'lab'], status: 'completed' }]), false);
});

test('omitting the control handler hides actions without hiding execution status or results', () => {
  for (const kind of ['agent', 'team']) {
    for (const status of ['running', 'pausing', 'paused', 'failed', 'completed']) {
      const html = renderToStaticMarkup(createElement(ExecutionCard, {
        execution: { ...execution('card', 1, status), execution_kind: kind },
        result: status === 'completed' ? { message_id: 'result' } : undefined,
        pendingControls: status === 'paused' ? new Map([['card', 'resume']]) : undefined,
      }));
      assert.doesNotMatch(html, /data-testid="group-chat-task-action"/);
      assert.match(html, /data-testid="group-chat-execution-status"/);
      if (status === 'completed') assert.match(html, /href="#group-chat-message-result"/);
    }
  }
});

test('task controls render one action and exclude organization and uncontrollable cards', async () => {
  const { executionTaskAction, taskCounts } = await import('../node_modules/.cache/group-chat/features/groupChat/state.js');
  assert.equal(executionTaskAction('in_progress'), 'stop');
  assert.equal(executionTaskAction('running'), 'stop');
  assert.equal(executionTaskAction('pending'), 'stop');
  assert.equal(executionTaskAction('paused'), 'resume');
  assert.equal(executionTaskAction('stopped'), 'resume');
  assert.equal(executionTaskAction('failed'), 'retry');
  assert.equal(executionTaskAction('timed_out'), 'retry');
  assert.equal(executionTaskAction('interrupted'), 'retry');
  assert.equal(executionTaskAction('completed'), null);
  assert.equal(executionTaskAction('cancelled'), null);
  assert.equal(executionTaskAction('blocked'), null);
  assert.equal(executionTaskAction('running', false), null);
  assert.deepEqual(taskCounts({ a: 'paused', b: 'in_progress', c: 'completed' }), {
    total: 3, running: 1, completed: 1, stopped: 1, failed: 0,
  });

  const noop = () => {};
  // Expanded team card shows exactly one card-level button in the header, none on subtask rows.
  const teamCard = {
    ...execution('team-ctrl', 2, 'running'),
    execution_kind: 'team',
    display_name: '策划专家团',
    tasks: { t1: 'in_progress', t2: 'completed' },
    task_details: {
      t1: { title: '调研', member_id: 'm1' },
      t2: { title: '归档', member_id: 'm2' },
    },
  };
  const html = renderToStaticMarkup(createElement(ExecutionCard, {
    execution: teamCard,
    onControlTask: noop,
  }));
  assert.equal((html.match(/data-testid="group-chat-task-action"/g) || []).length, 1);
  assert.match(html, /class="group-chat-execution-heading"[\s\S]*?data-testid="group-chat-task-action" data-action="stop"[\s\S]*?class="group-chat-subtasks"/);

  // Pausing team card shows disabled "stopping" button (not a premature "resume" button).
  const pausingHtml = renderToStaticMarkup(createElement(ExecutionCard, {
    execution: { ...teamCard, status: 'pausing', tasks: { t1: 'paused', t2: 'completed' } },
    onControlTask: noop,
  }));
  assert.equal((pausingHtml.match(/data-testid="group-chat-task-action"/g) || []).length, 1);
  assert.match(pausingHtml, /disabled=""[^>]*data-testid="group-chat-task-action" data-action="stop"/);
  assert.match(pausingHtml, /groupChat\.taskActions\.stopping/);

  // Paused team card shows disabled resuming button while resume request is in flight.
  const pausedHtml = renderToStaticMarkup(createElement(ExecutionCard, {
    execution: { ...teamCard, status: 'paused', tasks: { t1: 'paused', t2: 'completed' } },
    onControlTask: noop,
    pendingControls: new Map([['team-ctrl', 'resume']]),
  }));
  assert.equal((pausedHtml.match(/data-testid="group-chat-task-action"/g) || []).length, 1);
  assert.match(pausedHtml, /disabled=""[^>]*data-testid="group-chat-task-action" data-action="resume"/);
  assert.match(pausedHtml, /groupChat\.taskActions\.resuming/);

  // Single expert card shows one action button matching its status.
  const agentHtml = renderToStaticMarkup(createElement(ExecutionCard, {
    execution: { ...execution('agent-ctrl', 1, 'failed'), execution_kind: 'agent', display_name: '文案专家', title: '写稿' },
    onControlTask: noop,
  }));
  assert.equal((agentHtml.match(/data-testid="group-chat-task-action"/g) || []).length, 1);
  assert.match(agentHtml, /data-testid="group-chat-task-action" data-action="retry"/);

  // Organization card and uncontrollable cards render no action buttons.
  const orgHtml = renderToStaticMarkup(createElement(ExecutionCard, {
    execution: {
      ...execution('org-ctrl', 1, 'running'),
      execution_kind: 'organization',
      tasks: { o1: 'in_progress' },
      task_details: { o1: { title: '子任务', member_id: 'studio' } },
    },
    onControlTask: noop,
  }));
  assert.doesNotMatch(orgHtml, /data-testid="group-chat-task-action"/);

  const uncontrollableHtml = renderToStaticMarkup(createElement(ExecutionCard, {
    execution: { ...teamCard, controllable: false },
    onControlTask: noop,
  }));
  assert.doesNotMatch(uncontrollableHtml, /data-testid="group-chat-task-action"/);
});

test('missing group detection and one-shot directory reload guards cover edge cases', async () => {
  const { isGroupNotFoundError, shouldReloadDirectoryForActiveGroup } = await import('../node_modules/.cache/group-chat/features/groupChat/state.js');
  assert.equal(isGroupNotFoundError(Object.assign(new Error('group not found'), { code: 'NOT_FOUND' })), true);
  assert.equal(isGroupNotFoundError(new Error('group not found')), true);
  assert.equal(isGroupNotFoundError(Object.assign(new Error('Request timed out'), { code: 'REQUEST_TIMEOUT' })), false);
  assert.equal(isGroupNotFoundError(null), false);

  const loaded = [{ group_id: 'g-1' }];
  assert.equal(shouldReloadDirectoryForActiveGroup(undefined, loaded, undefined), false);
  assert.equal(shouldReloadDirectoryForActiveGroup('g-1', loaded, undefined), false);
  assert.equal(shouldReloadDirectoryForActiveGroup('g-missing', loaded, undefined), true);
  assert.equal(shouldReloadDirectoryForActiveGroup('g-missing', loaded, 'g-missing'), false);
  assert.equal(shouldReloadDirectoryForActiveGroup('g-other', loaded, 'g-missing'), true);
});

test('useGroupDirectory does not loop group.list when activeGroupId is missing or deleted', async (t) => {
  const { JSDOM } = await import('jsdom');
  const { act } = await import('react');
  const { createRoot } = await import('react-dom/client');

  const outfile = 'node_modules/.cache/group-chat/useGroupDirectory.test.mjs';
  await build({
    entryPoints: ['src/features/groupChat/useGroupDirectory.tsx'],
    outfile,
    bundle: true,
    platform: 'node',
    format: 'esm',
    jsx: 'automatic',
    packages: 'external',
    plugins: [{
      name: 'group-directory-mocks',
      setup(plugin) {
        plugin.onResolve({ filter: /^react-i18next$/ }, () => ({ path: 'i18n', namespace: 'dir-mock' }));
        plugin.onResolve({ filter: /services\/webClient$/ }, () => ({ path: 'webClient', namespace: 'dir-mock' }));
        plugin.onResolve({ filter: /stores\/sessionStore$/ }, () => ({ path: 'sessionStore', namespace: 'dir-mock' }));
        plugin.onResolve({ filter: /stores\/workspaceStore$/ }, () => ({ path: 'workspaceStore', namespace: 'dir-mock' }));
        plugin.onResolve({ filter: /services\/extensionsV2Api$/ }, () => ({ path: 'extApi', namespace: 'dir-mock' }));
        plugin.onResolve({ filter: /components\/ui\/Dialog\/Dialog$/ }, () => ({ path: 'dialog', namespace: 'dir-mock' }));
        plugin.onResolve({ filter: /\.\/MemberPicker$/ }, () => ({ path: 'picker', namespace: 'dir-mock' }));
        plugin.onResolve({ filter: /\.\/client$/ }, () => ({ path: 'client', namespace: 'dir-mock' }));
        plugin.onLoad({ filter: /^i18n$/, namespace: 'dir-mock' }, () => ({
          contents: 'export const useTranslation = () => ({ t: (k) => k });',
        }));
        plugin.onLoad({ filter: /^webClient$/, namespace: 'dir-mock' }, () => ({
          contents: 'export const webClient = { onStateChange: () => () => {} };',
        }));
        plugin.onLoad({ filter: /^sessionStore$/, namespace: 'dir-mock' }, () => ({
          contents: 'export const useSessionStore = { getState: () => ({ removeSession: () => {} }) };',
        }));
        plugin.onLoad({ filter: /^workspaceStore$/, namespace: 'dir-mock' }, () => ({
          contents: 'export const useWorkspaceStore = Object.assign((sel) => sel({ pinnedSessions: [] }), { getState: () => ({ loadPinnedSessions: async () => {}, pinSession: async () => {}, refreshWorkspaceData: async () => {} }) });',
        }));
        plugin.onLoad({ filter: /^extApi$/, namespace: 'dir-mock' }, () => ({
          contents: 'export const isTransientManagementError = () => false; export const waitForClientContext = async () => false;',
        }));
        plugin.onLoad({ filter: /^dialog$/, namespace: 'dir-mock' }, () => ({
          contents: 'export const Dialog = () => null;',
        }));
        plugin.onLoad({ filter: /^picker$/, namespace: 'dir-mock' }, () => ({
          contents: 'export const MemberPicker = () => null;',
        }));
        plugin.onLoad({ filter: /^client$/, namespace: 'dir-mock' }, () => ({
          contents: `
            export const groupChatClient = {
              list: async (page) => {
                globalThis.__dirListCalls.push(page);
                return { groups: [{ group_id: 'g-live', session_id: 'g-live', name: 'Live' }], total: 1, limit: 50, offset: 0 };
              },
              update: async () => ({}),
              delete: async () => ({}),
            };
          `,
        }));
      },
    }],
  });

  const { useGroupDirectory } = await import(pathToFileURL(resolve(outfile)).href);
  const dom = new JSDOM('<div id="root"></div>');
  const previous = new Map();
  for (const [key, value] of Object.entries({
    window: dom.window, document: dom.window.document, IS_REACT_ACT_ENVIRONMENT: true, __dirListCalls: [],
  })) {
    previous.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  const root = createRoot(dom.window.document.getElementById('root'));
  t.after(async () => {
    await act(async () => root.unmount());
    dom.window.close();
    for (const [key, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  });

  function Probe({ activeGroupId }) {
    const dir = useGroupDirectory({ activeGroupId, onSelect: () => {} });
    return createElement('output', null, String(dir.groups.length));
  }

  // Mount directly on a deleted group: must call group.list only once, never loop.
  await act(async () => {
    root.render(createElement(Probe, { activeGroupId: 'g-deleted' }));
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.equal(globalThis.__dirListCalls.length, 1);

  // Switch to another missing group: triggers one reload, then stops.
  await act(async () => {
    root.render(createElement(Probe, { activeGroupId: 'g-missing-2' }));
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.equal(globalThis.__dirListCalls.length, 2);

  // Switch to an already loaded group: no extra reload.
  await act(async () => {
    root.render(createElement(Probe, { activeGroupId: 'g-live' }));
    await Promise.resolve();
  });
  assert.equal(globalThis.__dirListCalls.length, 2);

  // Switching back to a missing group checks once again without looping.
  await act(async () => {
    root.render(createElement(Probe, { activeGroupId: 'g-deleted' }));
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.equal(globalThis.__dirListCalls.length, 3);
});

test('GroupChatWorkspace skips attachTeamSession, metadata fetch and polling when group is not found, and attaches once verified', async (t) => {
  t.mock.timers.enable({ apis: ['setInterval'] });
  const { JSDOM } = await import('jsdom');
  const { act } = await import('react');
  const { createRoot } = await import('react-dom/client');

  const outfile = 'node_modules/.cache/group-chat/GroupChatWorkspace.test.mjs';
  await build({
    entryPoints: ['src/features/groupChat/GroupChatWorkspace.tsx'],
    outfile,
    bundle: true,
    platform: 'node',
    format: 'esm',
    jsx: 'automatic',
    packages: 'external',
    define: { 'import.meta.env': '{}' },
    loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
    plugins: [{
      name: 'group-workspace-mocks',
      setup(plugin) {
        plugin.onResolve({ filter: /^react-i18next$/ }, () => ({ path: 'i18n', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /\/i18n(\/index)?$/ }, () => ({ path: 'i18nMod', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /services\/webClient$/ }, () => ({ path: 'webClient', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /services\/teamAttach$/ }, () => ({ path: 'teamAttach', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /sessionStore$/ }, () => ({ path: 'sessionStore', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /stores\/workspaceStore$/ }, () => ({ path: 'workspaceStore', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /webui$/ }, () => ({ path: 'webui', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /webui\/react\/webuiPanelIcon$/ }, () => ({
          path: 'webuiIcon', namespace: 'ws-mock',
        }));
        // Keep agentManagement/groupClient unmocked so listGroups() exercises the real RPC mapping into mocked webRequest.
        plugin.onResolve({ filter: /components\/ChatPanel\/ChatModelSelector$/ }, () => ({ path: 'stub', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /components\/ChatPanel\/MessageItem$/ }, () => ({ path: 'msgItem', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /components\/TeamMemberAvatar$/ }, () => ({ path: 'teamAvatar', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /components\/ui\/Dialog\/Dialog$/ }, () => ({ path: 'dialog', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /components\/InteractionSlot\/InteractionPrompt$/ }, () => ({ path: 'prompt', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /jiuwenmate\/colleaguePortraits$/ }, () => ({ path: 'portraits', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /modelGroupAdapters$/ }, () => ({ path: 'modelAdapters', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /\.\/MemberPicker$/ }, () => ({ path: 'picker', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /components\/ui$/ }, () => ({ path: 'autoReply', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /\.\/GroupFileRow$/ }, () => ({ path: 'fileRow', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /\.\/GroupMessageContent$/ }, () => ({ path: 'msgContent', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /\.\/ExecutionCard$/ }, () => ({ path: 'execCard', namespace: 'ws-mock' }));
        plugin.onResolve({ filter: /\.\/client$/ }, () => ({ path: 'client', namespace: 'ws-mock' }));
        plugin.onLoad({ filter: /^i18n$/, namespace: 'ws-mock' }, () => ({
          contents: 'const t = (k) => k; const i18n = { language: "zh" }; export const useTranslation = () => ({ t, i18n }); export const initReactI18next = { type: "3rdParty", init() {} };',
        }));
        plugin.onLoad({ filter: /^i18nMod$/, namespace: 'ws-mock' }, () => ({
          contents: 'export default { language: "zh", t: (k) => k };',
        }));
        plugin.onLoad({ filter: /^webClient$/, namespace: 'ws-mock' }, () => ({
          contents: `
            const stateListeners = new Set();
            globalThis.__wsEmitState = (s) => { for (const fn of stateListeners) fn(s); };
            export const webClient = {
              getState: () => 'ready',
              on: () => () => {},
              onStateChange: (fn) => { stateListeners.add(fn); return () => stateListeners.delete(fn); },
            };
            export const webRequest = async (method, params) => {
              globalThis.__wsRequests.push({ method, params });
              return {};
            };
          `,
        }));
        plugin.onLoad({ filter: /^teamAttach$/, namespace: 'ws-mock' }, () => ({
          contents: `
            export const attachTeamSession = async (sessionId, mode) => {
              globalThis.__wsAttachCalls.push({ sessionId, mode });
            };
          `,
        }));
        plugin.onLoad({ filter: /^sessionStore$/, namespace: 'ws-mock' }, () => ({
          contents: `
            const runtimes = new Map();
            const state = {
              chatAvailableModels: [],
              availableModelGroups: [{ model_group_id: 'fast', is_default: true }],
              ensureRuntime: (id) => {
                globalThis.__wsEnsureRuntimeCalls.push(id);
                if (!runtimes.has(id)) runtimes.set(id, { mode: 'team' });
                return runtimes.get(id);
              },
              getRuntime: (id) => runtimes.get(id),
              setMode: () => {},
              setSelectedModelSelection: (id, value) => { runtimes.get(id).selectedModelSelection = value; },
              setSelectedModelName: () => {},
              initializeDefaultModel: () => {},
              getOutgoingModelParams: () => ({}),
            };
            export const useSessionStore = Object.assign((selector) => selector(state), { getState: () => state });
          `,
        }));
        plugin.onLoad({ filter: /^workspaceStore$/, namespace: 'ws-mock' }, () => ({
          contents: 'export const useWorkspaceStore = { getState: () => ({ refreshWorkspaceData: async () => {} }) };',
        }));
        plugin.onLoad({ filter: /^webui$/, namespace: 'ws-mock' }, () => ({
          contents: 'export const useWebUIPanels = () => ({ panels: [], renderPanel: () => null });',
        }));
        plugin.onLoad({ filter: /^webuiIcon$/, namespace: 'ws-mock' }, () => ({
          contents: 'export const webUIPluginPanelIcon = () => null;',
        }));
        plugin.onLoad({ filter: /^stub$/, namespace: 'ws-mock' }, () => ({
          contents: `
            import { useSessionStore } from 'sessionStore';
            export default ({ sessionId, includeModelGroups }) => {
              const selection = useSessionStore.getState().getRuntime(sessionId).selectedModelSelection;
              return includeModelGroups && selection?.type === 'model_group' ? 'Selected group: ' + selection.id : null;
            };
          `,
        }));
        plugin.onLoad({ filter: /^msgItem$/, namespace: 'ws-mock' }, () => ({ contents: 'export const FileDownloadList = () => null;' }));
        plugin.onLoad({ filter: /^teamAvatar$/, namespace: 'ws-mock' }, () => ({ contents: 'export const TeamMemberAvatar = () => null;' }));
        plugin.onLoad({ filter: /^dialog$/, namespace: 'ws-mock' }, () => ({
          contents: 'export const Dialog = ({ open, children }) => open ? children : null;',
        }));
        plugin.onLoad({ filter: /^prompt$/, namespace: 'ws-mock' }, () => ({ contents: 'export const InteractionPrompt = () => null;' }));
        plugin.onLoad({ filter: /^portraits$/, namespace: 'ws-mock' }, () => ({
          contents: 'export const colleaguePortrait = () => null; export const customAvatarHue = () => 0;',
        }));
        plugin.onLoad({ filter: /^modelAdapters$/, namespace: 'ws-mock' }, () => ({
          contents: 'export const parseModelSelection = () => null; export const selectionFromModel = () => null;',
        }));
        plugin.onLoad({ filter: /^picker$/, namespace: 'ws-mock' }, () => ({ contents: 'export const MemberPicker = () => null;' }));
        plugin.onLoad({ filter: /^autoReply$/, namespace: 'ws-mock' }, () => ({
          resolveDir: resolve('src/components/ui'),
          contents: "export { Switch } from './Switch/Switch'; export const Select = () => null;",
        }));
        plugin.onLoad({ filter: /^fileRow$/, namespace: 'ws-mock' }, () => ({
          contents: 'export const GroupFilePreviewPanel = () => null; export const GroupFileRow = () => null; export const groupFileTarget = () => ({ path: "", name: "", url: "" });',
        }));
        plugin.onLoad({ filter: /^msgContent$/, namespace: 'ws-mock' }, () => ({ contents: 'export const GroupMessageContent = () => null;' }));
        plugin.onLoad({ filter: /^execCard$/, namespace: 'ws-mock' }, () => ({ contents: 'export const ExecutionCard = () => null;' }));
        plugin.onLoad({ filter: /^client$/, namespace: 'ws-mock' }, () => ({
          contents: `
            export const groupChatClient = {
              removeMember: async (id, name) => {
                globalThis.__wsRequests.push({ method: 'group.member.remove', id, name });
              },
              update: async (id, patch) => {
                globalThis.__wsRequests.push({ method: "group.update", id, patch });
                return { group_id: id, members: [], ...patch };
              },
              get: async (groupId) => {
                globalThis.__wsGroupGetCalls.push(groupId);
                if (groupId === 'g-deleted' || globalThis.__wsMissingIds?.has(groupId)) {
                  throw Object.assign(new Error('group not found'), { code: 'NOT_FOUND' });
                }
                const removed = globalThis.__wsRequests.some(
                  (r) => r.method === 'group.member.remove' && r.id === groupId,
                );
                const members = groupId === 'g-with-team' && !removed
                  ? [{ kind: 'agent_group', id: 'team-1', member_name: 'member-1', display_name: 'Team One' }]
                  : [];
                return {
                  group_id: groupId, session_id: groupId, team_name: 't', name: 'Valid', description: '',
                  avatar: '', members, configs: {}, created_at: 1, updated_at: 1, status: 'ready',
                };
              },
              history: async (groupId) => {
                globalThis.__wsHistoryCalls.push(groupId);
                if (globalThis.__wsHistoryGate) {
                  const gate = globalThis.__wsHistoryGate;
                  globalThis.__wsHistoryGate = null;
                  await gate;
                }
                return { messages: [], total: 0, next_offset: null, limit: 1, offset: 0, auto_replies: {} };
              },
              executions: async () => ({ executions: [], total: 0, limit: 200, offset: 0 }),
            };
          `,
        }));
      },
    }],
  });

  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
  class FakeResizeObserver { observe() {} disconnect() {} }
  const previous = new Map();
  for (const [key, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    ResizeObserver: FakeResizeObserver,
    IS_REACT_ACT_ENVIRONMENT: true,
    __wsAttachCalls: [],
    __wsRequests: [],
    __wsEnsureRuntimeCalls: [],
    __wsGroupGetCalls: [],
    __wsHistoryCalls: [],
    __wsHistoryGate: null,
    __wsMissingIds: new Set(),
  })) {
    previous.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  const { GroupChatWorkspace } = await import(pathToFileURL(resolve(outfile)).href);
  const root = createRoot(dom.window.document.getElementById('root'));
  t.after(async () => {
    await act(async () => root.unmount());
    dom.window.close();
    for (const [key, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  });

  const directory = {
    groups: [], loading: false, error: '', hasMore: false, loadingMore: false,
    pinnedIds: new Set(), pinningId: null, lastUpdated: null,
    reload: async () => {}, loadMore: () => {}, openCreate: () => {},
    openEdit: () => {}, openDelete: () => {}, pin: () => {}, dialogs: null,
  };

  // 1. Deleted group: no attachTeamSession, no session.get_metadata, no ensureRuntime, and 10s polling stops.
  await act(async () => {
    root.render(createElement(GroupChatWorkspace, { key: 'g-deleted', groupId: 'g-deleted', directory }));
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.deepEqual(globalThis.__wsGroupGetCalls, ['g-deleted']);
  assert.deepEqual(globalThis.__wsAttachCalls, []);
  assert.deepEqual(globalThis.__wsRequests, []);
  assert.deepEqual(globalThis.__wsEnsureRuntimeCalls, []);

  // Advance timers by 30s and simulate reconnect: must not keep polling or attaching a deleted group.
  await act(async () => {
    t.mock.timers.tick(30_000);
    globalThis.__wsEmitState('ready');
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.deepEqual(globalThis.__wsGroupGetCalls, ['g-deleted']);
  assert.deepEqual(globalThis.__wsAttachCalls, []);

  // 2. Valid group: group.get succeeds -> attaches once and loads session metadata.
  await act(async () => {
    root.render(createElement(GroupChatWorkspace, { key: 'g-valid', groupId: 'g-valid', directory }));
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.deepEqual(globalThis.__wsAttachCalls, [{ sessionId: 'g-valid', mode: 'team' }]);
  assert.equal(globalThis.__wsRequests.some((r) => r.method === 'session.get_metadata' && r.params.session_id === 'g-valid'), true);

  assert.match(document.body.textContent, /Selected group: fast/);
  const autoReply = document.querySelector('[data-testid="group-chat-auto-reply-enabled"]');
  assert.equal(autoReply.getAttribute('aria-checked'), 'false');
  await act(async () => autoReply.click());
  assert.deepEqual(globalThis.__wsRequests.at(-1), {
    method: 'group.update', id: 'g-valid', patch: { auto_reply: { enabled: true } },
  });
  assert.equal(autoReply.getAttribute('aria-checked'), 'true');
  await act(async () => autoReply.click());
  assert.deepEqual(globalThis.__wsRequests.at(-1).patch, { auto_reply: { enabled: false } });
  assert.equal(autoReply.getAttribute('aria-checked'), 'false');

  // Reconnect on valid group triggers refresh and re-attaches after confirming the group still exists.
  await act(async () => {
    globalThis.__wsEmitState('ready');
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.equal(globalThis.__wsAttachCalls.length, 2);

  // 3. Reconnect while an earlier refresh() is still awaiting history(): must re-verify group.get
  //    and re-attach immediately without waiting for the in-flight refresh, then follow up with a refresh.
  let releaseHistory;
  globalThis.__wsHistoryGate = new Promise((resolveGate) => { releaseHistory = resolveGate; });
  globalThis.__wsAttachCalls.length = 0;
  globalThis.__wsGroupGetCalls.length = 0;
  globalThis.__wsHistoryCalls.length = 0;
  await act(async () => {
    root.render(createElement(GroupChatWorkspace, { key: 'g-race', groupId: 'g-race', directory }));
    await Promise.resolve();
    await Promise.resolve();
  });
  // Initial mount passed group.get and attached, and is now paused inside history().
  assert.deepEqual(globalThis.__wsGroupGetCalls, ['g-race']);
  assert.equal(globalThis.__wsAttachCalls.length, 1);
  assert.equal(globalThis.__wsHistoryCalls.length, 1);

  // WebSocket reconnect fires while refreshing.current === true: must verify group.get and re-attach now.
  await act(async () => {
    globalThis.__wsEmitState('ready');
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.deepEqual(globalThis.__wsGroupGetCalls, ['g-race', 'g-race']);
  assert.equal(globalThis.__wsAttachCalls.length, 2);

  // Releasing the stalled history() runs the queued follow-up refresh to catch missed messages.
  await act(async () => {
    releaseHistory();
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.equal(globalThis.__wsHistoryCalls.length, 2);

  // 4. Reconnect during an in-flight refresh when the group was deleted in the meantime:
  //    attachVerifiedGroup sees NOT_FOUND and neither attaches nor triggers a follow-up refresh.
  let releaseDeletedHistory;
  globalThis.__wsHistoryGate = new Promise((resolveGate) => { releaseDeletedHistory = resolveGate; });
  globalThis.__wsAttachCalls.length = 0;
  globalThis.__wsGroupGetCalls.length = 0;
  globalThis.__wsHistoryCalls.length = 0;
  await act(async () => {
    root.render(createElement(GroupChatWorkspace, { key: 'g-gone-mid', groupId: 'g-gone-mid', directory }));
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.equal(globalThis.__wsAttachCalls.length, 1);
  globalThis.__wsMissingIds.add('g-gone-mid');
  await act(async () => {
    globalThis.__wsEmitState('ready');
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.equal(globalThis.__wsAttachCalls.length, 1);
  await act(async () => {
    releaseDeletedHistory();
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.equal(globalThis.__wsHistoryCalls.length, 1);

  // 5. Group containing an agent_group member only loads local/installed groups, never remote Hub.
  globalThis.__wsRequests.length = 0;
  await act(async () => {
    root.render(createElement(GroupChatWorkspace, { key: 'g-with-team', groupId: 'g-with-team', directory }));
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
  const remove = '[data-testid="group-chat-remove-member"][data-variant="member-1"]';
  await act(async () => document.querySelector(remove).click());
  await act(async () => document.querySelector('[data-testid="group-chat-member-remove-confirm"]').click());
  assert.deepEqual(globalThis.__wsRequests.find((r) => r.method === 'group.member.remove'), {
    method: 'group.member.remove', id: 'g-with-team', name: 'member-1',
  });
  assert.equal(document.querySelector(remove), null);
  const groupListRequests = globalThis.__wsRequests.filter((r) => r.method === 'agent_groups.list');
  assert.deepEqual(groupListRequests, [{ method: 'agent_groups.list', params: { filter: 'local' } }]);
});

test('MemberPicker uses local groups and supports colleagues in new and existing chats', async (t) => {
  const { build } = await import('esbuild');
  const { JSDOM } = await import('jsdom');
  const React = await import('react');
  const { createRoot } = await import('react-dom/client');
  const { act } = React;
  const { resolve } = await import('node:path');
  const { pathToFileURL } = await import('node:url');

  const outfile = 'node_modules/.cache/group-chat/MemberPicker.mjs';
  await build({
    entryPoints: ['src/features/groupChat/MemberPicker.tsx'],
    outfile,
    bundle: true,
    platform: 'node',
    format: 'esm',
    packages: 'external',
    jsx: 'automatic',
    external: ['react', 'react/jsx-runtime', 'lucide-react'],
    plugins: [{
      name: 'member-picker-mock',
      setup(plugin) {
        plugin.onResolve({ filter: /^react-i18next$/ }, () => ({ path: 'i18n', namespace: 'mp-mock' }));
        plugin.onResolve({ filter: /\/i18n$/ }, () => ({ path: 'i18nMod', namespace: 'mp-mock' }));
        plugin.onResolve({ filter: /services\/webClient$/ }, () => ({ path: 'webClient', namespace: 'mp-mock' }));
        plugin.onResolve({ filter: /agentManagement\/client$/ }, () => ({ path: 'agentClient', namespace: 'mp-mock' }));
        plugin.onResolve({ filter: /jiuwenmate\/colleaguePortraits$/ }, () => ({ path: 'portraits', namespace: 'mp-mock' }));
        plugin.onResolve({ filter: /jiuwenmate\/jiuwenmateApi$/ }, () => ({ path: 'jmApi', namespace: 'mp-mock' }));
        plugin.onResolve({ filter: /components\/ui\/Dialog\/Dialog$/ }, () => ({ path: 'dialog', namespace: 'mp-mock' }));
        plugin.onResolve({ filter: /\.\/client$/ }, () => ({ path: 'groupChatClient', namespace: 'mp-mock' }));
        plugin.onLoad({ filter: /^i18n$/, namespace: 'mp-mock' }, () => ({
          contents: 'export const useTranslation = () => ({ t: (k) => k }); export const initReactI18next = { type: "3rdParty", init() {} };',
        }));
        plugin.onLoad({ filter: /^i18nMod$/, namespace: 'mp-mock' }, () => ({
          contents: 'export default { language: "zh", t: (k) => k };',
        }));
        plugin.onLoad({ filter: /^webClient$/, namespace: 'mp-mock' }, () => ({
          contents: `
            export const webRequest = async (method, params) => {
              globalThis.__mpRequests.push({ method, params });
              return { agentGroups: [] };
            };
          `,
        }));
        plugin.onLoad({ filter: /^agentClient$/, namespace: 'mp-mock' }, () => ({
          contents: `
            export const createAgentManagementClient = () => ({
              listCatalog: async (options) => {
                globalThis.__mpAgentCalls.push(options);
                return [];
              },
            });
          `,
        }));
        plugin.onLoad({ filter: /^portraits$/, namespace: 'mp-mock' }, () => ({
          contents: 'export const colleaguePortrait = () => null;',
        }));
        plugin.onLoad({ filter: /^jmApi$/, namespace: 'mp-mock' }, () => ({
          contents: `
            export const createJiuwenMateApi = () => ({
              loadColleagues: async () => [{ id: "mate", name: "Test Mate" }],
            });
          `,
        }));
        plugin.onLoad({ filter: /^dialog$/, namespace: 'mp-mock' }, () => ({
          contents: `
            import React from 'react';
            export const Dialog = ({ open, children }) => (open ? React.createElement('div', null, children) : null);
          `,
        }));
        plugin.onLoad({ filter: /^groupChatClient$/, namespace: 'mp-mock' }, () => ({
          contents: `
            export const groupChatClient = {
              create: async (group) => group,
              addMember: async (id, member) => globalThis.__mpAdded.push({ id, member }),
              get: async (group_id) => ({ group_id, members: [] }),
            };
          `,
        }));
      },
    }],
  });

  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' });
  const previous = new Map();
  for (const [key, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
    __mpAdded: [],
    __mpRequests: [],
    __mpAgentCalls: [],
  })) {
    previous.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  // React loads before JSDOM and uses the legacy input event path on autofocus.
  dom.window.HTMLInputElement.prototype.attachEvent = () => {};
  dom.window.HTMLInputElement.prototype.detachEvent = () => {};
  let created;
  const { MemberPicker } = await import(pathToFileURL(resolve(outfile)).href);
  const root = createRoot(dom.window.document.getElementById('root'));
  t.after(async () => {
    await act(async () => root.unmount());
    dom.window.close();
    for (const [key, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  });

  await act(async () => {
    root.render(React.createElement(MemberPicker, { onClose: () => {}, onSaved: (group) => { created = group; } }));
    await Promise.resolve();
    await Promise.resolve();
  });

  const tab = document.querySelector('[role="tab"][data-variant="colleague"]');
  assert.ok(tab);
  await act(async () => tab.click());
  assert.match(document.querySelector('[data-testid="group-chat-candidate-list"]').textContent, /Test Mate/);
  const click = async (id) => act(async () => document.querySelector('[data-testid="' + id + '"]').click());
  await click('group-chat-candidate-select');
  await click('group-chat-picker-save');
  assert.equal(created.members[0].kind, 'colleague');
  assert.equal(created.members[0].id, 'mate');
  assert.deepEqual(globalThis.__mpAgentCalls, [{ filter: 'mine', includeTeamCompatibility: true }]);
  assert.deepEqual(globalThis.__mpRequests, [{ method: 'agent_groups.list', params: { filter: 'local' } }]);

  await act(async () => {
    root.render(React.createElement(MemberPicker, {
      key: 'existing', group: { group_id: 'existing', members: [] }, onClose: () => {}, onSaved: () => {},
    }));
  });
  await act(async () => document.querySelector('[role="tab"][data-variant="colleague"]').click());
  await click('group-chat-candidate-select');
  await click('group-chat-picker-save');
  assert.equal(globalThis.__mpAdded.length, 1);
  assert.equal(globalThis.__mpAdded[0].id, 'existing');
  assert.equal(globalThis.__mpAdded[0].member.kind, 'colleague');
  assert.equal(globalThis.__mpAdded[0].member.id, 'mate');
});
