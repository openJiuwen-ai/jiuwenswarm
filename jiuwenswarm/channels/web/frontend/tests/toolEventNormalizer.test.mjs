import assert from 'node:assert/strict';
import test from 'node:test';
import { JSDOM } from 'jsdom';

import { renderMermaidSvg } from '../node_modules/.cache/tool-event-normalizer/mermaidRuntime.js';
import {
  normalizeToolCallPayload,
  normalizeToolResultPayload,
  plannedGraphToMermaid,
} from '../node_modules/.cache/tool-event-normalizer/toolEventNormalizer.js';

for (const toolName of ['agent_memory_video_submit', 'agent_memory_video_status']) {
  for (const rawKey of ['raw_output', 'rawOutput']) {
    test(`${toolName} completes when ${rawKey} reports a pending video job`, () => {
      const output = { job_id: 'ing-video', status: 'pending', unit_ids: [] };
      const rendered = JSON.stringify(output);
      const normalized = normalizeToolResultPayload({
        tool_result: {
          tool_name: toolName,
          tool_call_id: 'video-call:target',
          [rawKey]: output,
          rendered_result: rendered,
        },
      });
      assert.equal(normalized.success, true);
      assert.equal(normalized.pending, undefined);
      assert.equal(normalized.toolCallId, 'video-call:target');
      assert.equal(normalized.result, rendered);
    });
  }

  test(`${toolName} preserves explicit execution pending, failure and timeout`, () => {
    for (const status of ['pending', 'error', 'timeout']) {
      const normalized = normalizeToolResultPayload({
        tool_name: toolName,
        status,
        raw_output: { job_id: 'ing-video', status: 'pending' },
      });
      assert.equal(normalized.pending, status === 'pending' ? true : undefined);
      assert.equal(normalized.success, status === 'pending');
      assert.equal(normalized.timedOut, status === 'timeout' ? true : undefined);
    }
    const failed = normalizeToolResultPayload({
      tool_name: toolName,
      success: false,
      raw_output: { status: 'pending' },
    });
    assert.equal(failed.pending, undefined);
    assert.equal(failed.success, false);
  });
}

test('other tools retain pending execution semantics from structured output', () => {
  for (const raw_output of [{ status: 'pending' }, { data: { status: 'pending' } }]) {
    const normalized = normalizeToolResultPayload({ tool_name: 'bash', raw_output });
    assert.equal(normalized.pending, true);
    assert.equal(normalized.success, true);
  }
});


function payload(nodes, edges = []) {
  return {
    planned_graph: {
      graph: {
        id: 'plan-1',
        type: 'planned_graph',
        directed: true,
        metadata: { status: 'ready' },
        nodes: Object.fromEntries(
          nodes.map(id => [id, { label: id, metadata: { type: 'skill' } }]),
        ),
        edges,
      },
    },
  };
}

const plannedGraphInit = `%%{init: ${JSON.stringify({
  fontFamily: 'ui-monospace, SFMono-Regular, "SF Mono", Menlo, Monaco, Consolas, monospace',
  themeVariables: { fontSize: '11px', radius: 8 },
})}}%%`;

test('sorts Mermaid-safe nodes and edges deterministically for chains and branches', () => {
  const graph = payload(
    ['final_step', 'middle-step', '123_first_step'],
    [
      { source: 'middle-step', target: 'final_step', relation: 'can_feed' },
      { source: '123_first_step', target: 'middle-step', relation: 'can_feed' },
      { source: '123_first_step', target: 'final_step', relation: 'can_feed' },
    ],
  );

  assert.equal(
    plannedGraphToMermaid(graph),
    [
      plannedGraphInit,
      'flowchart LR',
      '123_first_step("123_first_step")',
      'final_step("final_step")',
      'middle-step("middle-step")',
      '123_first_step --> final_step',
      '123_first_step --> middle-step',
      'middle-step --> final_step',
    ].join('\n'),
  );
});

