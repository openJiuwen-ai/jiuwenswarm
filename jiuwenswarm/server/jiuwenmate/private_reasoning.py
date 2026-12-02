"""Private Web display of native reasoning, outside core's execution protocol."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass, replace
from typing import Any

from openjiuwen.core.session.stream.base import OutputSchema
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.schema.deep_agent_spec import RailSpec, register_rail_provider

from jiuwenswarm.server.jiuwenmate.execution_repository import ExecutionRepository

logger = logging.getLogger(__name__)
_CAPTURE_KEY = "jiuwenmate.private_reasoning"
_BOUNDARY_RAIL = "jiuwenmate.private_reasoning_boundary"
_MODEL_END = "jiuwenmate.private_reasoning.model_end"
_SAVE_INTERVAL_SECONDS = 0.2


class PrivateReasoningBoundaryRail(DeepAgentRail):
    """Keep model boundaries ordered with the model's native output chunks."""

    async def after_model_call(self, ctx: Any) -> None:
        if ctx.session is not None:
            try:
                await ctx.session.write_stream(OutputSchema(type=_MODEL_END, index=0, payload={}))
            except Exception as exc:
                logger.warning("[JiuwenMate] private reasoning boundary failed: error_type=%s", type(exc).__name__)

    async def on_model_exception(self, ctx: Any) -> None:
        await self.after_model_call(ctx)


@dataclass(frozen=True)
class PrivateReasoningEvent:
    """Host display event, never a core proposal or a candidate reply."""

    agent_id: str
    request_id: str
    execution_id: str
    segment_id: str
    seq: int
    text: str
    offset: int
    kind: str
    started_at: float
    updated_at: float


class PrivateReasoningCapture:
    """One execution's reasoning segments, persisted separately from its answers."""

    def __init__(
        self,
        repository: ExecutionRepository,
        execution: Any,
        observer: Callable[[PrivateReasoningEvent], None] | None,
    ) -> None:
        self._repository = repository
        self._execution = execution
        self._observer = observer
        self._segment: dict[str, Any] | None = None
        self._ordinal = 0
        self._seq = 0
        self._pending_snapshot: dict[str, Any] | None = None
        self._save_task: asyncio.Task[None] | None = None
        self._flush_now = asyncio.Event()

    async def observe(self, chunk_type: str, payload: Any) -> None:
        if chunk_type != "llm_reasoning":
            if chunk_type in {_MODEL_END, "llm_output", "tool_call", "tool_result", "answer", "interaction"}:
                await self.close()
            return
        text = (payload.get("content") or payload.get("output") or "") if isinstance(payload, dict) else payload
        if not isinstance(text, str) or not text:
            return
        now = time.time() * 1000
        if self._segment is None or self._segment["closed"]:
            self._ordinal += 1
            self._segment = {
                "execution_id": self._execution.execution_id,
                "segment_id": f"{self._execution.execution_id}:{self._ordinal}",
                "seq": 0,
                "text": "",
                "closed": False,
                "started_at": now,
                "updated_at": now,
            }
        self._segment["text"] += text
        self._segment["updated_at"] = now
        await self._publish("reasoning", text)

    async def close(self) -> None:
        if self._segment is None:
            return
        if not self._segment["closed"]:
            self._segment["closed"] = True
            self._segment["updated_at"] = time.time() * 1000
            await self._publish("reasoning_end", "")
            self._flush_now.set()
        if self._save_task is not None:
            try:
                await asyncio.shield(self._save_task)
            except asyncio.CancelledError:
                # A cancelled stream must still drain its final display snapshot.
                await self._save_task
                raise

    async def _publish(self, kind: str, text: str) -> None:
        self._seq += 1
        self._segment["seq"] = self._seq
        execution = self._execution
        self._pending_snapshot = dict(self._segment)
        if self._save_task is None or self._save_task.done():
            self._save_task = asyncio.create_task(self._save_pending())
        if self._observer is not None:
            try:
                # Browser string offsets count UTF-16 code units, including surrogate pairs.
                offset = (
                    len(self._segment["text"].encode("utf-16-le", "surrogatepass"))
                    - len(text.encode("utf-16-le", "surrogatepass"))
                ) // 2
                self._observer(
                    PrivateReasoningEvent(
                        agent_id=execution.agent_id,
                        request_id=execution.request_id,
                        execution_id=execution.execution_id,
                        segment_id=self._segment["segment_id"],
                        seq=self._seq,
                        text=text,
                        offset=offset,
                        kind=kind,
                        started_at=self._segment["started_at"],
                        updated_at=self._segment["updated_at"],
                    )
                )
            except Exception as exc:
                logger.warning("[JiuwenMate] private reasoning observer failed: error_type=%s", type(exc).__name__)

    async def _save_pending(self) -> None:
        while self._pending_snapshot is not None:
            try:
                await asyncio.wait_for(self._flush_now.wait(), timeout=_SAVE_INTERVAL_SECONDS)
            except TimeoutError:
                pass
            self._flush_now.clear()
            snapshot = self._pending_snapshot
            self._pending_snapshot = None
            execution = self._execution
            try:
                await asyncio.to_thread(
                    self._repository.save_private_reasoning,
                    execution.namespace_id, execution.request_id, snapshot,
                )
            except Exception as exc:
                logger.warning("[JiuwenMate] private reasoning save failed: execution=%s error_type=%s",
                               execution.execution_id, type(exc).__name__)


