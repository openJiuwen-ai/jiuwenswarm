# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Prompt section templates and ``run_code`` / ``wait_code`` tool descriptions.

Responsibility split (D-03 / Section 5.11.1):
- ``PTCPromptSection`` focuses on strategy, top-level direct exceptions, and the
  frozen deferred-tools catalogue.
- ``run_code.description`` embeds runtime primitives + deterministic TS
  signatures for high-frequency ``DIRECT`` tools (intersected with
  active ``AbilityManager`` registrations).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from jiuwenswarm.agents.harness.ptc.declarations import PTCTypeDeclarationGenerator

_EN_PROMPT_TEMPLATE = """# Programmatic Tool Calling (PTC)

This session runs in **PTC mode**. Instead of invoking individual tools one round at a time, batch multi-step exploration, filtering, loops, and aggregation into a single pure JavaScript script via `run_code`.

## 1. When to Use `run_code` vs Direct Tools
- **Use `run_code` for all `tools.*` capabilities**: Shell (`bash`), file I/O & search (`read_file`, `write_file`, `edit_file`, `grep`, `glob`), todo tracking (`todo_write`), webpage fetching (`fetch_webpage`), skills (`skill_tool`), tool discovery/execution (`tool_search`, `tool_call`), and all deferred capabilities (web search, office docs, LSP, cron, MCP) live inside `run_code`'s `tools` namespace (see `run_code`'s tool description for the high-frequency signatures and runtime primitives). Invoke them inside `run_code`, NOT as top-level calls.
- **One `run_code` per assistant turn**: Only one script may run per session at a time; emitting multiple `run_code` calls in the same turn triggers `ACTIVE_RUN_EXISTS`. Combine independent steps into **one** script; default to the frozen concurrency helpers, and reserve native `Promise.all` for small batches that explicitly require all-or-nothing semantics.
- **Pure JS sandbox only**: There is NO `import`/`export`, `require`, `fs`, `fetch`, `process`, or `setTimeout` inside `run_code`. Perform all file, HTTP, and tool operations exclusively via `await tools.*`.
- **Top-level direct exceptions**: Only `run_code`, `wait_code`, user interaction & delivery tools (`ask_user`, `send_file_to_user`, client tools), subagent delegation tools (`task_tool`, `subagent_spawn`, `subagent_wait`, `subagent_send_input`, `subagent_list`, `subagent_close`, `subagent_resume`), and multimodal tools (`visual_question_answering`, `image_ocr`, `generate_image`, audio/video tools) and the memory tools listed below remain top-level. Call them directly outside `run_code` when needed.
- **Tool choice inside scripts**: Prefer `tools.read_file`, `tools.edit_file`, `tools.write_file`, `tools.glob`, and `tools.grep` for routine file work, and target the given workspace path directly with `tools.glob` (do NOT run `ls -la` or `find` on an unrelated repo/parent root). When you need language-level AST parsing, test execution, or a dedicated tool fails, use `tools.bash` directly (for non-trivial scripts, write a temp file with `tools.write_file` and run it instead of fragile nested inline quoting).

- Call multimodal tools directly from the top-level tool list. Do not search for them or invoke them inside `run_code`.
- When available in the top-level tool list, call the agent memory tools (`agent_memory_conclude`, `agent_memory_search`, `agent_memory_read_md_file`, `agent_memory_edit_md_file`, `agent_memory_delete_md_file`, `agent_memory_continuity_task`) and coding memory tools (`agent_memory_coding_memory_write`, `agent_memory_coding_memory_read`, `agent_memory_coding_memory_edit`) directly. Do not search for them or invoke them inside `run_code`. Follow each tool's memory usage and permission rules.

## 2. Script Execution Strategy
- **Batch full phases into one script**: Avoid using `run_code` as a single-step REPL with 1–2 tool calls per turn. Chain fetch → parse → filter → compute → aggregate inside one script so each turn completes a meaningful phase.
- **Parallelize independent I/O with `helpers.mapConcurrent` (cap 8)**: By default, use the frozen helper for bounded, fault-isolated fan-out instead of handwritten `for` + `Promise.all` loops:
  ```js
  const { ok, failed } = await helpers.mapConcurrent(
    items,
    item => tools.read_file({ file_path: item }),
    8
  );
  return { count: ok.length, failed, sample: helpers.preview(ok[0]?.value) };
  ```
- **Choose the concurrency primitive by failure semantics**: For independent I/O, default to `helpers.mapConcurrent` or `helpers.mapConcurrentStream`; use native `Promise.all` only for small batches when all-or-nothing semantics are explicitly required. Use `Promise.allSettled` or `helpers.mapConcurrent` when partial successes must be preserved.
- **Process completed fan-out results with `helpers.mapConcurrentStream`** when each result can start follow-up work before the remaining items finish. Consume it with `for await`; it yields in completion order, preserves `index`/`item`, and keeps the same cap of 8. Breaking the loop stops new work but does not cancel already-started tools.
  ```js
  for await (const result of helpers.mapConcurrentStream(items, item => tools.read_file({ file_path: item }), 8)) {
    if (result.ok) console.log(`processed ${result.index}`);
  }
  ```
- **Filter and aggregate inside JS (never dump raw payloads)**: Do NOT `console.log` raw full files, raw HTML, long directory listings, or raw `tool_search` outputs. Extract only matched lines, counts, or compact JSON summaries before printing or returning (outer return budget: 24 KB; single tool result cap: 4 MB — paginate large file reads). If an earlier run spilled to `ptc_outputs/*.log`, read and extract only the needed fields inside JS rather than printing the log back verbatim.
- **Use `yield_control()` for long workflows**: After completing a major phase, `console.log` a concise checkpoint and call `await yield_control()`, then continue or abort early with `wait_code(run_id)`.
- **Keep output channels separate**: use `return` only for a compact structured conclusion; use `console.log`/`info`/`warn`/`error` only for one-line progress or short warnings after `yield_control()`. Never print raw tool/file/web payloads or data that is also returned.
- **Use the frozen `helpers` namespace** for common control flow: prefer `helpers.mapConcurrent` for bounded fault-isolated fan-out, `helpers.mapConcurrentStream` when completed items need immediate follow-up processing, `helpers.firstSuccess` for command/environment fallbacks, `helpers.parseResult` for wrapped JSON responses, `helpers.paginate` for cursor/page loops, `helpers.extractUrls` for search-to-fetch links, and `helpers.preview` when returning a compact sample after storing the full value.
- **Discovery is mandatory authorization for deferred tools (session-scoped)**: A deferred name shown in the catalogue, `ALL_TOOLS`, or model memory is not permission to call it. Before a deferred tool's first use in this session, call `await tools.tool_search(...)` (prefer exact tool names from the catalogue below with a small `limit`) and use only the returned tool name and parameters for `await tools.tool_call({ name, args })`; never guess a name/schema or call `tool_call` before discovery. Once discovered in this session, reuse that authorization in the same script or later scripts without repeating `tool_search` unless a catalogue update modifies/removes the tool; extract only needed parameter names instead of logging raw schemas. If discovery returns no matching schema, return a not-found result instead of attempting the call.
- **Dynamic tool updates**: Apply deferred-tool directory updates in order for script discovery. The current top-level tool list is authoritative for direct calls. Even if the latest deferred update labels a top-level tool as removed or unavailable, call it directly without tool_search. Do not call tools absent from both surfaces.

## 3. Deferred Script Tools Catalogue (Initial Snapshot)
- `heartbeat_*` and `cron_*` are deferred. Search for each tool you intend to call, including follow-up tools such as listing after creation. Searching for one does not authorize another.
- Use `tools.tool_search(...)` (signature in `run_code` description) to look up schemas for tools below once before first use, then execute with `tools.tool_call({ name, args })` in the same or subsequent scripts.
{deferred_catalogue}"""

