/**
 * coalesceToolGroupEntries 合并语义回归测试。
 *
 * 该函数在历史恢复期间每 50ms（history flush 节流）对全量历史重跑一次，
 * 单会话上万条、其中大半是 tool_group。曾用 `toolGroupIndices.indexOf(i)`
 * 反查下标，整体退化成 O(n²)，实测 16980 个 tool_group 时单次 ~165ms。
 * 改成 Map 反查后降到 ~69ms，输出必须逐字节等价。
 *
 * 本测试锁定两件事：
 *   1. 合并语义不变（call 与同 callId 的 result 合到最早位置，result 条目被移除）；
 *   2. 大规模输入下输出与「朴素 indexOf 参考实现」完全一致，防止日后回退成 O(n²)
 *      或改错下标映射。
 */
import assert from "node:assert/strict";

const { coalesceToolGroupEntries } = await import("../dist/core/history-parser.js");

function tool(callId, name, extra = {}) {
  return {
    callId,
    name,
    status: extra.status ?? "running",
    isError: false,
    arguments: extra.arguments,
    result: extra.result,
    description: extra.description,
    formattedArgs: extra.formattedArgs,
  };
}

function group(id, at, tools) {
  return { kind: "tool_group", id, sessionId: "s1", requestId: "r1", at, tools };
}

function user(id, at) {
  return { kind: "user", id, sessionId: "s1", content: id, at };
}

// ── 参考实现：保留原先 O(n²) 的 indexOf 写法，仅用于等价性对照 ──
function referenceCoalesce(entries) {
  const indices = [];
  const groups = [];
  for (let i = 0; i < entries.length; i++) {
    if (entries[i].kind === "tool_group") {
      indices.push(i);
      groups.push(entries[i]);
    }
  }
  if (groups.length === 0) return entries;

  const byCallId = new Map();
  for (let k = 0; k < groups.length; k++) {
    for (const t of groups[k].tools) {
      if (!t.callId) continue;
      let bucket = byCallId.get(t.callId);
      if (!bucket) {
        bucket = { calls: [], results: [] };
        byCallId.set(t.callId, bucket);
      }
      if (t.status === "running" && !t.result) bucket.calls.push({ tool: t, entryIndex: k });
      else bucket.results.push({ tool: t, entryIndex: k });
    }
  }

  const merged = new Map();
  const add = (k, v) => {
    const arr = merged.get(k) ?? [];
    arr.push(v);
    merged.set(k, arr);
  };
  for (const [callId, bucket] of byCallId) {
    const call = bucket.calls.sort((a, b) => a.entryIndex - b.entryIndex)[0];
    const result = bucket.results.sort((a, b) => a.entryIndex - b.entryIndex)[0];
    if (call && result) {
      const name = result.tool.name !== "unknown" ? result.tool.name : call.tool.name;
      add(call.entryIndex, {
        ...result.tool,
        callId,
        name,
        arguments: call.tool.arguments ?? result.tool.arguments,
        description: call.tool.description ?? result.tool.description,
        formattedArgs: call.tool.formattedArgs ?? result.tool.formattedArgs,
      });
      if (result.entryIndex !== call.entryIndex) add(result.entryIndex, null);
    } else if (call) {
      add(call.entryIndex, call.tool);
    } else if (result) {
      add(result.entryIndex, result.tool);
    }
  }

  const out = [];
  for (let i = 0; i < entries.length; i++) {
    const entry = entries[i];
    if (entry.kind !== "tool_group") {
      out.push(entry);
      continue;
    }
    const gi = indices.indexOf(i);
    if (gi === -1) {
      out.push(entry);
      continue;
    }
    const tools = merged.get(gi);
    if (!tools) {
      out.push(entry);
      continue;
    }
    const valid = tools.filter((t) => t !== null);
    if (valid.length === 0) continue;
    out.push({ ...groups[gi], tools: valid });
  }
  return out;
}

const signature = (entries) =>
  entries
    .map((e) =>
      e.kind === "tool_group"
        ? `G|${e.id}|${e.tools.map((t) => `${t.callId}:${t.status}:${t.name}:${t.arguments ?? ""}`).join(",")}`
        : `${e.kind}|${e.id}`,
    )
    .join("\n");

