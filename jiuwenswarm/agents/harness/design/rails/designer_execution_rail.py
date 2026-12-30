# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Design-only execution rail: the leader's ``swarmflow`` tool.

Mounts exactly one capability — triggering the canvas execution (graph →
swarmflow compilation → run) from the conversation — together with the system
prompt section that teaches when and how to use it. Mounted only on the
team.design leader profile; every other mode never sees it.

The tool wraps :meth:`StoreNodeSpawner.run_graph` (trigger re-entry guard +
per-graph coordinator) and mirrors the canvas run button's three modes:
no args = run every unproduced node, ``node_id`` = single-node rerun
(overwrites the current output; the previous version is archived into
history), ``node_id`` + ``cascade`` = rerun from that node
through its downstream closure.

Async shape (2026-10-13, mirroring the ``swarmflow()`` tool): a full graph
run is many worker LLM turns plus media generation — the tool call must not
hold the leader's round hostage. ``invoke`` launches the trigger on the
harness's ``async_tool_runtime`` and returns a "launched" message at once;
progress streams to the canvas meanwhile, and the run summary is injected
back as a follow-up message when the trigger finishes. That follow-up round
is report-only: whatever the run status, the leader states the outcome and
waits for the user. ``report_pending`` on the spawner enforces it — run and
rebuild tools refuse until the next user chat round clears it.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.server.runtime.design.readiness import (
    BAD_REQUEST,
    UpstreamNotReadyError,
    refusal_payload,
)

logger = logging.getLogger(__name__)


TOOL_NAME = "swarmflow"
SECTION_NAME = "designer_execution"
# Per-node text preview cap in the tool result: enough for the leader to
# report outcomes, never a full document dump.
_NODE_TEXT_PREVIEW_CHARS = 240
# Run-level error preview: the summary must carry why a trigger failed (a
# compile refusal or setup crash lives on run["error"], not on a node state).
_RUN_ERROR_PREVIEW_CHARS = 500
_REPORT_ONLY_NOTE = (
    "画布运行已结束。本轮只如实向用户汇报下列结果（无论成功或失败），"
    "不要重新运行、不要改图，等待用户下一条消息。"
)
REPORT_ONLY_REFUSAL = (
    "已拒绝：刚结束的运行还在汇报阶段。如实向用户汇报运行结果即可，"
    "是否重跑由用户下一条消息决定。"
)

_PROMPT_CN = """# 画布执行（swarmflow）

用户要求继续已有项目时，依据本节末尾的最新进度判断已完成的工作和下一步。
reusable 表示可复用的数量，remaining 表示待执行的数量。无需读取完整图或查找文件。如果所有节点均可复用，报告已完成。
否则，用户已同意继续执行已有图时，只调用一次无参数 swarmflow，保留可复用的产出。
除非用户明确要求修改或重跑，否则不要重建图或指定已完成的节点。

征得用户同意后，你可以直接触发设计画布的执行（与画布上的运行按钮完全等价）：

- 不带参数：运行所有还没有产出的节点（首次全量运行或补跑新加的节点）。
- 只给 `node_id`：只重跑该节点。新产出直接覆盖当前产出，旧版本归档进 history；下游节点绝不会跟着重跑。
- `node_id` + `cascade=true`：从该节点起连同它的所有下游一起重跑（结果直接覆盖）；上游节点保持现有产出不变，即使它的产出基于更早的输入也原样使用。

调用约定：
- 工具调用**立即返回**（执行在后台进行），进度实时推送到画布；执行结束后你会收到一条运行摘要消息，届时用一两句话如实向用户汇报各节点的结果与状态，不要粘贴全文。
- 收到运行摘要的这一轮**只汇报**：不论成功、部分失败还是全部失败，跑完了就是跑完了。不要再次调用 swarmflow / designer_graph_autorun，也不要为了"修复"而改图；等用户下一条消息再决定。
- 同一时刻只允许一个执行；执行中再次调用会被拒绝，此时告诉用户稍候。
- 若返回 JSON 且 `code` 为 `NEEDS_FULL_RUN`（上游还没有产出），直接改用全量运行（不传 node_id）重试；不要重复同一个 node_id 调用。`code` 为 `BAD_REQUEST` 时按 `message` 修正参数。
- 节点失败时摘要里会带 error，向用户说明失败节点与原因，可以给出建议（改提示词重跑该节点 / 从该节点续跑），但不要自行执行。若 error 说明的是 Settings > Agent 里的生成模型未启用、未配置或端点不支持（如 “is switched off in Settings > Agent” / “is not configured” / “is not one of them”），就直接告诉用户去 Settings > Agent 开启并补全该模型，不要建议改提示词或重跑——那种情况下重跑不会成功。
- 任何时候都不要建议用户"换个模型"或"切换模型"：设计用的是 Settings > Agent 里选定的模型，界面上没有切换模型的入口，建议切换只会让用户白折腾。
- 调用后先告诉用户"已开始执行，画布可看进度"，不要在原地等待结果。

用户用 @ 引用画布节点（消息里带 `[[designer-canvas-refs]]` 块）并提出修改时，这条消息本身就是同意：
改完被引用节点的提示词后，直接调用 `swarmflow(node_id=...)`（不加 cascade）重跑该节点，不要用 ask_user 再确认。
即使提示词里已经包含这次要求（例如上一轮改过但没跑），也要重跑，让画布出现新结果。
只有用户明确说先不跑、或只是在询问该节点时才不运行。

一条消息里 @ 了多个节点时，每个 @ 都是独立的修改请求：按各自 @label 后面跟着的文字分别处理，
不要把多个请求揉成一条合并编辑，也不要因为改了共享的上游节点（例如角色设定图）就漏掉其他被
@ 节点自己的那条请求。逐个节点改完提示词后分别调用 `swarmflow(node_id=...)`（仍然不加 cascade）。
"""

