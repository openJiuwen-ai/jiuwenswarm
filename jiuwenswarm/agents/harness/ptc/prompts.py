# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Prompt section templates and ``run_code`` / ``wait_code`` tool descriptions.

Responsibility split (D-03 / Section 5.11.1):
- ``PTCPromptSection`` focuses on strategy, top-level direct exceptions, and the
  frozen deferred-tools catalogue.
- ``run_code.description`` embeds runtime primitives + deterministic TS
  signatures for the locked 11 high-frequency ``DIRECT`` tools (intersected with
  active ``AbilityManager`` registrations).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from jiuwenswarm.agents.harness.ptc.declarations import PTCTypeDeclarationGenerator

_EN_PROMPT_TEMPLATE = """# Programmatic Tool Calling (PTC)

This session runs in **PTC mode**. Instead of invoking individual tools one round at a time, batch multi-step exploration, filtering, loops, and aggregation into a single pure JavaScript script via `run_code`.

## 1. When to Use `run_code` vs Direct Tools
- **Use `run_code` for all `tools.*` capabilities**: Shell (`bash`), file I/O & search (`read_file`, `write_file`, `edit_file`, `grep`, `glob`), todo tracking (`todo_write`), webpage fetching (`fetch_webpage`), skills (`skill_tool`), tool discovery/execution (`tool_search`, `tool_call`), and all deferred capabilities (memory, web search, office docs, LSP, cron, MCP) live inside `run_code`'s `tools` namespace (see `run_code`'s tool description for the high-frequency signatures and runtime primitives). Invoke them inside `run_code`, NOT as top-level calls.
- **Top-level direct exceptions**: Only `run_code`, `wait_code`, user interaction & delivery tools (`ask_user`, `send_file_to_user`, client tools), subagent delegation tools (`task_tool`, `subagent_spawn`, `subagent_wait`, `subagent_send_input`, `subagent_list`, `subagent_close`, `subagent_resume`), and multimodal tools (`visual_question_answering`, `image_ocr`, `generate_image`, audio/video tools) remain top-level. Call them directly outside `run_code` when needed.
- **Keep dedicated-tool preferences inside scripts**: Prefer `tools.read_file`, `tools.edit_file`, `tools.write_file`, `tools.glob`, and `tools.grep` over `tools.bash` whenever they fit.

## 2. Script Execution Strategy
- **Filter and aggregate inside JS**: Do NOT `console.log` raw full files or huge tool outputs. Extract only matched lines, counts, or structured summaries before printing or returning (outer return budget: 24 KB; single tool result cap: 4 MB — paginate large file reads).
- **Use `yield_control()` for long workflows**: After completing a major phase, `console.log` a concise checkpoint and call `await yield_control()`, then continue or abort early with `wait_code(run_id)`.
- **Discovery is mandatory authorization for deferred tools**: A deferred name shown in the catalogue, `ALL_TOOLS`, or model memory is not permission to call it. In the **same script**, first call `await tools.tool_search(...)` and use only the returned tool name and parameters for `await tools.tool_call({ name, args })`; never guess a name/schema or call `tool_call` before discovery. If discovery returns no matching schema, return a not-found result instead of attempting the call.
- **Dynamic tool updates**: Apply any "Deferred-tool directory update" attachment in order; removed tools cannot be called.

## 3. Deferred Script Tools Catalogue (Initial Snapshot)
- Use `tools.tool_search(...)` (signature in `run_code` description) to look up schemas for tools below, then execute with `tools.tool_call({ name, args })` in the same script.
{deferred_catalogue}"""