_ZH_PROMPT_TEMPLATE = """# 程序化工具调用（PTC）

当前会话运行在 **PTC 模式**。不要逐轮零散调用单个工具，而应通过 `run_code` 将多步检索、并发读取、过滤计算与汇总合并为一段本地执行的纯 JavaScript 脚本一次完成。

## 1. 何时使用 `run_code` 与直调例外
- **所有 `tools.*` 能力统一经 `run_code` 调用**：命令执行（`bash`）、文件读写与搜索（`read_file`、`write_file`、`edit_file`、`grep`、`glob`）、待办管理（`todo_write`）、网页抓取（`fetch_webpage`）、技能读取（`skill_tool`）、工具发现与调用（`tool_search`、`tool_call`）以及所有延迟能力（联网搜索、办公文档、LSP、定时任务、MCP 等）均位于 `run_code` 的 `tools` 命名空间内（高频工具签名与脚本原语见 `run_code` 工具描述）——请在 `run_code` 脚本中调用，**不要**作为外层工具直接调用。
- **每轮只发起 1 次 `run_code`**：单会话同时只允许 1 个活跃脚本，同一轮并行调用多个 `run_code` 会触发 `ACTIVE_RUN_EXISTS`。多路独立操作必须合并到**同一个脚本内**；默认使用冻结的并发 helper，仅在调用数量很少且明确需要 all-or-nothing 语义时才使用 `Promise.all`。
- **纯 JS 沙箱无宿主模块**：沙箱内不存在 `import`/`export`、`require`、`fs`、`fetch`、`process` 或 `setTimeout`，所有文件、网络与工具操作只能通过 `await tools.*` 完成。
- **外层直调例外工具**：仅 `run_code`、`wait_code`、用户交互与交付工具（`ask_user`、`send_file_to_user`、客户端工具）、子代理与委派工具（`task_tool`、`subagent_wait`、`subagent_spawn`、`subagent_send_input`、`subagent_list`、`subagent_close`、`subagent_resume`）、下方所列的记忆工具以及多模态工具族（`visual_question_answering`、`image_ocr`、`generate_image`、音视频工具）保留在外层与 `run_code`/`wait_code` 平级；需要时直接在 `run_code` 外部调用。
- **脚本内工具选择边界**：常规文件读写与搜索优先使用 `tools.read_file`、`tools.edit_file`、`tools.write_file`、`tools.glob`、`tools.grep`，并直接针对任务给定工作区路径使用 `tools.glob`（**不要**对无关父目录或大仓库根目录运行 `ls -la` / `find`）。当需要语言级解析（如 Python `ast`）、运行测试或专用工具报错时，可直接使用 `tools.bash`（较长脚本优先先用 `tools.write_file` 写临时文件再执行，避免多层引号转义出错）。

- 多模态工具从外层工具列表直接调用，无需通过 `tool_search` 搜索，不能在 `run_code` 内调用。
- 记忆工具（`agent_memory_conclude`、`agent_memory_search`、`agent_memory_read_md_file`、`agent_memory_edit_md_file`、`agent_memory_delete_md_file`、`agent_memory_continuity_task`）及编码记忆工具（`agent_memory_coding_memory_write`、`agent_memory_coding_memory_read`、`agent_memory_coding_memory_edit`）在外层工具列表可用时直接调用，无需通过 `tool_search` 搜索，不能在 `run_code` 内调用。遵守各工具的记忆使用和权限规则。

## 2. 脚本执行策略
- **单脚本完成完整阶段**：避免把 `run_code` 当成每轮只调 1–2 个工具的单步 REPL；尽量在同一脚本内串完「获取 → 解析 → 过滤 → 计算 → 汇总」，减少无谓的 LLM 往返轮次。
- **独立 I/O 默认优先使用 `helpers.mapConcurrent`（上限 8）**：对多个独立文件、URL 或 MCP/API 查询，优先使用冻结 helper 做有界、逐项容错的并发，不要手写 `for` + `Promise.all` 样板：
  ```js
  const { ok, failed } = await helpers.mapConcurrent(
    items,
    item => tools.read_file({ file_path: item }),
    8
  );
  return { count: ok.length, failed, sample: helpers.preview(ok[0]?.value) };
  ```
- **按失败语义选择并发原语**：对独立 I/O，默认优先使用 `helpers.mapConcurrent` 或 `helpers.mapConcurrentStream`；只有调用数量很少且明确需要 all-or-nothing 语义时才直接使用 `Promise.all`。需要保留部分成功结果时，使用 `Promise.allSettled` 或 `helpers.mapConcurrent`。
- **需要边完成边处理扇出结果时使用 `helpers.mapConcurrentStream`**：当一个结果可以在其他项目完成前启动后续操作时，用 `for await` 消费。它按完成顺序产出结果，保留 `index`/`item`，并使用同样的 8 路上限。跳出循环后不再启动新任务，但不会取消已经发出的工具调用。
  ```js
  for await (const result of helpers.mapConcurrentStream(items, item => tools.read_file({ file_path: item }), 8)) {
    if (result.ok) console.log(`已处理 ${result.index}`);
  }
  ```
- **在 JS 内过滤与汇总（严禁打印原始大包）**：切勿把整份源码/日志文件、完整网页 HTML、长目录列表或 `tool_search` 原始结果直接 `console.log`；请先在脚本中提取命中行、计数或紧凑 JSON 摘要再打印或 `return`（外层返回预算 `24 KB`；单条工具返回上限 `4 MB`，大文件请按行号分页读取）。若前一次输出触发截断并落盘到 `ptc_outputs/*.log`，请在脚本中读取并仅提取所需字段，不要整文件原样打印回上下文。
- **长流程善用 `yield_control()`**：完成一个阶段后 `console.log` 简明进度并调用 `await yield_control()`，随后通过 `wait_code(run_id)` 续等或早停纠偏。
- **严格分离输出通道**：`return` 只返回紧凑的结构化结论；`console.log`/`info`/`warn`/`error` 仅用于 `yield_control()` 前后的单行进度或极短告警。严禁打印工具/文件/网页原始内容，也不要把同一份数据同时打印并 `return`。
- **优先使用冻结的 `helpers` 命名空间**处理通用控制流：有界且逐项容错的扇出使用 `helpers.mapConcurrent`，需要及时处理已完成项目时使用 `helpers.mapConcurrentStream`，环境/命令降级使用 `helpers.firstSuccess`，解包嵌套 JSON 使用 `helpers.parseResult`，分页循环使用 `helpers.paginate`，从搜索结果提取链接使用 `helpers.extractUrls`，存储全量数据后返回样本使用 `helpers.preview`。
- **延迟工具必须先发现再调用（会话级授权复用）**：延迟目录、`ALL_TOOLS` 或模型记忆中出现的工具名不等于已获准调用。每个延迟工具在本会话**首次使用前**，必须先调用 `await tools.tool_search(...)`（优先按下方目录中的精确工具名查询并控制较小 `limit`），只使用返回结果中的工具名和参数经 `await tools.tool_call({ name, args })` 执行；禁止猜测工具名/Schema，禁止在发现前调用 `tool_call`。同一会话内已发现的工具可在同一脚本或后续脚本中直接复用该授权，**无需每次重搜**（除非收到目录变更/移除通知）；如需查看参数，仅提取必需字段名，勿将整包 Schema 原样打印。若未发现匹配 Schema，应返回未找到结果，不要尝试调用。
- **动态工具状态优先级**：请按顺序应用 deferred 工具目录更新，仅用于脚本内工具发现。外层直调以当前外层工具列表为准。即使最新 deferred 更新将其中的工具标为移除或不可用，只要当前外层列表仍有该工具，就直接调用，无需 tool_search。两个入口均不存在的工具不可调用。

## 3. 脚本延迟工具目录（初始快照）
- `heartbeat_*` 和 `cron_*` 均为延迟工具。创建后继续查询列表等操作时，也须先检索对应工具；检索一个工具不会授权其他工具。
- 使用 `tools.tool_search(...)`（具体签名见 `run_code` 描述）在首次使用前检索下方长尾工具的精确 Schema，随后在同一脚本或本会话后续脚本内通过 `tools.tool_call({ name, args })` 执行。
{deferred_catalogue}"""