_PROMPT_EN = """# Canvas execution (swarmflow)

After the user agrees, you may trigger the canvas execution directly (same
semantics as the canvas run button):

- No args: run every node that has no output yet (first full run, or catch
  up newly added nodes).
- `node_id` only: rerun just that node. The fresh output overwrites the
  node's current output directly and the previous version is archived into
  history; downstream nodes never re-execute.
- `node_id` + `cascade=true`: rerun that node plus its whole downstream
  closure (outputs overwrite directly); upstream nodes keep their current
  outputs as-is.

When asked to continue an existing project, use the current stage counts
at the end of this section. They show reusable and remaining outputs.
No graph or file lookup is needed to resume. If all nodes
are reusable, report completion. Otherwise, for an approved continuation
of an existing graph, call swarmflow without arguments once. It preserves
reusable outputs. Do not rebuild the graph or target a completed node
unless the user explicitly requests a change or rerun.

Conventions:
- The tool call returns IMMEDIATELY (the run executes in the background);
  progress streams to the canvas meanwhile. A run-summary message is
  delivered to you when it finishes — report each node's outcome truthfully
  in a sentence or two then, never paste full texts.
- The round that receives the run summary is REPORT-ONLY: succeeded,
  partially failed or failed, the run is over. Do not call
  swarmflow / designer_graph_autorun again and do not edit the
  graph to "fix" it; wait for the user's next message.
- Only one execution at a time; a second call while one runs is rejected —
  tell the user to wait.
- When the tool returns JSON with `code: NEEDS_FULL_RUN` (an upstream has no
  output yet), retry immediately as a full run (no `node_id`); do not repeat
  the same `node_id` call. On `BAD_REQUEST`, fix the arguments per `message`.
- Node failures carry an error in the summary: name the node, the reason,
  and you may suggest the next step (edit the prompt and rerun / rerun from
  there) — never carry it out yourself. When that error is a Settings gap
  ("is switched off in Settings > Agent", "is not configured", "is not one of
  them"), tell the user to enable / complete that model in Settings > Agent
  instead of suggesting prompt edits or a rerun — a rerun cannot succeed.
- Never suggest switching or changing the model: Design runs on the model
  picked in Settings > Agent, the canvas has no model switch, and such advice
  only sends the user in circles.
- After launching, tell the user "execution started, watch the canvas" —
  do not wait in place for the result.

When the user references canvas nodes with @ (the message carries a
`[[designer-canvas-refs]]` block) and asks for a change, that message is the
approval: after updating the referenced node's prompt, rerun it with
`swarmflow(node_id=...)` (no cascade) without confirming via ask_user. Rerun
it even if its prompt already contains the request (e.g. it was edited earlier
but never run), so the canvas shows the new result. Only skip the run if the
user says not to run, or is only asking about the node.

When one message @mentions several nodes, each @mention is its own independent
edit request, scoped to the text that follows that node's own @label. Handle
them separately: do not merge several mentions into a single combined edit,
and do not drop a mentioned node's own edit just because another mention's
edit already touched a shared upstream node (e.g. a character sheet). Update
each node's prompt and call `swarmflow(node_id=...)` (still no cascade)
once per mentioned node.
"""