_ZH_PROMPT_TEMPLATE = """# 程序化工具调用（PTC）

当前会话运行在 **PTC 模式**。不要逐轮零散调用单个工具，而应通过 `run_code` 将多步检索、过滤、循环处理与汇总合并为一段本地执行的纯 JavaScript 脚本一次完成。

## 1. 何时使用 `run_code` 与直调例外
- **所有 `tools.*` 能力统一经 `run_code` 调用**：命令执行（`bash`）、文件读写与搜索（`read_file`、`write_file`、`edit_file`、`grep`、`glob`）、待办管理（`todo_write`）、网页抓取（`fetch_webpage`）、技能读取（`skill_tool`）、工具发现与调用（`tool_search`、`tool_call`）以及所有长尾能力（记忆、联网搜索、办公文档、LSP、定时任务、MCP 等）均位于 `run_code` 的 `tools` 命名空间内（高频工具签名与脚本原语见 `run_code` 工具描述）——请在 `run_code` 脚本中调用，**不要**作为外层工具直接调用。
- **外层直调例外工具**：仅 `run_code`、`wait_code`、用户交互与交付工具（`ask_user`、`send_file_to_user`、客户端工具）、子代理与委派工具（`task_tool`、`subagent_wait`、`subagent_spawn`、`subagent_send_input`、`subagent_list`、`subagent_close`、`subagent_resume`）以及多模态工具族（`visual_question_answering`、`image_ocr`、`generate_image`、音视频工具）保留在外层与 `run_code`/`wait_code` 平级；需要时直接在 `run_code` 外部调用。
- **脚本内沿用专用工具优先原则**：凡有对应专用工具的场景，优先使用 `tools.read_file`、`tools.edit_file`、`tools.write_file`、`tools.glob`、`tools.grep`，而非 `tools.bash`。

## 2. 脚本执行策略
- **在 JS 内过滤与汇总**：切勿 `console.log` 整份大文件或冗长原始输出；请先在脚本中提取命中行、计数或结构化摘要再打印或返回（外层返回预算 `24 KB`；单条工具返回上限 `4 MB`，读取大文件请按行号/分页读取）。
- **长流程善用 `yield_control()`**：完成一个阶段后 `console.log` 简明进度并调用 `await yield_control()`，随后通过 `wait_code(run_id)` 续等或早停纠偏。
- **延迟工具必须先发现再调用**：延迟目录、`ALL_TOOLS` 或模型记忆中出现的工具名不等于已获准调用。必须在**同一脚本内**先调用 `await tools.tool_search(...)`，只使用返回结果中的工具名和参数经 `await tools.tool_call({ name, args })` 执行；禁止猜测工具名/Schema，禁止在发现前调用 `tool_call`。若未发现匹配 Schema，应返回未找到结果，不要尝试调用。
- **动态工具状态优先级**：如收到「deferred 工具目录更新」附件，请按顺序应用最新目录；已移除的工具不可再调用。

## 3. 脚本延迟工具目录（初始快照）
- 使用 `tools.tool_search(...)`（具体签名见 `run_code` 描述）检索下方长尾工具的精确 Schema，随后在同一脚本内通过 `tools.tool_call({ name, args })` 执行。
{deferred_catalogue}"""

_EN_RUN_CODE_HEADER = """Execute a pure JavaScript (ES2024+) statement/function body inside an isolated V8
runtime to batch multi-step tool calls, filtering, loops, and aggregation locally.
The runtime automatically provides the async wrapper, so write only the body.

Rules & Runtime Primitives:
- Pure JS ONLY: top-level `await` and `return` are supported. The runtime automatically provides the async wrapper. Do not wrap the code in `(async () => { ... })()` or another async IIFE, and do not add Markdown code fences. NEVER write TypeScript annotations (`: string`, `interface`, `as Type`), `import`/`export`, `require`, or Node/browser globals (`fs`, `fetch`, `process`, `Buffer`, `setTimeout`, `window`).
- `await tools.<name>(args)`: Invoke any high-frequency tool below (pass inline JS objects, never stringify object args). `Promise.all` / `Promise.allSettled` supported (concurrency cap: 8).
- `ALL_TOOLS`: Read-only `{ name, category, description }[]` snapshot of all callable script tools.
- Deferred tools are discovery-gated: names visible in the deferred catalogue, `ALL_TOOLS`, or memory are not callable by themselves. In the same script, call `await tools.tool_search(...)` first, use its return value according to the TypeScript signature below to identify the matching tool/schema, then use only the returned name and parameters in `await tools.tool_call({ name, args })`; never guess a name/schema or call `tool_call` before discovery. If no schema is returned, return a not-found result.
- `console.log / warn / error(...)`: Emit incremental diagnostic output returned on yield or completion; use `return <value>` to send the structured final result to the model.
- `await yield_control()`: Flush incremental output with `run_id` while keeping the script alive; continue or stop with `wait_code`.
- `ToolCallError`: Rejected on recoverable tool errors with `{ code, toolName, retryable, message }`.
- Waits up to `yield_time_ms` (default 30000, max 120000); returns `Running` + `run_id` if still running or yielded.

Available High-Frequency `tools.*` Signatures (TypeScript reference only — write pure JS!):
```ts
{ts_declarations}
```"""