def attach_private_reasoning(
    context: Any,
    repository: ExecutionRepository,
    observer: Callable[[PrivateReasoningEvent], None] | None,
) -> None:
    """Bind a capture only after the driver verifies a Web private Session."""
    context.extras[_CAPTURE_KEY] = PrivateReasoningCapture(repository, context.execution, observer)


def prepare_private_reasoning_invocation(
    spec: Any,
    context: Any,
    repository: ExecutionRepository,
    observer: Callable[[PrivateReasoningEvent], None] | None,
) -> Any:
    """Mount a private-only model boundary rail in this invocation's runtime spec."""
    attach_private_reasoning(context, repository, observer)
    rails = list(spec.rails or [])
    if any(rail.type == _BOUNDARY_RAIL for rail in rails):
        raise ValueError("duplicate private reasoning boundary rail")
    runtime_spec = spec.model_copy(update={"rails": [*rails, RailSpec(type=_BOUNDARY_RAIL)]})
    context.execution = replace(context.execution, config_fingerprint=runtime_spec.fingerprint())
    return runtime_spec


def _build_boundary_rail(params: dict, context: Any) -> PrivateReasoningBoundaryRail:
    if params or not isinstance(context.extras.get(_CAPTURE_KEY), PrivateReasoningCapture):
        raise ValueError("private reasoning boundary requires a host private invocation")
    return PrivateReasoningBoundaryRail()


register_rail_provider(_BOUNDARY_RAIL, _build_boundary_rail)


def install_private_reasoning() -> None:
    """Observe the pinned core native stream; unbound executions are unchanged."""
    from openjiuwen.harness.persistent_agent.execution import entries

    original = entries.stream_bound
    if getattr(original, "jiuwenmate_private_reasoning", False):
        return

    async def stream_bound(agent, inputs, *, context, stream_modes=None):
        capture = context.extras.get(_CAPTURE_KEY)
        try:
            async with aclosing(original(agent, inputs, context=context, stream_modes=stream_modes)) as chunks:
                async for chunk in chunks:
                    if isinstance(capture, PrivateReasoningCapture):
                        if isinstance(chunk, dict):
                            chunk_type, payload = chunk.get("type"), chunk.get("payload")
                        else:
                            chunk_type, payload = getattr(chunk, "type", None), getattr(chunk, "payload", None)
                        await capture.observe(chunk_type, payload)
                        if chunk_type == _MODEL_END:
                            continue
                    yield chunk
        finally:
            if isinstance(capture, PrivateReasoningCapture):
                await capture.close()

    stream_bound.jiuwenmate_private_reasoning = True
    entries.stream_bound = stream_bound
