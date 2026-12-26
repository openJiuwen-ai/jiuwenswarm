# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Request-owned response projection and durable history lifecycle."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from contextlib import aclosing
from dataclasses import replace
from typing import Any, AsyncIterator

from jiuwenswarm.agents.harness.common.recommendation.prompt_suggestion import USER_INTERACTION_EVENTS
from jiuwenswarm.common.auth.chat_model_errors import annotate_chat_model_error
from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.common.schema.message import EventType
from jiuwenswarm.common.chat_final import (
    FINAL_MODE_APPEND,
    FINAL_MODE_PATCH_SEGMENT,
    ensure_final_mode_inplace,
)
from jiuwenswarm.runtime.session.model import PermissionCardExpiredError
from jiuwenswarm.server.runtime.agent_adapter.evolution_stream_filter import (
    EvolutionSentinelStreamFilter,
    is_no_user_output_sentinel,
    is_silent_evolution_tool_event,
    sanitize_self_check_output,
)
from jiuwenswarm.server.runtime.agent_adapter.execution_driver import ExecutionDriver
from jiuwenswarm.server.runtime.agent_adapter.reasoning_display_mask import (
    ReasoningDisplayMask,
    mask_reasoning_frames,
    release_reasoning_frames,
)
from jiuwenswarm.server.runtime.session.history_io import skips_process_history


logger = logging.getLogger(__name__)