test('aliases Unicode and Mermaid-conflicting IDs without losing labels or edges', () => {
  const graph = payload(
    ['capability_0', 'class-foo', 'foo--bar', 'ppt大师', '交付总监'],
    [
      { source: 'class-foo', target: 'foo--bar', relation: 'can_feed' },
      { source: 'foo--bar', target: 'ppt大师', relation: 'can_feed' },
      { source: 'ppt大师', target: '交付总监', relation: 'can_feed' },
      { source: '交付总监', target: 'capability_0', relation: 'can_feed' },
    ],
  );
  graph.planned_graph.graph.nodes['ppt大师'].label = 'PPT大师';

  assert.equal(
    plannedGraphToMermaid(graph),
    [
      plannedGraphInit,
      'flowchart LR',
      'capability_0("capability_0")',
      'capability_1("class-foo")',
      'capability_2("foo--bar")',
      'capability_3("PPT大师")',
      'capability_4("交付总监")',
      'capability_1 --> capability_2',
      'capability_2 --> capability_3',
      'capability_3 --> capability_4',
      'capability_4 --> capability_0',
    ].join('\n'),
  );
});

test('renders planned graph labels as literal SVG text without changing graph structure', async t => {
  const { window } = new JSDOM();
  const globals = { window, document: window.document, CSSStyleSheet: window.CSSStyleSheet };
  const previous = Object.getOwnPropertyDescriptors(globalThis);
  t.after(() => {
    for (const key of Object.keys(globals)) {
      if (previous[key]) Object.defineProperty(globalThis, key, previous[key]);
      else delete globalThis[key];
    }
    window.close();
  });
  Object.assign(globalThis, globals);
  // JSDOM has no SVG layout. Keep labels on one row for exact text comparisons.
  window.SVGElement.prototype.getBBox = () => ({ x: 0, y: 0, width: 100, height: 14 });
  window.SVGElement.prototype.getComputedTextLength = () => 100;

  const cases = [
    [
      'quoted task',
      '在 work 目录下编写 hello.py，使其打印 "hello from symphony"，并运行该脚本验证输出。 · 内联角色 · Claude 代码实现专家',
    ],
    ['line breaks and controls', '写入\r\nhello.py\t再运行\u0000脚本\u2028结束', '写入 hello.py 再运行 脚本 结束'],
    ['empty after normalization', ' \r\n\t ', 'task-1'],
    ['Windows paths', String.raw`C:\work\hello.py \\server\share\file \\u0022`],
    ['literal backslash before n', String.raw`C:\new\Names`, 'C:\\\u2060new\\\u2060Names'],
    ['markup and entities', '<b>标签</b> & <br/> &quot; #quot; #34; 1 < 2 > 0'],
    ['code and punctuation', "`hello.py` **bold** 'a' [x](y) {z} | : ; 😀"],
    ['diagram input', 'x") --> extra("y %%{init: {"theme":"dark"}}%% ```'],
    ['direction statement', '说明 direction LR 与 direction TB 的区别'],
  ];
  for (const [name, label, expected = label] of cases) {
    await t.test(name, async () => {
      const raw = payload(['task-1', 'done'], [{ source: 'task-1', target: 'done', relation: 'can_feed' }]);
      raw.planned_graph.graph.nodes['task-1'].label = label;
      const { mermaid } = normalizeToolResultPayload({
        tool_name: 'symphony_compose_graph', success: true, raw_output: raw,
      });
      assert.equal(raw.planned_graph.graph.nodes['task-1'].label, label);
      const svg = await renderMermaidSvg('plannedGraph', mermaid);
      const doc = new window.DOMParser().parseFromString(svg, 'image/svg+xml');
      assert.equal(doc.querySelectorAll('.flowchart-link').length, 1);
      const labels = Array.from(doc.querySelectorAll('.node'), node => node.textContent);
      assert.deepEqual(labels.sort(), ['done', expected].sort());
    });
  }
});