_ZH_RUN_CODE_HEADER = """在隔离的 V8 执行环境中执行纯 JavaScript（ES2024+）语句体/函数体，将多步工具调用、过滤、循环与汇总在本地一次完成。运行时会自动提供异步外壳，脚本只需填写函数体。

语法约束与运行时原语：
- 仅允许纯 JS：支持顶层 `await` 与 `return`。运行时会自动提供异步外壳，不要再包裹 `(async () => { ... })()` 或其他异步 IIFE，也不要添加 Markdown 代码围栏。严禁 TypeScript 类型注解（`: string`、`interface`、`as Type`）、`import`/`export`、`require` 及 Node/浏览器全局对象（`fs`、`fetch`、`process`、`Buffer`、`setTimeout`、`window`）。
- `await tools.<name>(args)`：异步调用下方高频工具（直接传 JS 对象，勿把对象参数二次序列化为字符串）；支持 `Promise.all` / `Promise.allSettled` 并发（上限 8）。
- `ALL_TOOLS`：只读 `{ name, category, description }[]` 数组，列出全部可在脚本内调用的工具。
- 长尾/延迟工具受发现门控：延迟目录、`ALL_TOOLS` 或记忆中可见的名称本身不可直接调用。必须在同一脚本内先调用 `await tools.tool_search(...)`，只使用返回值中的名称和参数，再调用 `await tools.tool_call({ name, args })`；禁止猜测名称/Schema，禁止在发现前调用 `tool_call`。未返回 Schema 时应返回未找到结果。
- `console.log / warn / error(...)`：输出增量诊断日志，在交回或结束时返回；使用 `return <value>` 向模型返回结构化最终结果。
- `await yield_control()`：主动交回增量输出与 `run_id` 并保持脚本存活，后续用 `wait_code` 续等或早停。
- `ToolCallError`：可恢复子调用失败时 reject，含 `{ code, toolName, retryable, message }`。
- 最多同步等待 `yield_time_ms`（默认 30000，上限 120000）；未完成或主动 yield 时返回 `Running` + `run_id`。

高频 `tools.*` 工具签名（TS 签名仅供参考——脚本务必写纯 JS！）：
```ts
{ts_declarations}
```"""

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
) -> str:
    """Render the ``ptc_programmatic_tools`` system prompt section body."""
    catalogue = PTCTypeDeclarationGenerator.render_deferred_catalogue(deferred_cards)
    template = _ZH_PROMPT_TEMPLATE if _is_zh(language, profile=profile) else _EN_PROMPT_TEMPLATE
    return template.replace("{deferred_catalogue}", catalogue)


def render_run_code_description(
    high_freq_cards: Sequence[Any],
    *,
    language: str = "en",
    profile: str = "work",
) -> str:
    """Render ``run_code`` ToolCard description with同源 TS signatures."""
    ts_decl = PTCTypeDeclarationGenerator.render_ts_declarations(high_freq_cards)
    template = _ZH_RUN_CODE_HEADER if _is_zh(language, profile=profile) else _EN_RUN_CODE_HEADER
    return template.replace("{ts_declarations}", ts_decl)


def render_wait_code_description(*, language: str = "en", profile: str = "work") -> str:
    return WAIT_CODE_DESCRIPTION_ZH if _is_zh(language, profile=profile) else WAIT_CODE_DESCRIPTION_EN


__all__ = [
    "WAIT_CODE_DESCRIPTION_EN",
    "WAIT_CODE_DESCRIPTION_ZH",
    "render_ptc_prompt_section",
    "render_run_code_description",
    "render_wait_code_description",
]
