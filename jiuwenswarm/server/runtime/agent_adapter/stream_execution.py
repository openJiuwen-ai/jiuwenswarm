# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compose request preparation, execution, projection and durable history.

This module has no import of the public facade or extension registry. The facade
supplies routing and compatibility policy through explicit ports; the execution
driver owns SDK output lifetime and each request owns projector/committer state.
"""

# This component implements its adapter owner and deliberately shares its
# private session state. It does not expose that state to external callers.
# pylint: disable=protected-access

from __future__ import annotations

import logging
import asyncio
import time
from dataclasses import dataclass
from contextlib import aclosing
from typing import Any, AsyncIterator, Callable

from agent_gateway.common.mode_matrix import is_team_mode as is_team_runtime_mode
from jiuwenswarm.common.eval_mode import is_single_use_evaluation
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.server.runtime.agent_adapter.method_guard import (
    is_chat_turn_method, method_not_found_stream_payload, req_method_value,
)
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.session.model import TEAM_EXECUTION_CONTEXT_METADATA_KEY
from jiuwenswarm.server.runtime.agent_adapter.user_turn import TEAM_USER_TURN_KEY
from jiuwenswarm.server.runtime.agent_adapter.management_routes import _SKILLDEV_METHODS


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StreamExecutionPorts:
    """Policy and side-effect ports resolved by the composition boundary."""

    restore_chat_send_equipment_params: Callable[..., Any]
    compute_chat_send_mcp_needed: Callable[..., Any]
    append_compact_history_from_payload: Callable[..., Any]
    history_user_content: Callable[..., Any]
    history_user_extra: Callable[..., Any]
    make_a2ui_final_chunk: Callable[..., Any]
    make_a2ui_pending_render_chunk: Callable[..., Any]
    normalize_nested_stream_chunk: Callable[..., Any]
    persist_ask_user_answer_history: Callable[..., Any]
    resolve_final_record_timestamp: Callable[..., Any]
    run_history_io: Callable[..., Any]
    should_defer_a2ui_processing_status: Callable[..., Any]
    should_probe_a2ui_stream: Callable[..., Any]
    should_record_user_history: Callable[..., Any]
    split_a2ui_stream_content: Callable[..., Any]
    extend_a2ui_stream_probe: Callable[..., Any]
    trigger_auto_memory_extraction: Callable[..., Any]
    with_cross_session_history_metadata: Callable[..., Any]
    with_heartbeat_history_metadata: Callable[..., Any]
    with_web_agent_template_metadata: Callable[..., Any]
    with_web_agent_template_payload: Callable[..., Any]
    append_history_record: Callable[..., Any]
    finalize_assistant_response_if_a2ui: Callable[..., Any]
    get_config: Callable[..., Any]
    is_auto_memory_enabled: Callable[..., Any]
    is_memory_enabled: Callable[..., Any]
    supported_memory_session: Callable[..., Any]
    team_a2ui_block_buffer: Callable[..., Any]
    team_plan_approval_payload_error: Callable[..., Any]
    person_drove_turn: Callable
    complete_history_request: Callable
    session_message_owns_completion: Callable
    team_preflight_failure_chunks: Callable
    check_user_input_guard: Callable
    await_history_receipt: Callable
    reload_workspace_quota_policies_if_enabled: Callable
    workspace_quota_exceeded_payload: Callable
    goal_stream_terminal_state: Callable
    goal_stream_identity: Callable
    goal_stream_session_adapter: Callable
    current_goal_stream_terminal_snapshot: Callable
    goal_stream_terminal_identity_matches: Callable
    web_goal_stream_terminal_chunks: Callable


class _GoalStreamSettlement:
    """Track one physical Goal stream until its logical Goal truly settles."""

    def __init__(
        self,
        *,
        request: AgentRequest,
        session_id: str,
        adapter: Any,
        ports: StreamExecutionPorts,
    ) -> None:
        self.request = request
        self.session_id = session_id
        self.adapter = adapter
        self.ports = ports
        self.terminal_observed: bool | None = None
        self.goal_id: str | None = None
        self.goal_revision: int | None = None
        self.terminal_goal: dict[str, Any] | None = None
        # Keep the concrete child alive through façade settlement. The root
        # adapter can evict an idle child immediately after its generator ends.
        self.state_adapter: Any | None = None
        self.emitted = False

    def observe(self, payload: dict[str, Any]) -> None:
        event_type = payload.get("event_type")
        if not isinstance(event_type, str):
            return
        event_goal_id, event_goal_revision = self.ports.goal_stream_identity(payload)
        if event_goal_id:
            self.goal_id = event_goal_id
            self.goal_revision = event_goal_revision
        terminal_state = self.ports.goal_stream_terminal_state(event_type, payload)
        if terminal_state is None:
            return
        # A later lifecycle declaration supersedes an earlier one on the same
        # physical stream. The live record is checked again before emission.
        self.terminal_observed = terminal_state
        if terminal_state is True:
            goal_payload = payload.get("goal")
            self.terminal_goal = (
                dict(goal_payload) if isinstance(goal_payload, dict) else None
            )
        current_adapter = self.ports.goal_stream_session_adapter(
            self.adapter,
            self.session_id,
        )
        if current_adapter is not None:
            self.state_adapter = current_adapter

    def terminal_chunks(self) -> tuple[AgentResponseChunk, ...]:
        if self.emitted or self.terminal_observed is not True:
            return ()
        current_adapter = self.ports.goal_stream_session_adapter(
            self.adapter,
            self.session_id,
        )
        snapshot_adapter = current_adapter or self.state_adapter
        if snapshot_adapter is None:
            return ()
        terminal_state, current_goal_id, current_goal_revision = (
            self.ports.current_goal_stream_terminal_snapshot(
                snapshot_adapter,
                self.session_id,
            )
        )
        identity_matches = self.ports.goal_stream_terminal_identity_matches(
            self.goal_id,
            self.goal_revision,
            current_goal_id,
            current_goal_revision,
        )
        chunks = self.ports.web_goal_stream_terminal_chunks(
            self.request,
            self.session_id,
            True if terminal_state is True and identity_matches else None,
            goal=None if current_goal_id is None else self.terminal_goal,
            goal_id=self.goal_id,
            goal_revision=self.goal_revision,
        )
        if chunks:
            self.emitted = True
        return chunks


class StreamExecutionService:
    def __init__(self, facade: Any, ports: StreamExecutionPorts) -> None:
        self._facade = facade
        self._ports = ports

    async def run(self, request: AgentRequest) -> AsyncIterator[AgentResponseChunk]:
        """处理流式请求.

        支持多 session 并发执行，同 session 内任务按先进后出顺序执行.
        """
        facade = self._facade
        ports = self._ports
        # cron_guard L-WD (issue #5018) state — armed later, right before the
        # stream producer starts (after all pre-stream awaits), so a failure
        # in input building can never leave a registered run behind.
        cron_ctx, cron_ctxvar_token, cron_soft_timer = (None, None, None)
        cron_trip_reason = None
        cron_deadline_on = False
        cron_on_producer_error = None
        cron_on_deadline = None
        # Streaming command.goal: get/pause/clear stay one-shot; set/resume
        # continue into the DeepAdapter attach→set/resume→read path below.
        if request.req_method == ReqMethod.COMMAND_GOAL:
            params = request.params if isinstance(request.params, dict) else {}
            action = str(params.get("action", "get") or "get").strip().lower()
            if action not in {"set", "resume"}:
                try:
                    adapter_kwargs = getattr(facade, "_adapter_kwargs_for_request", None)
                    adapter = facade._ensure_adapter(
                        **(
                            adapter_kwargs(request)
                            if callable(adapter_kwargs)
                            else {"mode": facade._adapter_mode_for_request(request)}
                        )
                    )
                    session_id = facade._session_manager.get_session_id(
                        request.session_id
                    )
                    goal_result = await adapter.handle_goal_command_structured(
                        params, session_id
                    )
                    if goal_result is None:
                        yield AgentResponseChunk(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            payload={
                                "event_type": "chat.error",
                                "error": "Goal command not handled",
                            },
                            is_complete=True,
                        )
                        return
                    result_type = goal_result.get("result_type")
                    if result_type == "goal_error":
                        yield AgentResponseChunk(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            payload={
                                "event_type": "chat.error",
                                "code": goal_result.get("error_code", "goal_error"),
                                "error": goal_result.get(
                                    "error", "goal operation failed"
                                ),
                                "goal": goal_result.get("goal"),
                            },
                            is_complete=True,
                        )
                        return
                    yield AgentResponseChunk(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        payload={
                            "event_type": "goal.snapshot",
                            "action": goal_result.get("action", action),
                            "goal": goal_result.get("goal"),
                            "cleared_goal": goal_result.get("cleared_goal"),
                            "message": goal_result.get("output", ""),
                        },
                        is_complete=True,
                    )
                except Exception as exc:
                    logger.exception(
                        "[JiuWenSwarm] streaming COMMAND_GOAL failed: request_id=%s error=%s",
                        request.request_id,
                        exc,
                    )
                    yield AgentResponseChunk(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        payload={
                            "event_type": "chat.error",
                            "error": f"Goal command error: {exc}",
                        },
                        is_complete=True,
                    )
                return
            # set/resume: fall through to streaming adapter (no user-history write).

        # SkillDev 流式请求：直接委托给 SkillDevService，绕过 ReActAgent
        if request.req_method in _SKILLDEV_METHODS:
            service = facade._get_skilldev_service()
            try:
                async for chunk in service.handle(request):
                    yield chunk
            except Exception as exc:
                logger.error("[JiuWenSwarm] skilldev 流式请求处理失败: %s", exc)
                yield AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload={"event_type": "skilldev.error", "error": str(exc)},
                    is_complete=True,
                )
            return

        # 无状态 RPC（skills / MCP 市场与连接管理 / plugins / Skill Graph）不需要 adapter，
        # 委托给非流式 handler 并包装为单个 chunk，避免触发 adapter 懒初始化。
        # skilldev 已由上面的流式分支处理，这里不会再命中。
        for stateless_handler in (
            facade._handle_skills_request,
            facade._handle_mcp_request,
            facade._handle_session_asset_request,
            facade._handle_plugins_request,
            facade._handle_package_catalog_request,
            facade._handle_assets_package_request,
        ):
            stateless_response = await stateless_handler(request)
            if stateless_response is not None:
                if stateless_response.ok:
                    chunk_payload = stateless_response.payload
                else:
                    # handler 内部捕获异常并以 ok=False 返回时，注入 chat.error
                    # 事件标记，使下游能识别为错误（与非流式 resp.ok 传播等价）。
                    raw_payload = stateless_response.payload
                    error_msg = (
                        raw_payload.get("error", "unknown error")
                        if isinstance(raw_payload, dict)
                        else "unknown error"
                    )
                    chunk_payload = {"event_type": "chat.error", "error": error_msg}
                yield AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload=chunk_payload,
                    is_complete=True,
                )
                return

        if not is_chat_turn_method(request.req_method):
            logger.warning(
                "[JiuWenSwarm] Unhandled stream method: request_id=%s method=%s",
                request.request_id, req_method_value(request.req_method),
            )
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload=method_not_found_stream_payload(request.req_method),
                is_complete=True,
            )
            return

        adapter_kwargs = getattr(facade, "_adapter_kwargs_for_request", None)
        adapter = facade._ensure_adapter(
            **(
                adapter_kwargs(request)
                if callable(adapter_kwargs)
                else {"mode": facade._adapter_mode_for_request(request)}
            )
        )
        validator = getattr(adapter, "validate_auto_permission_workspace_request", None)
        if callable(validator):
            validator(request)

        session_id = facade._session_manager.get_session_id(request.session_id)
        goal_stream_settlement = _GoalStreamSettlement(
            request=request,
            session_id=session_id,
            adapter=adapter,
            ports=ports,
        )
        if isinstance(request.params, dict):
            await ports.restore_chat_send_equipment_params(session_id, request.params)
        query = request.params.get("query", "")

        mode = (
            request.params.get("mode", "") if isinstance(request.params, dict) else ""
        )
        team_flag = (
            request.params.get("team", False)
            if isinstance(request.params, dict)
            else False
        )
        is_team_mode = team_flag or is_team_runtime_mode(mode)
        from jiuwenswarm.server.runtime.agent_adapter.request_completion import RequestCompletion
        single_use = not is_team_mode and is_single_use_evaluation(mode)
        completion = RequestCompletion(request, session_id, is_team_mode=is_team_mode, ports=ports)
        _a2ui_turn = None
        try:
            # proactive_recommendation 是系统触发的推荐指令（不是用户说的话），不写 user
            # history——否则刷新页面会显示"[主动推荐指令] xxx"这种用户没说过的消息。
            # command.goal set history is written only after a successful set inside
            # the DeepAdapter stream path (same success gate as unary process_message).
            params_for_history = request.params if isinstance(request.params, dict) else {}
            history_channel_metadata = (
                dict(request.metadata) if isinstance(request.metadata, dict) else None
            )
            if history_channel_metadata is not None:
                history_channel_metadata.pop(
                    TEAM_EXECUTION_CONTEXT_METADATA_KEY,
                    None,
                )
            await ports.reload_workspace_quota_policies_if_enabled()
            application = request.channel_id == "ag-ui"
            record_user_history = (
                request.req_method != ReqMethod.COMMAND_GOAL
                and ports.should_record_user_history(params_for_history)
            )

            async def persist_user_history():
                if single_use:
                    return
                await ports.run_history_io(
                    ports.append_history_record,
                    session_id=session_id,
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    role="user",
                    content=ports.history_user_content(params_for_history, query),
                    timestamp=time.time(),
                    extra=ports.history_user_extra(params_for_history),
                    channel_metadata=history_channel_metadata,
                    mode=params_for_history.get("mode", "unknown"),
                )

            if record_user_history:
                try:
                    await ports.check_user_input_guard(adapter, request, query)
                    if not application:
                        await persist_user_history()
                except Exception as exc:
                    from jiuwenswarm.enterprise.capabilities.workspace.quota import WorkspaceQuotaExceeded

                    if isinstance(exc, WorkspaceQuotaExceeded):
                        completion.status = "error"
                        yield AgentResponseChunk(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            payload=ports.workspace_quota_exceeded_payload(stream=True),
                            is_complete=True,
                        )
                        return
                    raise
            logger.info(
                "[JiuWenSwarm] 处理流式请求: request_id=%s channel_id=%s session_id=%s sdk=%s",
                request.request_id,
                request.channel_id,
                session_id,
                facade._sdk_name,
            )

            rid = request.request_id
            cid = request.channel_id

            # 仅企业版挂当前 Agent 快照；个人版与缺方法的 facade mock 都不改 yaml 读源。
            from jiuwenswarm.server.runtime.a2ui.integration import (
                begin_enterprise_a2ui,
                refresh_enterprise_a2ui,
            )

            _a2ui_turn = begin_enterprise_a2ui(adapter)
            try:
                inputs, memory_mode, user_turn = await facade._build_inputs_async(request)
            except ports.team_plan_approval_payload_error as exc:
                completion.status = "error"
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload={"event_type": "chat.error", "error": str(exc)},
                    is_complete=False,
                )
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload=None,
                    is_complete=True,
                )
                return

            # Session-level MCP enable: reconcile to explicit mcp ∪ equipment
            # connectors before the agent runs. Always pass a list (never None):
            # empty clears selection when neither side contributes names.
            params = request.params if isinstance(request.params, dict) else {}
            try:
                runtime_binding = await facade._resolve_runtime_binding_for_request(adapter, request, session_id)
            except (OSError, TypeError, ValueError) as exc:
                completion.status = "error"
                yield AgentResponseChunk(
                    request_id=rid, channel_id=cid,
                    payload={"event_type": "chat.error", "error": str(exc)}, is_complete=True,
                )
                return
            reconcile_kwargs = {
                "model_name": params.get("model_name"),
                "history_before_request_id": request.request_id,
                "execution_request": request,
            }
            if runtime_binding is not None:
                reconcile_kwargs["runtime_binding"] = runtime_binding
            if params.get("model_selection") is not None:
                reconcile_kwargs["model_selection"] = params["model_selection"]
            if "moa_enabled" in params:
                reconcile_kwargs["moa_enabled"] = params["moa_enabled"]
            if "moa_model_enabled" in params:
                reconcile_kwargs["moa_model_enabled"] = params["moa_model_enabled"]
            moa_access = getattr(adapter, "moa_access_kwargs", None)
            if callable(moa_access):
                reconcile_kwargs.update(moa_access(request))
            if not single_use or callable(getattr(adapter, "reconcile_session_mcp", None)):
                await facade.reconcile_session_mcp(
                    request.session_id,
                    ports.compute_chat_send_mcp_needed(params),
                    **reconcile_kwargs,
                )
            # reconcile 可能换了当前 Agent 的企业快照；就地更新同一份。
            refresh_enterprise_a2ui(adapter)
            # Team 的交互回答走普通流式路径，不经过 deliver_control_input。
            # 与单 Agent 使用同一落盘格式，按原问题的 params.request_id 配对。
            await ports.persist_ask_user_answer_history(request, session_id, params)

            # Team 模式：把整个 turn 交给 team_helpers。它先用 turn.text（用户原
            # 文）解析 /debug、$member 与 slash，再用同一个 render() 投递，因此
            # leader 收到的信封与单 agent 逐字段一致。
            if is_team_mode:
                inputs[TEAM_USER_TURN_KEY] = user_turn
                logger.info(
                    "[JiuWenSwarm] Team模式 user turn: text=%s",
                    str(user_turn.text)[:100],
                )

            # cloud memory: before chat hook
            plugin_owns_memory = single_use or ports.supported_memory_session(request.params or {})
            if memory_mode == "cloud" and not plugin_owns_memory:
                inputs["memory_block"] = await facade._get_hook_services().before_memory(
                    request
                )

            # cron_guard L-WD (issue #5018): resolve the trusted cron run identity
            # here — after every pre-stream await, right before the producer task
            # is created (the task copies the contextvar at create_task time) — so
            # an exception in input building never leaves a registered run behind.
            # Interactive requests return (None, None, None) and are unaffected.
            try:
                from jiuwenswarm.common.cron_guard.watchdog import (
                    cron_deadline_error,
                    cron_guard_begin,
                    cron_guard_end_async,
                    cron_terminal_state,
                )
                from jiuwenswarm.common.cron_guard.checkpoint_guard import (
                    CronCheckpointQuarantined,
                )
                from jiuwenswarm.common.cron_guard.budget_rail import (
                    CronBudgetExceeded,
                )

                try:
                    cron_ctx, cron_ctxvar_token, cron_soft_timer = cron_guard_begin(
                        request, session_id
                    )
                except CronCheckpointQuarantined as q_exc:
                    logger.warning(
                        "[cron_guard] scheduled run refused at entry: request_id=%s %s",
                        request.request_id, q_exc,
                    )
                    yield AgentResponseChunk(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        payload={
                            "event_type": "chat.error",
                            "reason": "checkpoint_quarantined",
                            "error": str(q_exc),
                        },
                        is_complete=True,
                    )
                    return
                if cron_ctx is not None:
                    from jiuwenswarm.common.cron_guard.config import (
                        get_cron_guard_config as _cg_cfg,
                    )

                    cron_deadline_on = bool(
                        (_cg_cfg().get("deadline") or {}).get("enabled", True)
                    )

                def _cron_on_producer_error(exc: BaseException) -> None:
                    # A producer crash must not land in the ledger as a green
                    # "finished": record a distinguishable reason —
                    # cron_terminal_state maps it to the "failed" terminal state.
                    nonlocal cron_trip_reason
                    if cron_ctx is None:
                        return
                    if isinstance(exc, CronBudgetExceeded):
                        # Budget rail fallback raise (request_force_finish
                        # unavailable): the ledger must record a trip, not a
                        # normal finish.
                        cron_trip_reason = "budget_exceeded"
                        logger.warning(
                            "[cron_guard] budget rail tripped: request_id=%s run_id=%s",
                            request.request_id, cron_ctx.run_id,
                        )
                    else:
                        cron_trip_reason = "producer_error"

                def _cron_on_deadline() -> Exception | None:
                    # asyncio hard deadline fired (issue #5018).
                    nonlocal cron_trip_reason
                    if cron_ctx is None:
                        return None
                    cron_trip_reason = "deadline_exceeded"
                    logger.warning(
                        "[cron_guard] hard deadline fired: request_id=%s run_id=%s base=%ss",
                        request.request_id, cron_ctx.run_id,
                        cron_ctx.base_timeout_seconds,
                    )
                    return cron_deadline_error(cron_ctx)

                cron_on_producer_error = _cron_on_producer_error
                cron_on_deadline = _cron_on_deadline
            except Exception as cg_exc:  # noqa: BLE001 — guard failure = run unguarded
                logger.warning("[cron_guard] entry hook failed (fail-open): %s", cg_exc)

            from jiuwenswarm.server.runtime.agent_adapter.stream_projection import (
                StreamResponsePipeline,
            )

            pipeline = StreamResponsePipeline(
                request=request,
                adapter=adapter,
                session_id=session_id,
                inputs=inputs,
                memory_mode=memory_mode,
                plugin_owns_memory=plugin_owns_memory,
                user_turn=user_turn,
                is_team_mode=is_team_mode,
                ports=ports,
                completion=completion,
                hooks=facade._get_hook_services(),
                queue_capacity=facade.STREAM_QUEUE_MAXSIZE,
                retry_call=facade._make_retry_without_a2ui_call(
                    adapter=adapter, request=request
                ),
                hard_deadline=(
                    cron_ctx.deadline_hard
                    if cron_ctx is not None and cron_deadline_on
                    else None
                ),
                on_producer_error=cron_on_producer_error,
                on_deadline=cron_on_deadline,
            )
            async with aclosing(pipeline.run()) as stream:
                async for chunk in stream:
                    payload = chunk.payload or {}
                    if isinstance(payload, dict):
                        goal_stream_settlement.observe(payload)
                    accepted = payload.get("event_type") == "execution.status" and payload.get("state") == "accepted"
                    if application and record_user_history and accepted:
                        await persist_user_history()
                    if chunk.is_complete:
                        for terminal_chunk in goal_stream_settlement.terminal_chunks():
                            yield terminal_chunk
                    yield chunk
        except (asyncio.CancelledError, GeneratorExit):
            completion.complete("cancelled")
            raise
        except RuntimeError as exc:
            completion.complete("error")
            if not is_team_mode:
                raise
            async for chunk in ports.team_preflight_failure_chunks(
                request.request_id, request.channel_id, session_id, exc,
            ):
                yield chunk
        except Exception:
            completion.complete("error")
            raise
        finally:
            from jiuwenswarm.server.runtime.a2ui.integration import end_enterprise_a2ui

            end_enterprise_a2ui(_a2ui_turn)
            completion.complete()
            # cron_guard L-WD cleanup (issue #5018): cancel the soft timer,
            # reset the contextvar, reap registered processes, write the
            # terminal ledger state, unregister the run.
            if cron_ctx is not None:
                try:
                    await cron_guard_end_async(
                        cron_ctx,
                        cron_ctxvar_token,
                        cron_soft_timer,
                        final_state=cron_terminal_state(cron_trip_reason),
                        trip_reason=cron_trip_reason,
                    )
                except Exception:  # noqa: BLE001
                    logger.debug(
                        "[cron_guard] end hook failed: request_id=%s",
                        request.request_id,
                        exc_info=True,
                    )