test('renders one arrow per directed pair while preserving the original port mappings', () => {
  const rawOutput = payload(['task-3', 'task-2', 'task-1'], [
    { source: 'task-2', target: 'task-3', relation: 'can_feed' },
    { source: 'task-1', target: 'task-2', relation: 'can_feed', source_output: 'brief', target_input: 'brief' },
    { source: 'task-2', target: 'task-1', relation: 'can_feed' },
    { source: 'task-1', target: 'task-3', relation: 'can_feed' },
    { source: 'task-1', target: 'task-2', relation: 'can_feed', source_output: 'facts', target_input: 'facts' },
  ]);
  const original = structuredClone(rawOutput);
  const result = normalizeToolResultPayload({
    tool_name: 'symphony_compose_graph',
    success: true,
    raw_output: rawOutput,
  });

  assert.deepEqual(
    result.mermaid.split('\n').filter(line => line.includes(' --> ')),
    ['task-1 --> task-2', 'task-1 --> task-3', 'task-2 --> task-1', 'task-2 --> task-3'],
  );
  assert.deepEqual(rawOutput, original);
});

test('falls back when the graph is empty or structurally invalid', () => {
  const invalidGraphs = [
    payload([]),
    { planned_graph: { graph: { nodes: {}, edges: [] } } },
    payload(['valid_id', 'bad.id']),
    payload(['end']),
    payload(['style']),
    {
      planned_graph: {
        graph: { nodes: { first: null, second: {} }, edges: [] },
      },
    },
    payload(['first', 'second'], [
      { source: 'first', target: 'missing', relation: 'can_feed' },
    ]),
    payload(['first', 'second'], [
      { source: 'first', target: 'second', relation: 'depends_on' },
    ]),
  ];
  for (const graph of invalidGraphs) {
    assert.equal(plannedGraphToMermaid(graph), undefined);
  }
});

test('only successful symphony_compose_graph results receive Mermaid', () => {
  const rawOutput = payload(['writer']);
  const composeResult = normalizeToolResultPayload({
    tool_name: 'symphony_compose_graph',
    success: true,
    raw_output: rawOutput,
    result: 'original result',
  });
  assert.equal(
    composeResult.mermaid,
    `${plannedGraphInit}\nflowchart LR\nwriter("writer")`,
  );

  for (const result of [
    { tool_name: 'other_tool', success: true, raw_output: rawOutput },
    { tool_name: 'symphony_compose_graph', success: false, raw_output: rawOutput },
  ]) {
    assert.equal(normalizeToolResultPayload(result).mermaid, undefined);
  }
});

test('shows a deferred memory operation as failed when its tool event reports failure', () => {
  const error = 'AgentMemory add failed (server unavailable).';
  const normalized = normalizeToolResultPayload({
    tool_result: {
      tool_name: 'tool_call',
      tool_call_id: 'call-1',
      success: false,
      status: 'error',
      is_error: true,
      rendered_result: error,
      result: "{'error': 'AgentMemory add failed (server unavailable).', 'success': False}",
    },
  });

  assert.equal(normalized.success, false);
  assert.equal(normalized.pending, undefined);
  assert.match(normalized.result, /AgentMemory add failed/);
});

for (const rawKey of ['raw_output', 'rawOutput']) {
  test(`recognizes an old error-only result in ${rawKey} during live updates and replay`, () => {
    const error = "Deferred tool 'agent_memory_conclude' must be found with tool_search before it can be called.";
    const result = {
      tool_name: 'agent_memory_conclude',
      tool_call_id: 'rejected-1',
      // StreamEventRail publishes the object independently of its str() form
      // and the plain rejection text read by the model.
      [rawKey]: { error },
      result: `{'error': "${error}"}`,
      rendered_result: error,
    };
    for (const event of [result, { tool_result: result }]) {
      const normalized = normalizeToolResultPayload(event);
      assert.equal(normalized.success, false);
      assert.equal(normalized.pending, undefined);
      assert.equal(normalized.toolCallId, 'rejected-1');
      assert.match(normalized.result, /must be found with tool_search/);
    }
  });
}

test('preserves explicit success and pending instead of inferring failure from error data', () => {
  for (const fields of [{ success: true }, { status: 'pending' }, { status: 'complete' }, { pending: true }]) {
    const normalized = normalizeToolResultPayload({
      tool_name: 'inspect', raw_output: { error: 'business data' }, ...fields,
    });
    assert.equal(normalized.success, true);
    assert.equal(normalized.pending, fields.status === 'pending' ? true : undefined);
  }
});