_EN_RUN_CODE_HEADER = """Execute a pure JavaScript (ES2024+) statement/function body inside an isolated V8
runtime to batch multi-step tool calls, filtering, loops, and aggregation locally.
The runtime automatically provides the async wrapper, so write only the body.

Rules & Runtime Primitives:
- Pure JS ONLY: top-level `await` and `return` are supported. The runtime automatically provides the async wrapper. Do not wrap the code in `(async () => { ... })()` or another async IIFE, and do not add Markdown code fences. NEVER write TypeScript annotations (`: string`, `interface`, `as Type`), `import`/`export`, `require`, or Node/browser globals (`fs`, `fetch`, `process`, `Buffer`, `setTimeout`, `window`).
- Single `run_code` per turn: only one script can be active per session (parallel `run_code` calls fail with `ACTIVE_RUN_EXISTS`). Combine independent operations into one script and parallelize them inside JS.
- `await tools.<name>(args)`: Invoke any high-frequency tool below (pass inline JS objects, never stringify object args). For independent multi-file, multi-URL, or multi-MCP calls, default to `helpers.mapConcurrent` or `helpers.mapConcurrentStream`; use native `Promise.all` only for small all-or-nothing batches, and use `Promise.allSettled` or `helpers.mapConcurrent` when partial successes must be preserved.
- `ALL_TOOLS`: Read-only `{ name, category, description }[]` snapshot of all callable script tools.
- Deferred tools are discovery-gated (session-scoped): names visible in the deferred catalogue, `ALL_TOOLS`, or memory are not callable by themselves. Before first use in this session, call `await tools.tool_search(...)`, use its return value according to the TypeScript signature below to identify the matching tool/schema, then use only the returned name and parameters in `await tools.tool_call({ name, args })`; never guess a name/schema or call `tool_call` before discovery. Once discovered in this session, reuse it in the same or later scripts without re-searching unless updated/removed; do not dump raw search schemas to console. If no schema is returned, return a not-found result.
- `console.log / warn / error(...)`: Emit concise incremental progress/summaries only (never dump raw full files, raw HTML, or full search outputs); use `return <value>` to send the compact structured final result to the model.
- `return` and `console.*` are separate output channels: return compact conclusions and reserve console output for one-line progress or short warnings. Never print raw tool/file/web data or duplicate the returned value.
- `helpers` is a frozen pure-JS namespace for bounded fault-isolated concurrency, completion-order streaming, first-success fallback, safe result unwrapping, pagination, URL extraction, and compact previews.
- Prefer `helpers.mapConcurrent`, `helpers.mapConcurrentStream`, `helpers.firstSuccess`, `helpers.parseResult`, `helpers.paginate`, `helpers.extractUrls`, and `helpers.preview` over handwritten fragile boilerplate.
- Never print raw tool/file/web data; use `return` for compact conclusions and use the frozen helpers for common transformations.
- `await yield_control()`: Flush incremental output with `run_id` while keeping the script alive; continue or stop with `wait_code`.
- `ToolCallError`: Rejected on recoverable tool errors with `{ code, toolName, retryable, message }`.
- Waits up to `yield_time_ms` (default 30000, max 120000); returns `Running` + `run_id` if still running or yielded.

Available High-Frequency `tools.*` Signatures (TypeScript reference only — write pure JS!):
```ts
{ts_declarations}
```

Frozen `helpers` signatures (TypeScript reference only — write pure JS!):
```ts
{helpers_declarations}
```"""