def _run_summary(run: dict[str, Any]) -> str:
    """Compact run digest for the leader's reply (never a full dump)."""
    states = run.get("node_states") or {}
    nodes: dict[str, Any] = {}
    for node_id, state in states.items():
        if not isinstance(state, dict):
            continue
        entry: dict[str, Any] = {"status": state.get("status")}
        text = str(state.get("text") or "")
        if text:
            entry["text"] = text[:_NODE_TEXT_PREVIEW_CHARS]
        error = str(state.get("error") or "")
        if error:
            entry["error"] = error[:200]
        nodes[node_id] = entry
    payload: dict[str, Any] = {
        "run_id": run.get("run_id"),
        "status": run.get("status"),
        "nodes": nodes,
    }
    run_error = str(run.get("error") or "").strip()
    if run_error:
        payload["error"] = run_error[:_RUN_ERROR_PREVIEW_CHARS]
    digest = json.dumps(payload, ensure_ascii=False)
    return f"{_REPORT_ONLY_NOTE}\n{digest}"


class DesignerExecutionRail(DeepAgentRail):
    """Leader-only execution tool + its prompt section (team.design)."""

    priority = 60

    def __init__(self, *, session_id: str) -> None:
        super().__init__()
        self._session_id = session_id
        self._spawner: Any = None
        self._agent: Any = None
        self.system_prompt_builder = None
        self._tool: LocalFunction | None = None

    # ------------------------------------------------------------------
    # tool
    # ------------------------------------------------------------------

    def _build_tool(self) -> LocalFunction:
        spawner = self._spawner

        async def _run_background(task_id: str, inputs: dict[str, Any]) -> str:
            node_id = str(inputs.get("node_id") or "").strip()
            cascade = bool(inputs.get("cascade"))
            node_ids = [node_id] if node_id else None
            try:
                run = await spawner.run_graph(node_ids=node_ids, cascade=cascade)
            except UpstreamNotReadyError as exc:
                return json.dumps(
                    refusal_payload(
                        code=exc.code,
                        message=str(exc),
                        missing_upstream=exc.missing_upstream,
                        suggested_args=exc.suggested_args,
                    ),
                    ensure_ascii=False,
                )
            except RuntimeError as exc:
                return json.dumps(
                    refusal_payload(code="RUN_REFUSED", message=str(exc)),
                    ensure_ascii=False,
                )
            spawner.report_pending = True
            return _run_summary(run)

        async def _run_graph(**kwargs: Any) -> str:
            raw_node_id = kwargs.get("node_id")
            if raw_node_id is not None and not str(raw_node_id).strip():
                return json.dumps(
                    refusal_payload(
                        code=BAD_REQUEST,
                        message="node_id must not be blank; omit it for a full run",
                    ),
                    ensure_ascii=False,
                )
            node_id = str(raw_node_id or "").strip()
            cascade = bool(kwargs.get("cascade"))
            if cascade and not node_id:
                return json.dumps(
                    refusal_payload(
                        code=BAD_REQUEST,
                        message="cascade requires node_id",
                    ),
                    ensure_ascii=False,
                )
            if spawner.report_pending:
                return REPORT_ONLY_REFUSAL
            node_ids = [node_id] if node_id else None
            try:
                # Fail fast, in the leader's turn, when a partial trigger has
                # no upstream output to inline: the run would only end as
                # failed with a raw ValueError toast.
                spawner.ensure_run_ready(node_ids=node_ids, cascade=cascade)
            except UpstreamNotReadyError as exc:
                return json.dumps(
                    refusal_payload(
                        code=exc.code,
                        message=str(exc),
                        missing_upstream=exc.missing_upstream,
                        suggested_args=exc.suggested_args,
                    ),
                    ensure_ascii=False,
                )
            except RuntimeError as exc:
                return json.dumps(
                    refusal_payload(code="RUN_REFUSED", message=str(exc)),
                    ensure_ascii=False,
                )
            mode = "单点重跑" if node_id and not cascade else (
                "从该节点续跑" if node_id else "全量运行"
            )
            task_id = f"swarmflow_{node_id or 'full'}_{id(_run_graph):x}"
            try:
                # Async-tool contract (mirrors swarmflow()): launch on the
                # harness's runtime, return immediately; the summary is
                # injected back as a follow-up message on completion.
                self._agent.async_tool_runtime.launch(
                    task_id,
                    lambda: _run_background(task_id, dict(kwargs)),
                    tool_name=TOOL_NAME,
                    description=f"画布执行（{mode}）",
                )
            except RuntimeError as exc:
                return json.dumps(
                    refusal_payload(code="RUN_REFUSED", message=str(exc)),
                    ensure_ascii=False,
                )
            return (
                f"已开始{mode}：执行在后台进行，进度实时推送到画布。"
                "不要重复调用；执行结束后会收到包含各节点结果的运行摘要，"
                "届时再向用户汇报。"
            )

        card = ToolCard(
            name=TOOL_NAME,
            description=(
                "触发设计画布执行（把当前图编译为工作流并在后台运行）。不带参数="
                "运行所有没有产出的节点；node_id=只重跑该节点（新产出直接覆盖当前"
                "产出，旧版本归档进 history，下游不重跑）；"
                "node_id+cascade=true=从该节点起连同其下游一起"
                "重跑（直接覆盖），上游保持现有产出。调用立即返回，执行在后台进行，"
                "结束后自动收到运行摘要。须先征得用户同意。"
                "被拒绝时返回 JSON：code=NEEDS_FULL_RUN 表示上游无产出，"
                "应改为不传 node_id 全量运行。"
            ),
            input_params={
                "type": "object",
                "properties": {
                    "node_id": {"type": "string"},
                    "cascade": {"type": "boolean"},
                },
            },
        )
        return LocalFunction(card=card, func=_run_graph)

    # ------------------------------------------------------------------
    # rail lifecycle
    # ------------------------------------------------------------------

    def init(self, agent: Any) -> None:
        from jiuwenswarm.server.runtime.design.context import (
            get_design_context_registry,
        )

        context = get_design_context_registry().get(self._session_id)
        if context is None or context.spawner is None:
            logger.warning(
                "[DesignerExecutionRail] session not bound to a designer "
                "graph; tool not mounted: session_id=%s",
                self._session_id,
            )
            return
        self._spawner = context.spawner
        self._agent = agent
        self.system_prompt_builder = getattr(agent, "system_prompt_builder", None)
        self._tool = self._build_tool()
        agent.ability_manager.add_ability(self._tool.card, self._tool)
        logger.info(
            "[DesignerExecutionRail] mounted %s for session %s",
            TOOL_NAME,
            self._session_id,
        )

    def uninit(self, agent: Any) -> None:
        try:
            agent.ability_manager.remove(TOOL_NAME)
        except Exception:  # noqa: BLE001
            logger.debug("[DesignerExecutionRail] tool already absent on uninit")
        if self.system_prompt_builder is not None:
            self.system_prompt_builder.remove_section(SECTION_NAME)
        self._tool = None
        self._spawner = None
        self._agent = None
        self.system_prompt_builder = None

    async def before_model_call(self, ctx: Any) -> None:
        _ = ctx
        if self.system_prompt_builder is None or self._spawner is None:
            return
        # Large graph tool results can be offloaded before the leader sees
        # any node. Only include bounded stage counts, never user prompts.
        progress = self._spawner.resume_progress()
        counts = json.dumps(progress) if progress else ""
        self.system_prompt_builder.add_section(
            PromptSection(
                name=SECTION_NAME,
                content={
                    "cn": _PROMPT_CN + ("\n当前进度 " + counts if counts else ""),
                    "en": _PROMPT_EN + ("\nCurrent progress " + counts if counts else ""),
                },
                priority=60,
            )
        )


__all__ = ["DesignerExecutionRail", "REPORT_ONLY_REFUSAL", "TOOL_NAME"]