class StreamResponsePipeline:
    """One turn owns its projection state, durable buffers and cleanup barrier."""

    def __init__(
        self,
        *,
        request,
        adapter,
        session_id,
        inputs,
        memory_mode,
        plugin_owns_memory,
        user_turn,
        is_team_mode,
        ports,
        hooks,
        queue_capacity,
        retry_call,
        completion,
    ) -> None:
        self.request = request
        self.completion = completion
        self.adapter = adapter
        self.session_id = session_id
        self.rid = request.request_id
        self.cid = request.channel_id
        self.inputs = inputs
        self.memory_mode = memory_mode
        self.plugin_owns_memory = plugin_owns_memory
        self.user_turn = user_turn
        self.is_team_mode = is_team_mode
        self.ports = ports
        self.hooks = hooks
        self.driver = ExecutionDriver(self._owned_adapter_stream, capacity=queue_capacity)
        self.stream_queue = self.driver.queue
        self.stream_done = self.driver.done
        from jiuwenswarm.server.runtime.agent_adapter.history_committer import (
            HistoryCommitter,
        )
        from jiuwenswarm.server.runtime.agent_adapter.stream_projector import (
            StreamProjector,
        )

        self.projector = StreamProjector(
            block_buffer=self.ports.team_a2ui_block_buffer(),
            split_probe=self.ports.split_a2ui_stream_content,
            extend_probe=self.ports.extend_a2ui_stream_probe,
        )

        async def write_stream_history(**record) -> None:
            await self.ports.run_history_io(self.ports.append_history_record, wait_for_write=True, **record)

        self.history_committer = HistoryCommitter(
            history_user_extra=ports.history_user_extra,
            params=self.request.params,
            session_id=self.session_id,
            request_id=self.rid,
            channel_id=self.cid,
            write_record=write_stream_history,
            decorate_web=self.ports.with_web_agent_template_metadata,
            decorate_heartbeat=self.ports.with_heartbeat_history_metadata,
            decorate_cross_session=self.ports.with_cross_session_history_metadata,
            resolve_final_timestamp=self.ports.resolve_final_record_timestamp,
        )

        self.repair_call = getattr(self.adapter, "repair_model_response", None)
        self.retry_without_a2ui_call = retry_call

        # proactive 请求：source 标记在 request.params 里，由外层 proactive_adapter
        # 消费流时注入到 chunk。这里（生产端）收不到注入后的 source，只能自己按同一
        # 规则判定"话术轮"：工具轮总结 final / 延续轮 final 不带 proactive 标记落盘，
        # 只有最后一个非工具轮非空 final（=推荐话术）落盘带 source/rec_id——否则刷新
        # 后 history 里每一条 chat.final 都带 rec_id，被渲染成多张推荐卡片（bug）。
        # "最后一个"要等流结束才能确定，故缓存话术轮候选、流末补落。
        # Upstream removed the engine; legacy markers must not create new cards.
        self.is_proactive_request = False
        self.proactive_pending_final: dict[str, Any] | None = None
        # 自上一个 chat.final 以来是否出现过 chat.tool_call（用于识别工具轮总结 final）。
        self.saw_proactive_tool_call_since_final = False
        self._evolution_sentinel_filter = EvolutionSentinelStreamFilter()
        # Created by the first frame that carries reasoning; None until then.
        self.reasoning_mask: ReasoningDisplayMask | None = None

    def _silent_evolution_tool_names(self) -> frozenset[str]:
        names = getattr(self.adapter, "silent_evolution_tool_names", None)
        if not names:
            return frozenset()
        return frozenset(names)

    def _should_use_stream_sentinel_filter(self) -> bool:
        return not bool(
            getattr(self.adapter, "handles_evolution_self_check_in_stream", False)
        )

    async def _persist_proactive_final_record(
        self,
        *,
        content: str,
        payload: dict[str, Any],
        marked: bool,
    ) -> None:
        """落盘 proactive 流的一条 chat.final 记录。

        marked=True（话术轮/最后一个非工具轮非空 final）时带
        source/proactive_rec_id，刷新后前端渲染成推荐卡片；否则为普通
        气泡（工具轮总结、延续轮文本等不参与卡片渲染）。
        """
        extra_fields: dict[str, Any] = {
            k: v
            for k, v in payload.items()
            if k not in ("event_type", "event", "content")
        }
        if marked:
            # 只给话术轮补 proactive 标记（请求级参数仅这一条记录消费）。
            for pk in (
                "source",
                "proactive_type",
                "proactive_target",
                "automation",
                "proactive_rec_id",
            ):
                if pk not in extra_fields and pk in self.request.params:
                    extra_fields[pk] = self.request.params[pk]
        extra_fields = (
            self.history_committer.attach_reasoning_content(extra_fields) or {}
        )
        extra_fields = (
            self.ports.with_cross_session_history_metadata(
                self.ports.with_heartbeat_history_metadata(
                    self.ports.with_web_agent_template_metadata(
                        extra_fields,
                        self.request.params,
                        self.cid,
                        event_type="chat.final",
                    ),
                    self.request.params,
                ),
                self.request.params,
            )
            or {}
        )
        await self.ports.run_history_io(
            self.ports.append_history_record,
            wait_for_write=True,
            session_id=self.session_id,
            request_id=self.rid,
            channel_id=self.cid,
            role="assistant",
            event_type="chat.final",
            content=content,
            timestamp=self.ports.resolve_final_record_timestamp(
                event_type="chat.final",
                segment_started_at=None,
                extra_fields=extra_fields,
            ),
            extra=extra_fields if extra_fields else None,
            mode=self.request.params.get("mode", "unknown"),
        )

    async def _finalize_team_a2ui_block(
        self, payload: dict[str, Any], decision: Any
    ) -> None:
        try:
            finalized = await self.ports.finalize_assistant_response_if_a2ui(
                decision.raw_block,
                channel=self.cid,
                user_query=self.user_turn.text,
                request_id=f"{self.rid}:{decision.key[0]}:{decision.key[1]}",
                repair_call=self.repair_call,
                retry_without_a2ui_call=self.retry_without_a2ui_call,
            )
        except Exception:  # noqa: BLE001
            logger.exception(
                "Team A2UI local finalization failed: request_id=%s round=%s member=%s",
                self.rid,
                decision.key[0],
                decision.key[1],
            )
            finalized = decision.raw_block
        await self.stream_queue.put(
            (
                "team_a2ui_finalized",
                (payload, decision, finalized),
            )
        )

    def _should_update_final_answer_content(
        self,
        content: str,
        payload: Mapping[str, Any] | None,
    ) -> bool:
        """Guard existing final answer text against overwrite by evolution follow-up rounds."""
        if not content:
            return False
        is_evo_followup = bool(
            isinstance(payload, Mapping) and payload.get("evolution_followup")
        )
        if is_evo_followup and (
            self.projector.final_answer_content
            or self.projector.final_answer_chunks
        ):
            return False
        return True

    def _schedule_team_a2ui_block(self, payload: dict[str, Any], decision: Any) -> None:
        logger.info(
            "Team A2UI block finalization scheduled: request_id=%s round=%s member=%s",
            self.rid,
            decision.key[0],
            decision.key[1],
        )
        self.projector.team_a2ui_tasks[decision.key] = asyncio.create_task(
            self._finalize_team_a2ui_block(payload, decision)
        )

    async def _owned_adapter_stream(self) -> AsyncIterator[Any]:
        """The adapter's stream; each accepted input is owned before it is queued."""

        async with aclosing(self.adapter.process_message_stream_impl(self.request, self.inputs)) as stream:
            async for chunk in stream:
                self.history_committer.own_input(getattr(chunk, "payload", None))
                yield chunk

    async def _persist_undelivered_inputs(self) -> None:
        from jiuwenswarm.server.runtime.agent_adapter.external_harness_helpers import (
            take_undelivered_input_boundaries,
        )

        await self.history_committer.persist_undelivered_inputs(
            take_undelivered_input_boundaries(self.adapter, self.rid)
        )

    async def run(self) -> AsyncIterator[AgentResponseChunk]:
        self.driver.start()
        application_terminal = None
        try:
            async with aclosing(self._consume()) as stream:
                async for chunk in stream:
                    self.completion.observe(chunk)
                    payload = chunk.payload or {}
                    if (self.cid == "ag-ui" and payload.get("event_type") == "execution.status"
                            and payload.get("state") != "accepted"):
                        if payload.get("state") in {"completed", "waiting_client_tools"}:
                            await self.history_committer.persist_pending_final_text()
                        application_terminal = chunk
                        continue
                    yield chunk
        finally:
            unfinished_a2ui_tasks = [
                task
                for task in self.projector.team_a2ui_tasks.values()
                if not task.done()
            ]
            for task in unfinished_a2ui_tasks:
                task.cancel()
            try:
                # Close the request's adapter stream and detach its Team waiter
                # before awaiting history writes that can stall after disconnect.
                await self.driver.close()
            finally:
                try:
                    if unfinished_a2ui_tasks:
                        await asyncio.gather(*unfinished_a2ui_tasks, return_exceptions=True)
                    await self.history_committer.persist_team_member_pending()
                    # proactive 请求：流结束时把缓存的话术轮 final 补落（带 source/rec_id）。
                    # 流里的非空 final 都被延迟到此刻按序落盘，只有最后一个非工具轮 final
                    # （=推荐话术）带 proactive 标记，其余（工具轮总结/延续轮）为普通气泡。
                    if (
                        self.is_proactive_request
                        and self.proactive_pending_final is not None
                    ):
                        await self._persist_proactive_final_record(
                            content=str(self.proactive_pending_final["content"]),
                            payload=self.proactive_pending_final["payload"],
                            marked=True,
                        )
                    # Goal streams may never get a trailing chat.final while Goal still
                    # runs; flush pending body so history restore matches what was shown.
                    # Non-Goal: on producer cancel (stop / disconnect / output_detached)
                    # with shown body, persist a partial final for refresh restore; other
                    # failures still persist reasoning only (!4703).
                    # Read cancellation after driver.close(); do not use completion.status
                    # (complete("cancelled") runs outside stream_execution, after this finally).
                    if self.history_committer.saw_goal_stream_output:
                        await self.history_committer.persist_pending_final_text()
                    else:
                        pending_body = "".join(self.history_committer.pending_final_chunks)
                        if self.driver.cancellation is not None and pending_body:
                            await self.history_committer.persist_pending_final_text(
                                partial=True,
                            )
                        await self.history_committer.persist_pending_reasoning()
                finally:
                    # Once the producer has stopped, nothing more is accepted.
                    await self._persist_undelivered_inputs()

        self.driver.raise_if_cancelled()
        async with aclosing(self._finish(application_terminal)) as stream:
            async for chunk in stream:
                yield chunk

    async def _consume(self) -> AsyncIterator[AgentResponseChunk]:
        _yielded_from_queue = 0
        logger.info(
            "[JiuWenSwarm] consumer loop starting: request_id=%s is_team=%s",
            self.rid,
            self.is_team_mode,
        )
        while (
            not self.stream_done.is_set()
            or not self.stream_queue.empty()
            or bool(self.projector.team_a2ui_tasks)
        ):
            try:
                item = await asyncio.wait_for(self.stream_queue.get(), timeout=0.1)
            except asyncio.TimeoutError:
                continue

            event_type, data = item
            if event_type == "team_a2ui_finalized":
                original_payload, decision, finalized = data
                self.projector.team_a2ui_tasks.pop(decision.key, None)
                pending_final = self.projector.team_a2ui_pending_finals.pop(
                    decision.key, None
                )
                if pending_final is not None:
                    self.projector.team_a2ui_blocks.remember_finalized(
                        decision.key,
                        decision.raw_block,
                        finalized,
                    )
                    replay = self.projector.team_a2ui_blocks.consume(
                        pending_final,
                        "chat.final",
                        str(pending_final.get("content") or ""),
                    )
                    if replay is not None and replay.raw_block:
                        self._schedule_team_a2ui_block(pending_final, replay)
                        continue
                    replay_content = replay.replacement if replay is not None else None
                    output_payload = {
                        **pending_final,
                        "content": replay_content or finalized,
                        "session_id": self.session_id,
                    }
                elif decision.finalize_whole_event:
                    output_payload = {
                        **original_payload,
                        "event_type": "chat.final",
                        "content": finalized,
                        "session_id": self.session_id,
                    }
                else:
                    self.projector.team_a2ui_blocks.remember_finalized(
                        decision.key,
                        decision.raw_block,
                        finalized,
                    )
                    output_payload = {
                        **original_payload,
                        "content": f"{finalized}{decision.trailing}",
                    }
                output_payload["_team_a2ui_finalized"] = True
                data = AgentResponseChunk(
                    request_id=self.rid,
                    channel_id=self.cid,
                    payload=output_payload,
                    is_complete=False,
                )
                event_type = "chunk"
            _yielded_from_queue += 1
            if _yielded_from_queue <= 3:
                _pl = getattr(data, "payload", None) if event_type == "chunk" else None
                _et = _pl.get("event_type", "") if isinstance(_pl, dict) else ""
                logger.info(
                    "[JiuWenSwarm] consumer loop yield #%s: request_id=%s event_type=%s item_type=%s",
                    _yielded_from_queue,
                    self.rid,
                    _et,
                    event_type,
                )

            if event_type == "error":
                if isinstance(data, PermissionCardExpiredError):
                    # The Worker settles refused answers. Do not append a failed assistant turn.
                    raise data
                if isinstance(data, asyncio.CancelledError):
                    logger.info("[JiuWenSwarm] 流式处理被中断: request_id=%s", self.rid)
                    raise data
                # Surface exception class so consumers can classify
                # failures structurally instead of regexing the message.
                error_type = (
                    type(data).__name__ if isinstance(data, BaseException) else ""
                )
                error_payload: dict[str, Any] = {
                    "event_type": "chat.error",
                    "error": str(data),
                }
                if error_type:
                    error_payload["error_type"] = error_type
                annotate_chat_model_error(error_payload, self.session_id)
                await self.ports.run_history_io(
                    self.ports.append_history_record,
                    wait_for_write=True,
                    session_id=self.session_id,
                    request_id=self.rid,
                    channel_id=self.cid,
                    role="assistant",
                    event_type="chat.error",
                    content=str(data),
                    timestamp=time.time(),
                    mode=self.request.params.get("mode", "unknown"),
                    extra=self.ports.with_heartbeat_history_metadata(
                        {key: error_payload[key] for key in ("error_type", "code", "upstream") if key in error_payload},
                        self.request.params,
                    ),
                )
                error_chunk = AgentResponseChunk(
                    request_id=self.rid,
                    channel_id=self.cid,
                    payload=error_payload,
                    is_complete=False,
                )
                for masked in mask_reasoning_frames(self, error_chunk):
                    yield masked
            else:
                if isinstance(data, AgentResponseChunk):
                    async with aclosing(self._project_chunk(data)) as stream:
                        async for output in stream:
                            for masked in mask_reasoning_frames(self, output):
                                yield masked
                elif isinstance(data, dict) and isinstance(data.get("event_type"), str):
                    async with aclosing(self._project_mapping(data)) as stream:
                        async for output in stream:
                            for masked in mask_reasoning_frames(self, output):
                                yield masked
        for masked in release_reasoning_frames(self):
            yield masked

    async def _project_chunk(
        self, data: AgentResponseChunk
    ) -> AsyncIterator[AgentResponseChunk]:
        # The facade owns transport completion, including producer cleanup
        # and post-processing after a nested stream's terminal marker.
        data = self.ports.normalize_nested_stream_chunk(data)
        if data is None:
            return
        phase_payload = data.payload if isinstance(data.payload, dict) else {}
        phase_event = phase_payload.get("event_type")
        if phase_event == "chat.input_received":
            await self.history_committer.persist_input_boundary(phase_payload)
            self.history_committer.output_phase_metadata["output_suppressed"] = True
            yield data
            return
        if phase_event == "chat.output_phase":
            # An automatic Goal attempt changes model phase, not
            # the visible bubble. Only consumed user input starts
            # a new segment and closes the suppressed old tail.
            if phase_payload.get("applied_input_ids"):
                await self.history_committer.persist_pending_final_text()
                await self.history_committer.persist_pending_reasoning()
                self.history_committer.output_phase_metadata = {}
                self.history_committer.final_content = ""
            self.history_committer.output_phase_metadata["output_phase_id"] = (
                phase_payload["output_phase_id"]
            )
        elif phase_payload.get("output_phase_id"):
            # A stream-end final is visible even if steering was
            # never consumed. Persist buffered hidden output with
            # its own visibility before accepting that control.
            if self.history_committer.output_phase_metadata.get(
                "output_suppressed"
            ) and not phase_payload.get("output_suppressed"):
                await self.history_committer.persist_pending_final_text()
                await self.history_committer.persist_pending_reasoning()
            self.history_committer.output_phase_metadata = {
                key: phase_payload[key]
                for key in ("output_phase_id", "output_suppressed")
                if key in phase_payload
            }
        if isinstance(data.payload, dict):
            payload_event_type = data.payload.get("event_type")
            enriched_payload = self.ports.with_web_agent_template_payload(
                data.payload,
                self.request.params,
                self.cid,
                event_type=(
                    payload_event_type if isinstance(payload_event_type, str) else None
                ),
            )
            if enriched_payload is not data.payload:
                data = replace(data, payload=enriched_payload)
            if payload_event_type == "chat.error":
                error_payload = dict(data.payload)
                annotate_chat_model_error(error_payload, self.session_id)
                data = replace(data, payload=error_payload)
        if isinstance(data.payload, dict) and isinstance(
            data.payload.get("event_type"), str
        ):
            et = str(data.payload.get("event_type"))
            if is_silent_evolution_tool_event(data.payload, self._silent_evolution_tool_names()):
                if self._should_use_stream_sentinel_filter():
                    flushed = self._evolution_sentinel_filter.flush_buffered_delta()
                    if flushed:
                        self.projector.final_answer_chunks.append(flushed)
                        flushed_payload = {"event_type": "chat.delta", "content": flushed}
                        self.history_committer.note_durable_pending_final_delta(
                            flushed, flushed_payload
                        )
                        yield AgentResponseChunk(
                            request_id=data.request_id,
                            channel_id=data.channel_id,
                            payload=flushed_payload,
                            is_complete=False,
                        )
                return
            self.history_committer.note_goal_stream_payload(et, data.payload)
            should_record = (et.startswith("chat.") and et != "chat.moa_status") or et == "context.usage"
            if et == "chat.subtask_update" and data.payload.get("_cua_cancel_history_persisted"):
                payload = dict(data.payload)
                payload.pop("_cua_cancel_history_persisted")
                data = replace(data, payload=payload)
                should_record = False
            final_segment_started_at: float | None = None
            final_segment_order = None
            if not should_record and et == EventType.TEAM_MESSAGE.value:
                should_record = True
            if et == "context.compression_state":
                await self.ports.run_history_io(
                    self.ports.append_compact_history_from_payload,
                    payload=data.payload,
                    session_id=self.session_id,
                    request_id=self.rid,
                    channel_id=self.cid,
                    mode=self.request.params.get("mode", "unknown"),
                )

            payload_content = str(data.payload.get("content", ""))
            locally_finalized = bool(data.payload.get("_team_a2ui_finalized"))
            if locally_finalized:
                next_payload = dict(data.payload)
                next_payload.pop("_team_a2ui_finalized", None)
                data = replace(data, payload=next_payload)
            if (
                self.is_team_mode
                and not locally_finalized
                and et in {"chat.delta", "chat.final"}
            ):
                direct_payloads, next_payload = self.projector.process_team_payload(
                    data.payload, self._schedule_team_a2ui_block
                )
                for direct_payload in direct_payloads:
                    yield replace(
                        data,
                        payload=direct_payload,
                        is_complete=False,
                    )
                if next_payload is None:
                    return
                data = replace(data, payload=next_payload)
                et = str(next_payload.get("event_type") or et)
                payload_content = str(next_payload.get("content", ""))
            a2ui_split = None
            if (
                self.ports.should_probe_a2ui_stream(is_team_mode=self.is_team_mode)
                and et in {"chat.delta", "chat.final"}
                and payload_content
            ):
                a2ui_split = self.projector.probe(payload_content)
            if self.ports.should_defer_a2ui_processing_status(
                suppress_a2ui_stream=self.projector.suppress_a2ui_stream,
                event_type=et,
                payload=data.payload,
            ):
                logger.info(
                    "A2UI processing_status=false deferred until finalization: "
                    "request_id=%s",
                    self.rid,
                )
                return
            if self.is_team_mode and await self.history_committer.handle_team_member_event(data.payload):
                yield data
                return
            if et == "chat.delta":
                if self._should_use_stream_sentinel_filter():
                    emit_delta, resolved_delta = self._evolution_sentinel_filter.consume_delta(
                        payload_content
                    )
                    if not emit_delta:
                        return
                    if resolved_delta != payload_content:
                        payload_content = resolved_delta
                        updated_payload = dict(data.payload)
                        updated_payload["content"] = resolved_delta
                        data = replace(data, payload=updated_payload)
                self.projector.final_answer_chunks.append(payload_content)
                if self.projector.suppress_a2ui_stream or a2ui_split is not None:
                    first_a2ui_suppression = not self.projector.suppress_a2ui_stream
                    if first_a2ui_suppression:
                        logger.info(
                            "A2UI stream suppression activated: request_id=%s event_type=%s",
                            self.rid,
                            et,
                        )
                    self.projector.suppress_a2ui_stream = True
                    if a2ui_split is not None and a2ui_split[0]:
                        prefix_payload = dict(data.payload)
                        prefix_payload["content"] = a2ui_split[0]
                        yield AgentResponseChunk(
                            request_id=data.request_id,
                            channel_id=data.channel_id,
                            payload=prefix_payload,
                            is_complete=False,
                        )
                    if (
                        first_a2ui_suppression
                        and not self.projector.a2ui_pending_render_sent
                    ):
                        yield self.ports.make_a2ui_pending_render_chunk(
                            request_id=self.rid, channel_id=self.cid
                        )
                        self.projector.a2ui_pending_render_sent = True
                    return
                self.history_committer.note_durable_pending_final_delta(
                    payload_content, data.payload
                )
                should_record = False
            elif et == "chat.llm_call_start" and data.payload.get("team_output_segment_id"):
                await self.history_committer.persist_pending_final_text()
            elif et == "chat.llm_call_end" and is_no_user_output_sentinel(payload_content):
                return
            elif et == "chat.reasoning":
                self.history_committer.note_durable_reasoning_delta(data.payload)
                self.history_committer.pending_reasoning_chunks.append(payload_content)
                should_record = False
            elif et == "chat.tool_call" or et in USER_INTERACTION_EVENTS:
                if self._should_use_stream_sentinel_filter():
                    flushed = self._evolution_sentinel_filter.flush_buffered_delta()
                    if flushed:
                        self.projector.final_answer_chunks.append(flushed)
                        flushed_payload = {"event_type": "chat.delta", "content": flushed}
                        self.history_committer.note_durable_pending_final_delta(
                            flushed, flushed_payload
                        )
                        yield AgentResponseChunk(
                            request_id=data.request_id,
                            channel_id=data.channel_id,
                            payload=flushed_payload,
                            is_complete=False,
                        )
                if self.is_proactive_request and et == "chat.tool_call":
                    self.saw_proactive_tool_call_since_final = True
                await self.history_committer.persist_pending_final_text()
                if et in USER_INTERACTION_EVENTS:
                    await self.history_committer.persist_pending_reasoning()
            elif et == "chat.final":
                is_evo_followup = bool(
                    isinstance(data.payload, Mapping)
                    and data.payload.get("evolution_followup")
                )
                if is_evo_followup:
                    sanitized_followup = sanitize_self_check_output(payload_content)
                    if not sanitized_followup:
                        await self.history_committer.persist_pending_final_text()
                        return
                    if sanitized_followup != payload_content:
                        payload_content = sanitized_followup
                        updated_payload = dict(data.payload)
                        updated_payload["content"] = sanitized_followup
                        data = replace(data, payload=updated_payload)
                elif self._should_use_stream_sentinel_filter():
                    emit_final, resolved_final = self._evolution_sentinel_filter.consume_final(
                        payload_content
                    )
                    if not emit_final:
                        self.history_committer.reset_durable_pending_final()
                        self.history_committer.consume_durable_reasoning_content()
                        self.history_committer.pending_reasoning_order = None
                        return
                    if resolved_final != payload_content:
                        payload_content = resolved_final
                        updated_payload = dict(data.payload)
                        updated_payload["content"] = resolved_final
                        data = replace(data, payload=updated_payload)
                elif is_no_user_output_sentinel(payload_content):
                    self.history_committer.reset_durable_pending_final()
                    self.history_committer.consume_durable_reasoning_content()
                    self.history_committer.pending_reasoning_order = None
                    return
                if isinstance(data.payload, dict):
                    ensure_final_mode_inplace(
                        data.payload,
                        final_mode=(
                            FINAL_MODE_APPEND
                            if is_evo_followup
                            else FINAL_MODE_PATCH_SEGMENT
                        ),
                    )
                if self.projector.suppress_a2ui_stream or a2ui_split is not None:
                    first_a2ui_suppression = not self.projector.suppress_a2ui_stream
                    if first_a2ui_suppression:
                        logger.info(
                            "A2UI stream suppression activated: request_id=%s event_type=%s",
                            self.rid,
                            et,
                        )
                    self.projector.suppress_a2ui_stream = True
                    if (
                        first_a2ui_suppression
                        and not self.projector.a2ui_pending_render_sent
                    ):
                        yield self.ports.make_a2ui_pending_render_chunk(
                            request_id=self.rid, channel_id=self.cid
                        )
                        self.projector.a2ui_pending_render_sent = True
                    if self._should_update_final_answer_content(
                        payload_content, data.payload
                    ):
                        self.projector.final_answer_content = payload_content
                        self.projector.final_answer_chunks.clear()
                    self.history_committer.reset_durable_pending_final()
                    return
                if self.is_proactive_request and payload_content:
                    # proactive 话术轮判定（与 proactive_adapter 同规则）：
                    # - 工具轮总结 final（该轮有 tool_call）：立即按普通气泡
                    #   落盘，不带 proactive 标记；
                    # - 第一个非工具轮非空 final（=推荐话术）：缓存为话术轮
                    #   候选，等流结束才带 source/rec_id 落盘（否则工具轮
                    #   总结/延续轮文本会带着 rec_id 落盘，刷新后被渲染成
                    #   第二张推荐卡片——bug）；其后的非工具轮 final（如话术
                    #   后的纯文本延续）不是交付物，立即落盘为普通气泡。
                    self.history_committer.reset_durable_pending_final()
                    final_segment_started_at = None
                    self.projector.final_answer_content = payload_content
                    self.projector.final_answer_chunks.clear()
                    self.history_committer.final_content = payload_content
                    if self.saw_proactive_tool_call_since_final:
                        self.saw_proactive_tool_call_since_final = False
                        await self._persist_proactive_final_record(
                            content=payload_content,
                            payload=(
                                dict(data.payload)
                                if isinstance(data.payload, dict)
                                else {}
                            ),
                            marked=False,
                        )
                    else:
                        # 第一个非工具轮非空 final = 话术轮候选，缓存等
                        # 流末带标记落盘；其后的非工具轮 final（如话术后的
                        # 纯文本延续）不是交付物，立即落盘为普通气泡，
                        # 不覆盖候选。
                        if self.proactive_pending_final is None:
                            self.proactive_pending_final = {
                                "content": payload_content,
                                "payload": (
                                    dict(data.payload)
                                    if isinstance(data.payload, dict)
                                    else {}
                                ),
                            }
                        else:
                            await self._persist_proactive_final_record(
                                content=payload_content,
                                payload=(
                                    dict(data.payload)
                                    if isinstance(data.payload, dict)
                                    else {}
                                ),
                                marked=False,
                            )
                    should_record = False
                # 先记住本段起始时刻：下面的 reset/flush 会把它清掉。
                final_segment_started_at = (
                    self.history_committer.pending_final_started_at
                )
                final_segment_order = self.history_committer.pending_final_order
                if is_evo_followup:
                    # 保底自检气泡不得丢弃或覆写主轮尚未落盘的正文。
                    await self.history_committer.persist_pending_final_text()
                    final_segment_started_at = None
                    final_segment_order = None
                elif payload_content:
                    self.history_committer.reset_durable_pending_final()
                else:
                    # 空 final 只是收尾/拆气泡信号（Goal 中间态 final 被降级成
                    # chat.delta、流末尾的兜底 final），气泡里留下的正文就是前面
                    # 那些 delta。这里必须落盘同一份，否则历史里整段回答会消失。
                    await self.history_committer.persist_pending_final_text()
                    final_segment_started_at = None

            if should_record and not skips_process_history(et):
                payload_dict = dict(data.payload)
                extra_fields = {
                    k: v
                    for k, v in payload_dict.items()
                    if k not in ("event_type", "content")
                }
                if et == "chat.client_tool_request":
                    extra_fields["tool_call_id"] = extra_fields.pop("request_id", "")
                if payload_dict.get("output_phase_id"):
                    # The stream clock is milliseconds. History owns its
                    # seconds timestamp and first-delta position below.
                    stream_timestamp = extra_fields.pop("timestamp")
                    if et == "chat.final":
                        extra_fields["completed_at"] = stream_timestamp / 1000
                if et == "chat.final" and final_segment_order:
                    extra_fields["output_order"] = final_segment_order
                if et == EventType.TEAM_MESSAGE.value and "event" in payload_dict:
                    event_data = payload_dict.get("event", {})
                    if isinstance(event_data, dict):
                        for k, v in event_data.items():
                            if k not in ("type", "timestamp", "content"):
                                extra_fields[k] = v
                if et in {"chat.final", "chat.tool_call"} and not (
                    et == "chat.final" and payload_dict.get("evolution_followup")
                ):
                    extra_fields = self.history_committer.attach_reasoning_content(
                        extra_fields
                    )
                # 透传 proactive 标记——刷新页面时前端靠 source 识别卡片
                for pk in (
                    "source",
                    "proactive_type",
                    "proactive_target",
                    "automation",
                    "proactive_rec_id",
                ):
                    if pk not in extra_fields and pk in self.request.params:
                        extra_fields[pk] = self.request.params[pk]
                if not isinstance(extra_fields, dict):
                    extra_fields = {}
                extra_fields = (
                    self.ports.with_cross_session_history_metadata(
                        self.ports.with_heartbeat_history_metadata(
                            self.ports.with_web_agent_template_metadata(
                                extra_fields,
                                self.request.params,
                                self.cid,
                                event_type=et,
                                payload=payload_dict,
                            ),
                            self.request.params,
                        ),
                        self.request.params,
                    )
                    or {}
                )
                record_timestamp = self.ports.resolve_final_record_timestamp(
                    event_type=et,
                    segment_started_at=(
                        final_segment_started_at if et == "chat.final" else None
                    ),
                    extra_fields=extra_fields,
                )
                await self.ports.run_history_io(
                    self.ports.append_history_record,
                    wait_for_write=True,
                    session_id=self.session_id,
                    request_id=self.rid,
                    channel_id=self.cid,
                    role="assistant",
                    event_type=et,
                    content=data.payload.get("content")
                    or data.payload.get("error")
                    or "",
                    timestamp=record_timestamp,
                    extra=extra_fields if extra_fields else None,
                    mode=self.request.params.get("mode", "unknown"),
                )
                if et == "chat.final" and not (
                    payload_dict.get("evolution_followup")
                    and self.history_committer.final_content
                ):
                    self.history_committer.final_content = str(
                        data.payload.get("content", "")
                    )
            if et == "chat.final":
                next_final_content = str(data.payload.get("content", ""))
                if self._should_update_final_answer_content(
                    next_final_content, data.payload
                ):
                    self.projector.final_answer_content = next_final_content
                    self.projector.final_answer_chunks.clear()
        yield data

    async def _project_mapping(
        self, data: dict[str, Any]
    ) -> AsyncIterator[AgentResponseChunk]:
        data = (
            self.ports.with_web_agent_template_payload(
                data,
                self.request.params,
                self.cid,
            )
            or data
        )
        et = str(data.get("event_type"))
        if et == "chat.error":
            data = dict(data)
            annotate_chat_model_error(data, self.session_id)
        if is_silent_evolution_tool_event(data, self._silent_evolution_tool_names()):
            if self._should_use_stream_sentinel_filter():
                flushed = self._evolution_sentinel_filter.flush_buffered_delta()
                if flushed:
                    self.projector.final_answer_chunks.append(flushed)
                    flushed_payload = {"event_type": "chat.delta", "content": flushed}
                    self.history_committer.note_durable_pending_final_delta(
                        flushed, flushed_payload
                    )
                    yield AgentResponseChunk(
                        request_id=self.rid,
                        channel_id=self.cid,
                        payload=flushed_payload,
                        is_complete=False,
                    )
            return
        self.history_committer.note_goal_stream_payload(et, data)
        should_record = (et.startswith("chat.") and et != "chat.moa_status") or et == "context.usage"
        if et == "chat.subtask_update" and data.get("_cua_cancel_history_persisted"):
            data = dict(data)
            data.pop("_cua_cancel_history_persisted")
            should_record = False
        final_segment_started_at = None
        if not should_record and et == EventType.TEAM_MESSAGE.value:
            should_record = True
        if et == "context.compression_state":
            await self.ports.run_history_io(
                self.ports.append_compact_history_from_payload,
                payload=data,
                session_id=self.session_id,
                request_id=self.rid,
                channel_id=self.cid,
                mode=self.request.params.get("mode", "unknown"),
            )

        payload_content = str(data.get("content", ""))
        locally_finalized = bool(data.get("_team_a2ui_finalized"))
        if locally_finalized:
            data = dict(data)
            data.pop("_team_a2ui_finalized", None)
        if (
            self.is_team_mode
            and not locally_finalized
            and et in {"chat.delta", "chat.final"}
        ):
            direct_payloads, next_payload = self.projector.process_team_payload(
                data, self._schedule_team_a2ui_block
            )
            for direct_payload in direct_payloads:
                yield AgentResponseChunk(
                    request_id=self.rid,
                    channel_id=self.cid,
                    payload=direct_payload,
                    is_complete=False,
                )
            if next_payload is None:
                return
            data = next_payload
            et = str(next_payload.get("event_type") or et)
            payload_content = str(next_payload.get("content", ""))
        a2ui_split = None
        if (
            self.ports.should_probe_a2ui_stream(is_team_mode=self.is_team_mode)
            and et in {"chat.delta", "chat.final"}
            and payload_content
        ):
            a2ui_split = self.projector.probe(payload_content)
        if self.ports.should_defer_a2ui_processing_status(
            suppress_a2ui_stream=self.projector.suppress_a2ui_stream,
            event_type=et,
            payload=data,
        ):
            logger.info(
                "A2UI processing_status=false deferred until finalization: "
                "request_id=%s",
                self.rid,
            )
            return
        if et == "chat.final":
            ensure_final_mode_inplace(
                data,
                final_mode=(
                    FINAL_MODE_APPEND
                    if data.get("evolution_followup")
                    else FINAL_MODE_PATCH_SEGMENT
                ),
            )
        if self.is_team_mode and await self.history_committer.handle_team_member_event(data):
            yield AgentResponseChunk(
                request_id=self.rid, channel_id=self.cid, payload=data, is_complete=False,
            )
            return
        if et == "chat.delta":
            if self._should_use_stream_sentinel_filter():
                emit_delta, resolved_delta = self._evolution_sentinel_filter.consume_delta(
                    payload_content
                )
                if not emit_delta:
                    return
                if resolved_delta != payload_content:
                    payload_content = resolved_delta
                    data = dict(data)
                    data["content"] = resolved_delta
            self.projector.final_answer_chunks.append(payload_content)
            if self.projector.suppress_a2ui_stream or a2ui_split is not None:
                first_a2ui_suppression = not self.projector.suppress_a2ui_stream
                if first_a2ui_suppression:
                    logger.info(
                        "A2UI stream suppression activated: request_id=%s event_type=%s",
                        self.rid,
                        et,
                    )
                self.projector.suppress_a2ui_stream = True
                if a2ui_split is not None and a2ui_split[0]:
                    prefix_payload = dict(data)
                    prefix_payload["content"] = a2ui_split[0]
                    yield AgentResponseChunk(
                        request_id=self.rid,
                        channel_id=self.cid,
                        payload=prefix_payload,
                        is_complete=False,
                    )
                if (
                    first_a2ui_suppression
                    and not self.projector.a2ui_pending_render_sent
                ):
                    yield self.ports.make_a2ui_pending_render_chunk(
                        request_id=self.rid, channel_id=self.cid
                    )
                    self.projector.a2ui_pending_render_sent = True
                return
            self.history_committer.note_durable_pending_final_delta(
                payload_content, data
            )
            should_record = False
        elif et == "chat.llm_call_start" and data.get("team_output_segment_id"):
            await self.history_committer.persist_pending_final_text()
        elif et == "chat.llm_call_end" and is_no_user_output_sentinel(payload_content):
            return
        elif et == "chat.reasoning":
            self.history_committer.note_durable_reasoning_delta(data)
            self.history_committer.pending_reasoning_chunks.append(payload_content)
            should_record = False
        elif et == "chat.tool_call" or et in USER_INTERACTION_EVENTS:
            if self._should_use_stream_sentinel_filter():
                flushed = self._evolution_sentinel_filter.flush_buffered_delta()
                if flushed:
                    self.projector.final_answer_chunks.append(flushed)
                    flushed_payload = {"event_type": "chat.delta", "content": flushed}
                    self.history_committer.note_durable_pending_final_delta(
                        flushed, flushed_payload
                    )
                    yield AgentResponseChunk(
                        request_id=self.rid,
                        channel_id=self.cid,
                        payload=flushed_payload,
                        is_complete=False,
                    )
            if self.is_proactive_request and et == "chat.tool_call":
                self.saw_proactive_tool_call_since_final = True
            await self.history_committer.persist_pending_final_text()
            if et in USER_INTERACTION_EVENTS:
                await self.history_committer.persist_pending_reasoning()
        elif et == "chat.final":
            is_evo_followup = bool(data.get("evolution_followup"))
            if is_evo_followup:
                sanitized_followup = sanitize_self_check_output(payload_content)
                if not sanitized_followup:
                    await self.history_committer.persist_pending_final_text()
                    return
                if sanitized_followup != payload_content:
                    payload_content = sanitized_followup
                    data = dict(data)
                    data["content"] = sanitized_followup
            elif self._should_use_stream_sentinel_filter():
                emit_final, resolved_final = self._evolution_sentinel_filter.consume_final(
                    payload_content
                )
                if not emit_final:
                    self.history_committer.reset_durable_pending_final()
                    self.history_committer.consume_durable_reasoning_content()
                    self.history_committer.pending_reasoning_order = None
                    return
                if resolved_final != payload_content:
                    payload_content = resolved_final
                    data = dict(data)
                    data["content"] = resolved_final
            elif is_no_user_output_sentinel(payload_content):
                self.history_committer.reset_durable_pending_final()
                self.history_committer.consume_durable_reasoning_content()
                self.history_committer.pending_reasoning_order = None
                return
            ensure_final_mode_inplace(
                data,
                final_mode=(
                    FINAL_MODE_APPEND
                    if is_evo_followup
                    else FINAL_MODE_PATCH_SEGMENT
                ),
            )
            if self.projector.suppress_a2ui_stream or a2ui_split is not None:
                first_a2ui_suppression = not self.projector.suppress_a2ui_stream
                if first_a2ui_suppression:
                    logger.info(
                        "A2UI stream suppression activated: request_id=%s event_type=%s",
                        self.rid,
                        et,
                    )
                self.projector.suppress_a2ui_stream = True
                if (
                    first_a2ui_suppression
                    and not self.projector.a2ui_pending_render_sent
                ):
                    yield self.ports.make_a2ui_pending_render_chunk(
                        request_id=self.rid, channel_id=self.cid
                    )
                    self.projector.a2ui_pending_render_sent = True
                if self._should_update_final_answer_content(payload_content, data):
                    self.projector.final_answer_content = payload_content
                    self.projector.final_answer_chunks.clear()
                self.history_committer.reset_durable_pending_final()
                return
            if self.is_proactive_request and payload_content:
                # 与第一分支（AgentResponseChunk）相同的 proactive
                # 话术轮判定与延迟落盘（见上）。
                self.history_committer.reset_durable_pending_final()
                final_segment_started_at = None
                self.projector.final_answer_content = payload_content
                self.projector.final_answer_chunks.clear()
                self.history_committer.final_content = payload_content
                if self.saw_proactive_tool_call_since_final:
                    self.saw_proactive_tool_call_since_final = False
                    await self._persist_proactive_final_record(
                        content=payload_content,
                        payload=dict(data),
                        marked=False,
                    )
                else:
                    # 同第一分支：第一个非工具轮 final 缓存为话术轮候选，
                    # 其后的非工具轮 final 立即落盘为普通气泡，不覆盖。
                    if self.proactive_pending_final is None:
                        self.proactive_pending_final = {
                            "content": payload_content,
                            "payload": dict(data),
                        }
                    else:
                        await self._persist_proactive_final_record(
                            content=payload_content,
                            payload=dict(data),
                            marked=False,
                        )
                should_record = False
            final_segment_started_at = self.history_committer.pending_final_started_at
            if is_evo_followup:
                await self.history_committer.persist_pending_final_text()
                final_segment_started_at = None
            elif payload_content:
                self.history_committer.reset_durable_pending_final()
            else:
                # 同上：空 final 收尾时把气泡正文落盘，别丢历史。
                await self.history_committer.persist_pending_final_text()
                final_segment_started_at = None

        if should_record and not skips_process_history(et):
            extra_fields = {
                k: v for k, v in data.items() if k not in ("event_type", "content")
            }
            if et == "chat.client_tool_request":
                extra_fields["tool_call_id"] = extra_fields.pop("request_id", "")
            if et == EventType.TEAM_MESSAGE.value and "event" in data:
                event_data = data.get("event", {})
                if isinstance(event_data, dict):
                    for k, v in event_data.items():
                        if k not in ("type", "timestamp", "content"):
                            extra_fields[k] = v
            if et in {"chat.final", "chat.tool_call"} and not (
                et == "chat.final" and data.get("evolution_followup")
            ):
                extra_fields = self.history_committer.attach_reasoning_content(
                    extra_fields
                )
            # 透传 proactive 标记——刷新页面时前端靠 source 识别卡片
            for pk in (
                "source",
                "proactive_type",
                "proactive_target",
                "automation",
                "proactive_rec_id",
            ):
                if pk not in extra_fields and pk in self.request.params:
                    extra_fields[pk] = self.request.params[pk]
            if not isinstance(extra_fields, dict):
                extra_fields = {}
            extra_fields = (
                self.ports.with_cross_session_history_metadata(
                    self.ports.with_heartbeat_history_metadata(
                        self.ports.with_web_agent_template_metadata(
                            extra_fields,
                            self.request.params,
                            self.cid,
                            event_type=et,
                            payload=data,
                        ),
                        self.request.params,
                    ),
                    self.request.params,
                )
                or {}
            )
            record_timestamp = self.ports.resolve_final_record_timestamp(
                event_type=et,
                segment_started_at=(
                    final_segment_started_at if et == "chat.final" else None
                ),
                extra_fields=extra_fields,
            )
            await self.ports.run_history_io(
                self.ports.append_history_record,
                wait_for_write=True,
                session_id=self.session_id,
                request_id=self.rid,
                channel_id=self.cid,
                role="assistant",
                event_type=et,
                content=data.get("content") or data.get("error") or "",
                timestamp=record_timestamp,
                extra=extra_fields if extra_fields else None,
                mode=self.request.params.get("mode", "unknown"),
            )
            if et == "chat.final" and not (
                data.get("evolution_followup")
                and self.history_committer.final_content
            ):
                self.history_committer.final_content = str(data.get("content", ""))
        if et == "chat.final":
            next_final_content = str(data.get("content", ""))
            if self._should_update_final_answer_content(next_final_content, data):
                self.projector.final_answer_content = next_final_content
                self.projector.final_answer_chunks.clear()
        yield AgentResponseChunk(
            request_id=self.rid,
            channel_id=self.cid,
            payload=data,
            is_complete=False,
        )

    async def _finish(
        self, application_terminal: AgentResponseChunk | None = None,
    ) -> AsyncIterator[AgentResponseChunk]:
        if self._should_use_stream_sentinel_filter():
            flushed = self._evolution_sentinel_filter.flush_buffered_delta()
            if flushed:
                self.projector.final_answer_chunks.append(flushed)
                flushed_payload = {"event_type": "chat.delta", "content": flushed}
                self.history_committer.note_durable_pending_final_delta(
                    flushed, flushed_payload
                )
                yield AgentResponseChunk(
                    request_id=self.rid,
                    channel_id=self.cid,
                    payload=flushed_payload,
                    is_complete=False,
                )
                await self.history_committer.persist_pending_final_text()
        assistant_message = self.projector.assistant_message
        finalized_assistant_message = (
            await self.ports.finalize_assistant_response_if_a2ui(
                assistant_message,
                channel=self.cid,
                user_query=self.user_turn.text,
                request_id=self.rid or "",
                repair_call=self.repair_call,
                retry_without_a2ui_call=self.retry_without_a2ui_call,
            )
        )
        if finalized_assistant_message and (
            finalized_assistant_message != assistant_message
            or self.projector.suppress_a2ui_stream
        ):
            history_metadata: dict[str, Any] = {}
            for key in (
                "source",
                "proactive_type",
                "proactive_target",
                "automation",
                "proactive_rec_id",
            ):
                if key in self.request.params:
                    history_metadata[key] = self.request.params[key]
            await self.ports.run_history_io(
                self.ports.append_history_record,
                wait_for_write=True,
                session_id=self.session_id,
                request_id=self.rid,
                channel_id=self.cid,
                role="assistant",
                event_type="chat.final",
                content=finalized_assistant_message,
                timestamp=time.time(),
                extra=self.ports.with_heartbeat_history_metadata(
                    self.ports.with_web_agent_template_metadata(
                        self.history_committer.attach_reasoning_content(
                            history_metadata
                        ),
                        self.request.params,
                        self.cid,
                        event_type="chat.final",
                    ),
                    self.request.params,
                ),
                mode=self.request.params.get("mode", "unknown"),
            )
            self.projector.final_answer_content = finalized_assistant_message
            self.projector.final_answer_chunks = []
            self.completion.complete()
            final_chunk = self.ports.make_a2ui_final_chunk(
                request_id=self.rid,
                channel_id=self.cid,
                session_id=self.session_id,
                content=finalized_assistant_message,
            )
            enriched_payload = self.ports.with_web_agent_template_payload(
                final_chunk.payload,
                self.request.params,
                self.cid,
            )
            if enriched_payload is not final_chunk.payload:
                final_chunk = replace(final_chunk, payload=enriched_payload)
            yield final_chunk

        self.completion.complete()

        # cloud memory: after chat hook
        if self.memory_mode == "cloud" and not self.plugin_owns_memory:
            assistant_message = self.projector.assistant_message
            await self.hooks.after_memory(self.request, assistant_message)

        # auto memory: extract memories after conversation ends
        # 需要 auto_memory_enabled 和 memory.enabled 都为 true 才触发
        # 企业版读 adapter config_base（DB/代码默认）；个人版回落 config.yaml
        mode = (
            self.request.params.get("mode", "code")
            if isinstance(self.request.params, dict)
            else "code"
        )
        from jiuwenswarm.enterprise.config.effective.apply_advanced_config import (
            resolve_runtime_config_for_advanced_switches,
        )

        config = resolve_runtime_config_for_advanced_switches(
            adapter=self.adapter,
            session_id=self.session_id,
        )
        if not self.plugin_owns_memory and self.ports.is_auto_memory_enabled(
            mode, config
        ) and self.ports.is_memory_enabled(mode, config):
            self.ports.trigger_auto_memory_extraction(
                self.adapter, self.request, self.session_id, is_stream=True
            )

        await self.completion.wait()
        if application_terminal is not None:
            yield replace(application_terminal, is_complete=True)
            return
        yield AgentResponseChunk(
            request_id=self.rid,
            channel_id=self.cid,
            payload={"is_complete": True},
            is_complete=True,
        )