_ZH_RUN_CODE_HEADER = """在隔离的 V8 执行环境中执行纯 JavaScript（ES2024+）语句体/函数体，将多步工具调用、并发读取、过滤循环与汇总在本地一次完成。运行时会自动提供异步外壳，脚本只需填写函数体。

语法约束与运行时原语：
- 仅允许纯 JS：支持顶层 `await` 与 `return`。运行时会自动提供异步外壳，不要再包裹 `(async () => { ... })()` 或其他异步 IIFE，也不要添加 Markdown 代码围栏。严禁 TypeScript 类型注解（`: string`、`interface`、`as Type`）、`import`/`export`、`require` 及 Node/浏览器全局对象（`fs`、`fetch`、`process`、`Buffer`、`setTimeout`、`window`）。
- 每轮只发起 1 次 `run_code`：单会话仅允许 1 个活跃脚本（同轮并行发起多个 `run_code` 会报 `ACTIVE_RUN_EXISTS`）；请将多路独立操作合并进同一脚本，默认使用冻结的并发 helper。
- `await tools.<name>(args)`：异步调用下方高频工具（直接传 JS 对象，勿把对象参数二次序列化为字符串）；多文件、多 URL 或多 MCP 独立查询默认使用 `helpers.mapConcurrent` 或 `helpers.mapConcurrentStream`，只有少量调用且明确需要 all-or-nothing 语义时才使用 `Promise.all`；需要保留部分成功结果时使用 `Promise.allSettled` 或 `helpers.mapConcurrent`，避免串行 `await` 循环。
- `ALL_TOOLS`：只读 `{ name, category, description }[]` 数组，列出全部可在脚本内调用的工具。
- 长尾/延迟工具受发现门控（会话级复用）：延迟目录、`ALL_TOOLS` 或记忆中可见的名称本身不可直接调用。本会话首次使用前必须先调用 `await tools.tool_search(...)`，只使用返回值中的名称和参数经 `await tools.tool_call({ name, args })` 执行；禁止猜测名称/Schema，禁止在发现前调用 `tool_call`。同一会话内已发现的工具可在同一脚本或后续脚本直接复用，无需重复搜索（除非工具变更/移除）；勿将原始搜索 Schema 整包打印。未返回 Schema 时应返回未找到结果。
- `console.log / warn / error(...)`：仅输出简明进度或提取后的摘要（切勿整份打印大文件、原始 HTML 或完整搜索结果）；使用 `return <value>` 向模型返回紧凑的结构化最终结果。
- `return` 与 `console.*` 是相互独立的输出通道：`return` 返回紧凑结论，`console.*` 仅输出单行进度或极短告警；严禁打印原始大包或重复 `return` 的数据。
- `helpers` 是冻结的纯 JS 命名空间，用于有界容错并发、按完成顺序流式产出、首成功降级、安全结果解包、分页、URL 提取和紧凑预览。
- 优先使用 `helpers.mapConcurrent`、`helpers.mapConcurrentStream`、`helpers.firstSuccess`、`helpers.parseResult`、`helpers.paginate`、`helpers.extractUrls` 和 `helpers.preview`，不要重复编写易错样板代码。
- 严禁打印原始大包；用 `return` 返回紧凑结论，并优先使用冻结的 helpers 做通用转换。
- `await yield_control()`：主动交回增量输出与 `run_id` 并保持脚本存活，后续用 `wait_code` 续等或早停。
- `ToolCallError`：可恢复子调用失败时 reject，含 `{ code, toolName, retryable, message }`。
- 最多同步等待 `yield_time_ms`（默认 30000，上限 120000）；未完成或主动 yield 时返回 `Running` + `run_id`。

高频 `tools.*` 工具签名（TS 签名仅供参考——脚本务必写纯 JS！）：
```ts
{ts_declarations}
```

冻结的 `helpers` 签名（TS 签名仅供参考——脚本务必写纯 JS！）：
```ts
{helpers_declarations}
```"""

