import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';

process.env.NODE_ENV = 'production';

const { createElement } = await import('react');
const { renderToStaticMarkup } = await import('react-dom/server');
const { createInstance } = await import('i18next');
const { I18nextProvider } = await import('react-i18next');
await build({
  stdin: {
    contents: `export { ToolGroupDisplay } from './src/components/ChatPanel/ToolGroupDisplay';
      export { TimelineRowStateProvider } from './src/components/ChatPanel/timelineRowState';
      export { normalizeToolResultPayload } from './src/features/tool-events/toolEventNormalizer';
      export { parseHistoryJsonFileToTimelinePreview } from './src/features/historyRestore';`,
    resolveDir: process.cwd(),
    loader: 'tsx',
  },
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outfile: 'node_modules/.cache/tool-group-display/ToolGroupDisplay.mjs',
  define: { 'import.meta.env.DEV': 'false' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  plugins: [
    {
      name: 'ui-test-svg-components',
      setup(builder) {
        builder.onResolve({ filter: /\.svg\?react$/ }, ({ path }) => ({ path, namespace: 'svg-react-stub' }));
        builder.onLoad({ filter: /.*/, namespace: 'svg-react-stub' }, () => ({
          contents: 'export default function SvgStub() { return null; }',
          loader: 'js',
        }));
      },
    },
  ],
});

const { ToolGroupDisplay, TimelineRowStateProvider, normalizeToolResultPayload, parseHistoryJsonFileToTimelinePreview } = await import(
  '../node_modules/.cache/tool-group-display/ToolGroupDisplay.mjs'
);

async function renderToolGroup(execution) {
  const i18n = createInstance();
  await i18n.init({
    lng: 'zh',
    fallbackLng: 'zh',
    initImmediate: false,
    resources: {
      zh: {
        translation: {
          chatUi: {
            toolResult: {
              flowchart: '流程图',
              running: '执行中...',
              success: '完成',
              failed: '失败',
              timeout: '执行超时',
              pending: '已接受，执行中...',
              toolName: '工具名称',
              arguments: '参数',
              result: '结果',
            },
            toolGroup: {
              running: '执行中：{{label}}',
              completed: '已完成：{{label}}',
              failed: '执行失败：{{label}}',
              sessionCompleted: '会话已完成',
            },
          },
        },
      },
    },
  });
  return renderToStaticMarkup(
    createElement(
      I18nextProvider,
      { i18n },
      createElement(ToolGroupDisplay, {
        executions: [execution],
        showAvatar: false,
        teamLayout: true,
      }),
    ),
  );
}

test('completed tool calls without results do not render a pending detail status', async () => {
  const execution = {
    toolCallId: 'call-completed',
    toolCall: { id: 'call-completed', name: 'powershell', arguments: { command: 'time.sleep(180)' } },
    status: 'completed',
    startedAt: new Date(1_700_000_000_000).toISOString(),
    updatedAt: new Date(1_700_000_000_000).toISOString(),
  };
  const html = await renderToolGroup(execution);

  assert.match(html, /data-testid="chat-panel-tool-tree-header-line-text" data-variant="completed"/);
  assert.match(html, /data-testid="chat-panel-tool-execution-details-status" data-variant="success"/);
  assert.doesNotMatch(html, /执行中/);
  assert.doesNotMatch(html, /data-variant="running"/);
});

test('failed tool calls without results render a failed detail status', async () => {
  const execution = {
    toolCallId: 'call-failed',
    toolCall: { id: 'call-failed', name: 'powershell', arguments: { command: 'exit 1' } },
    status: 'error',
    startedAt: new Date(1_700_000_000_000).toISOString(),
    updatedAt: new Date(1_700_000_000_000).toISOString(),
  };
  const html = await renderToolGroup(execution);

  assert.match(html, /data-testid="chat-panel-tool-execution-details-status" data-variant="failed"/);
  assert.doesNotMatch(html, /执行中/);
});

test('pending tool calls without results keep the running detail status', async () => {
  const execution = {
    toolCallId: 'call-pending',
    toolCall: { id: 'call-pending', name: 'powershell', arguments: { command: 'time.sleep(180)' } },
    status: 'pending',
    startedAt: new Date(1_700_000_000_000).toISOString(),
    updatedAt: new Date(1_700_000_000_000).toISOString(),
  };
  const html = await renderToolGroup(execution);

  assert.match(html, /data-testid="chat-panel-tool-tree-header-line-text" data-variant="running"/);
  assert.match(html, /data-testid="chat-panel-tool-execution-details-status" data-variant="running"/);
  assert.match(html, /执行中/);
});

test('renders the Beam search tree and flowchart from history without live progress', async () => {
  const call = { tool_call_id: 'compose-1', name: 'symphony_compose_graph', arguments: { query: '生成报告' } };
  const beamSearch = {
    language: 'cn',
    round_index: 2,
    graph: {
      nodes: [{ id: 'writer', label: '写作技能', status: 'seed', seed: true }],
      edges: [],
    },
  };
  const result = {
    tool_call_id: call.tool_call_id,
    tool_name: call.name,
    rendered_result: '编排完成',
    success: true,
    raw_output: {
      beam_search: beamSearch,
      planned_graph: {
        graph: {
          id: 'plan-1',
          type: 'planned_graph',
          directed: true,
          metadata: { status: 'ready' },
          nodes: { writer: { label: '写作技能' } },
          edges: [],
        },
      },
    },
  };
  const history = parseHistoryJsonFileToTimelinePreview([
    { role: 'user', content: '生成报告', timestamp: '2026-09-01T00:00:00Z' },
    { role: 'assistant', event_type: 'chat.tool_call', timestamp: '2026-09-01T00:00:01Z', tool_call: call },
    { role: 'assistant', event_type: 'chat.tool_result', timestamp: '2026-09-01T00:00:02Z', ...result },
    { role: 'assistant', event_type: 'chat.final', timestamp: '2026-09-01T00:00:03Z', content: '已完成' },
  ], 'cluster-beam-session');
  const [execution] = history.executions;
  const liveResult = normalizeToolResultPayload(result);
  assert.equal(execution.status, 'completed');
  assert.equal(execution.result.beamSearch.roundIndex, 2);
  assert.deepEqual(execution.result.beamSearch, liveResult.beamSearch);
  assert.equal(execution.result.mermaid, liveResult.mermaid);

  const html = await renderToolGroup(execution);
  const beamIndex = html.indexOf('data-testid="chat-panel-beam-search-tree"');
  const toolTreeIndex = html.indexOf('data-testid="chat-panel-tool-tree"');
  const flowchartIndex = html.indexOf('data-testid="chat-panel-tool-result-mermaid"');

  assert.notEqual(beamIndex, -1);
  assert.notEqual(toolTreeIndex, -1);
  assert.notEqual(flowchartIndex, -1);
  assert.ok(beamIndex < toolTreeIndex);
  assert.ok(toolTreeIndex < flowchartIndex);
  assert.match(html, />流程图</);
  assert.doesNotMatch(html, /专家团/);
});

async function renderExpandedResult({ name = 'ask_user', args, result, success = true, pending = false }) {
  let status = success ? 'completed' : 'error';
  if (pending) status = 'pending';
  const execution = {
    toolCallId: 'redaction-test',
    toolCall: { id: 'redaction-test', name, arguments: args },
    result: { toolName: name, result, success, pending },
    status,
  };
  const before = JSON.stringify(execution);
  const i18n = createInstance();
  await i18n.init({ lng: 'en', resources: {}, initImmediate: false });
  const html = renderToStaticMarkup(createElement(I18nextProvider, { i18n },
    createElement(TimelineRowStateProvider, {
      prefix: 'test', values: new Map([['test/tool-open-keys', { 'redaction-test': true }]]),
    }, createElement(ToolGroupDisplay, { executions: [execution], showAvatar: false }))));
  assert.equal(JSON.stringify(execution), before, 'display must not mutate execution data');
  assert.match(html, /chat-panel-tool-execution-details-result/);
  return html;
}

for (const explicitFailure of [false, true]) {
  test(`a ${explicitFailure ? 'current' : 'legacy'} progressive rejection renders a failed card`, async () => {
    const error = "Deferred tool 'agent_memory_conclude' must be found with tool_search before it can be called.";
    const normalized = normalizeToolResultPayload({
      tool_name: 'agent_memory_conclude', raw_output: { error }, rendered_result: error,
      ...(explicitFailure ? { success: false, status: 'error' } : {}),
    });
    const html = await renderExpandedResult({
      name: normalized.toolName, args: {}, result: normalized.result, success: normalized.success,
    });
    assert.match(html, /data-testid="chat-panel-tool-tree-header-line-text" data-variant="failed"/);
    assert.match(html, /data-testid="chat-panel-tool-execution-details-badge" data-variant="failed"/);
    assert.doesNotMatch(html, /data-variant="success"/);
    assert.ok(html.includes(error.replaceAll("'", '&#x27;')));
  });
}

for (const args of [
  { query: '请输入连接器令牌' },
  { query: 'Credentials', questions: [{ question: 'Enter API KEY' }] },
  { query: 'Choose', questions: [{ question: '更新密码方式', options: [{ label: '自己登录' }] }] },
]) {
  test(`sensitive ask_user result is not exposed in expanded details: ${JSON.stringify(args)}`, async () => {
    const html = await renderExpandedResult({ args, result: "{'answer': 'INVALID_TEST_SECRET_4470'}" });
    assert.doesNotMatch(html, /INVALID_TEST_SECRET_4470/);
    assert.match(html, /chatUi.toolResult.answersInSummary/);
  });
}

for (const scenario of [
  { args: { query: '选择颜色' }, result: '蓝色' },
  { args: { query: '选择颜色', questions: [{ question: '颜色' }] }, result: '蓝色' },
  { name: 'bash', args: { query: 'token' }, result: 'unchanged command output' },
  { args: { query: 'password' }, result: 'Tool unavailable', success: false },
  { args: { query: 'password' }, result: 'Waiting for input', pending: true },
]) {
  test(`unrelated tool results and diagnostics remain visible: ${scenario.result}`, async () => {
    const html = await renderExpandedResult(scenario);
    assert.ok(html.includes(scenario.result));
    assert.doesNotMatch(html, /chatUi.toolResult.answersInSummary/);
  });
}

test('answer text resembling a failure must not bypass display masking', async () => {
  const html = await renderExpandedResult({ args: { query: 'API key' }, result: 'success=False TEST_SECRET' });
  assert.doesNotMatch(html, /TEST_SECRET/);
});