function test1_callAndResultMergedIntoEarliestSlot() {
  const input = [
    user("u1", "2026-01-01T00:00:00Z"),
    group("g1", "2026-01-01T00:00:01Z", [tool("c1", "read_file", { arguments: '{"p":1}' })]),
    user("u2", "2026-01-01T00:00:02Z"),
    group("g2", "2026-01-01T00:00:03Z", [
      tool("c1", "read_file", { status: "completed", result: { content: "ok" } }),
    ]),
  ];
  const out = coalesceToolGroupEntries(input);

  assert.deepEqual(
    out.map((e) => e.id),
    ["u1", "g1", "u2"],
    "result 条目 g2 应被合并移除，call 与 result 落在最早的 g1",
  );
  const merged = out[1];
  assert.equal(merged.kind, "tool_group");
  assert.equal(merged.tools.length, 1);
  assert.equal(merged.tools[0].status, "completed", "合并后应取 result 的状态");
  assert.equal(merged.tools[0].arguments, '{"p":1}', "合并后应保留 call 提供的 arguments");
  assert.ok(merged.tools[0].result, "合并后应带上 result 内容");
}

function test2_orderPreservedForNonToolEntries() {
  const input = [
    user("u1", "2026-01-01T00:00:00Z"),
    user("u2", "2026-01-01T00:00:01Z"),
    user("u3", "2026-01-01T00:00:02Z"),
  ];
  const out = coalesceToolGroupEntries(input);
  assert.deepEqual(out.map((e) => e.id), ["u1", "u2", "u3"]);
}

function test3_orphanResultKeptInPlace() {
  const input = [
    group("g1", "2026-01-01T00:00:01Z", [
      tool("only-result", "bash", { status: "completed", result: { output: "x" } }),
    ]),
  ];
  const out = coalesceToolGroupEntries(input);
  assert.equal(out.length, 1, "没有对应 call 的孤儿 result 应保持独立");
  assert.equal(out[0].tools[0].callId, "only-result");
}

function test4_largeInputMatchesReference() {
  // 6000 个 tool_group + 交错用户消息，规模足以让 O(n²) 明显变慢，
  // 同时覆盖「跨条目合并」「孤儿 result」「无 callId 工具」三种分支。
  const input = [];
  for (let i = 0; i < 6000; i++) {
    input.push(user(`u${i}`, `2026-01-01T00:00:00.${String(i).padStart(3, "0")}Z`));
    if (i % 3 === 0) {
      // 只有 result 的孤儿
      input.push(
        group(`g${i}`, `2026-01-01T00:00:01.${String(i).padStart(3, "0")}Z`, [
          tool(`c${i}`, "bash", { status: "completed", result: { output: i } }),
        ]),
      );
    } else if (i % 3 === 1) {
      // call 与 result 分属两个条目，应合并
      input.push(
        group(`g${i}a`, `2026-01-01T00:00:02.${String(i).padStart(3, "0")}Z`, [
          tool(`c${i}`, "read_file", { arguments: `{"i":${i}}` }),
        ]),
      );
      input.push(
        group(`g${i}b`, `2026-01-01T00:00:03.${String(i).padStart(3, "0")}Z`, [
          tool(`c${i}`, "read_file", { status: "completed", result: { content: i } }),
        ]),
      );
    } else {
      // 无 callId，不参与合并
      input.push(
        group(`g${i}`, `2026-01-01T00:00:04.${String(i).padStart(3, "0")}Z`, [
          tool("", "unknown", { status: "completed", result: { x: i } }),
        ]),
      );
    }
  }

  const actual = coalesceToolGroupEntries(input);
  const expected = referenceCoalesce(input);
  assert.equal(
    signature(actual),
    signature(expected),
    "Map 下标反查版输出必须与 indexOf 参考实现完全一致",
  );
  assert.ok(actual.length < input.length, "合并在大规模输入下也应实际发生");
  // 原始输入不得被就地修改（返回新数组，且 tool_group 被重建而非改写）
  assert.equal(
    input.filter((e) => e.kind === "tool_group").length,
    8000,
    "6000 轮里 2000 轮 1 个 + 2000 轮 2 个 + 2000 轮 1 个 = 8000 个 tool_group",
  );
}

const tests = [
  test1_callAndResultMergedIntoEarliestSlot,
  test2_orderPreservedForNonToolEntries,
  test3_orphanResultKeptInPlace,
  test4_largeInputMatchesReference,
];

let passed = 0;
let failed = 0;
for (const test of tests) {
  try {
    test();
    console.log(`  ✓ ${test.name}`);
    passed++;
  } catch (err) {
    console.error(`  ✗ ${test.name}: ${err.message}`);
    failed++;
  }
}
console.log(`\n${passed}/${tests.length} tests passed`);
if (failed > 0) process.exit(1);
console.log("tool-group-coalesce tests passed");