_EN_STORE_GUIDANCE = (
    "\n- `await store(key, value, desc?)` / `await load(key)`: persist JSON-serializable "
    "intermediate results across `run_code` calls in this session (key <= 256 chars, "
    "single value <= 16 MiB, session cap <= 128 MiB; `undefined` is rejected and "
    "`load` returns `undefined` for a missing key). Writes commit on normal completion "
    "or a guest script error, and are discarded on timeout, cancellation, OOM, or an "
    "unawaited store/load promise. After editing a file, re-read it instead of relying "
    "on a stale stored copy. Keep this channel separate from `return` and `console.*`: "
    "only store values that a later script will load. Do not store values that no later "
    "script will load; return compact conclusions and never print the same raw data."
    "\nExample when a later run needs the raw pages:\n"
    "```js\n"
    "const { ok, failed } = await helpers.mapConcurrent(\n"
    "  urls,\n"
    "  url => tools.fetch_webpage({ url }),\n"
    "  8\n"
    ");\n"
    "await store(\"pages\", ok, \"load in a later run\");\n"
    "return { fetched: ok.length, failed, sample: helpers.preview(ok[0]?.value, 400) };\n"
    "```"
)
_ZH_STORE_GUIDANCE = (
    "\n- `await store(key, value, desc?)` / `await load(key)`：在当前会话的多次 `run_code` "
    "间持久化共享 JSON 可序列化中间结果（key ≤ 256 字符，单值 ≤ 16 MiB，会话总配额 ≤ "
    "128 MiB；禁止存入 `undefined`，键不存在时 `load` 返回 `undefined`）。正常结束或脚本 "
    "抛错时提交；超时、取消、OOM 或遗漏 await 时整批丢弃。修改磁盘文件后必须重新读取，勿依赖旧的存储副本。"
    "该通道必须与 `return`、`console.*` 分离：只存储后续脚本会 `load` 的值；不要存储后续脚本不会 `load` 的值；"
    "`return` 紧凑结论，不要把同一份原始数据再次打印。"
    "\n如果后续脚本需要原始网页，可按下面方式保存全量结果并仅返回样本：\n"
    "```js\n"
    "const { ok, failed } = await helpers.mapConcurrent(\n"
    "  urls,\n"
    "  url => tools.fetch_webpage({ url }),\n"
    "  8\n"
    ");\n"
    "await store(\"pages\", ok, \"供后续脚本 load\");\n"
    "return { fetched: ok.length, failed, sample: helpers.preview(ok[0]?.value, 400) };\n"
    "```"
)