test('does not classify arbitrary business errors or empty error values as failed tools', () => {
  for (const raw_output of [
    { error: '' }, { error: ' ' }, { error: null },
    { error: { message: 'business data' } }, { error: 'sample', count: 1 },
  ]) {
    assert.equal(normalizeToolResultPayload({ tool_name: 'inspect', raw_output }).success, true);
  }
});

test('displays rendered_result instead of the compatibility result string', () => {
  const normalized = normalizeToolResultPayload({
    tool_result: {
      tool_name: 'shutdown_member',
      tool_call_id: 'call-1',
      success: true,
      result: "success=True data={'member_name': 'dev-1'} error=None",
      rendered_result: 'Member shutdown: member_name=dev-1',
    },
  });
  assert.equal(normalized.result, 'Member shutdown: member_name=dev-1');

  const legacy = normalizeToolResultPayload({ tool_name: 'bash', result: 'legacy text' });
  assert.equal(legacy.result, 'legacy text');

  const rawOutputFirst = normalizeToolResultPayload({
    tool_name: 'mcp_weather',
    raw_output: { result: 'Sunny' },
    rendered_result: 'Sunny, 25°C',
    result: "{'result': 'Sunny'}",
  });
  assert.equal(rawOutputFirst.result, 'Sunny');
});

test('preserves MoA receipt text and distinguishes normal empty results from service failures', () => {
  const cases = [
    {
      success: true,
      text: 'Reference consultation completed successfully.\nNo reference content was returned.\nThis is a normal outcome.',
    },
    {
      success: true,
      text: 'Reference consultation completed successfully.\nReceived 1 proposal(s); none passed the quality filter.',
    },
    {
      success: false,
      text: 'Reference consultation is unavailable.\nFailed stage(s): proposal scoring.',
    },
  ];
  for (const { success, text } of cases) {
    const normalized = normalizeToolResultPayload({
      tool_result: {
        tool_name: 'consult_reference_models',
        tool_call_id: 'consult-1',
        success,
        result: "data={'success_count': 1, 'retained_count': 0}",
        rendered_result: text,
      },
    });
    assert.equal(normalized.result, text);
    assert.equal(normalized.success, success);
  }
});

test('normalizeToolCallPayload reads call_goal and callGoal without inventing from display_name', () => {
  const snake = normalizeToolCallPayload({
    tool_call: {
      name: 'read_file',
      arguments: { path: '/workspace/foo.py' },
      tool_call_id: 'call-1',
      call_goal: '调研 openJiuwen 官网信息',
    },
  });
  assert.equal(snake.call_goal, '调研 openJiuwen 官网信息');
  assert.equal(snake.name, 'read_file');

  const camel = normalizeToolCallPayload({
    tool_call: {
      name: 'read_file',
      arguments: {},
      tool_call_id: 'call-2',
      callGoal: 'Research the site',
    },
  });
  assert.equal(camel.call_goal, 'Research the site');

  const legacyDisplay = normalizeToolCallPayload({
    tool_call: {
      name: 'read_file',
      arguments: {},
      tool_call_id: 'call-3',
      display_name: '读取 foo.py',
    },
  });
  assert.equal(legacyDisplay.call_goal, undefined);
  assert.equal(legacyDisplay.display_name, '读取 foo.py');
});

test('tool source is optional event metadata and never comes from arguments', () => {
  const call = { name: 'bash', arguments: { source_skill: 'spoof' } };
  assert.equal(normalizeToolCallPayload({ tool_call: { ...call, source_skill: ' clock ' } }).source_skill, 'clock');
  assert.equal(normalizeToolCallPayload({ ...call, source_skill: 'clock' }).source_skill, 'clock');
  for (const source_skill of [null, undefined, '  ', ['clock'], {}]) {
    assert.equal(normalizeToolCallPayload({ tool_call: { ...call, source_skill } }).source_skill, undefined);
  }
});