_HELPERS_DECLARATIONS = """declare namespace helpers {
  function mapConcurrent<T, R>(items: T[], fn: (item: T, index: number) => Promise<R>, concurrency?: number): Promise<{
    ok: Array<{ index: number; item: T; value: R }>;
    failed: Array<{ index: number; item: T; error: string }>;
  }>;
  function mapConcurrentStream<T, R>(items: T[], fn: (item: T, index: number) => Promise<R>, concurrency?: number): AsyncIterable<
    | { ok: true; index: number; item: T; value: R }
    | { ok: false; index: number; item: T; error: string }
  >;
  function firstSuccess<T>(fns: Array<() => Promise<T>>): Promise<
    | { ok: true; index: number; value: T }
    | { ok: false; errors: Array<{ index: number; error: string }> }
  >;
  function parseResult(raw: unknown): unknown;
  function paginate<T>(fetchPage: (cursor: unknown, pageIndex: number) => Promise<{ items?: T[]; next?: unknown; done?: boolean }>, maxPages?: number): Promise<{
    items: T[];
    pages: number;
    truncated: boolean;
  }>;
  function extractUrls(raw: unknown, limit?: number): string[];
  function preview(value: unknown, maxChars?: number): unknown;
}"""

WAIT_CODE_DESCRIPTION_EN = (
    "Wait for the next incremental output slice of a running PTC script identified "
    "by run_id, or terminate it early with terminate=true."
)
WAIT_CODE_DESCRIPTION_ZH = (
    "按 run_id 续等运行中 PTC 脚本的下一段增量输出，或传 terminate=true 提前终止该脚本并回收 V8 资源。"
)


def _is_zh(language: str, *, profile: str = "work") -> bool:
    if profile == "code":
        return False
    return str(language or "").strip().lower() in {"zh", "cn", "zh-cn", "zh_cn"}


def render_ptc_prompt_section(
    deferred_cards: Sequence[Any],
    *,
    language: str = "en",
    profile: str = "work",
    store_enabled: bool = True,
) -> str:
    """Render the ``ptc_programmatic_tools`` system prompt section body."""
    catalogue = PTCTypeDeclarationGenerator.render_deferred_catalogue(deferred_cards)
    template = _ZH_PROMPT_TEMPLATE if _is_zh(language, profile=profile) else _EN_PROMPT_TEMPLATE
    rendered = template.replace("{deferred_catalogue}", catalogue)
    if store_enabled:
        rendered += _ZH_STORE_GUIDANCE if _is_zh(language, profile=profile) else _EN_STORE_GUIDANCE
    return rendered


def render_run_code_description(
    high_freq_cards: Sequence[Any],
    *,
    language: str = "en",
    profile: str = "work",
    store_enabled: bool = True,
) -> str:
    """Render ``run_code`` ToolCard description with同源 TS signatures."""
    ts_decl = PTCTypeDeclarationGenerator.render_ts_declarations(high_freq_cards)
    template = _ZH_RUN_CODE_HEADER if _is_zh(language, profile=profile) else _EN_RUN_CODE_HEADER
    rendered = template.replace("{ts_declarations}", ts_decl).replace(
        "{helpers_declarations}", _HELPERS_DECLARATIONS
    )
    if store_enabled:
        rendered += _ZH_STORE_GUIDANCE if _is_zh(language, profile=profile) else _EN_STORE_GUIDANCE
    return rendered


def render_wait_code_description(*, language: str = "en", profile: str = "work") -> str:
    return WAIT_CODE_DESCRIPTION_ZH if _is_zh(language, profile=profile) else WAIT_CODE_DESCRIPTION_EN


__all__ = [
    "WAIT_CODE_DESCRIPTION_EN",
    "WAIT_CODE_DESCRIPTION_ZH",
    "render_ptc_prompt_section",
    "render_run_code_description",
    "render_wait_code_description",
]
