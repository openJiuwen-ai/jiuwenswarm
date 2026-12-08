# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Streaming lifecycle support for Symphony orchestration tools."""

from __future__ import annotations

from typing import Any

from openjiuwen.core.session.agent import Session
from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext

from jiuwenswarm.agents.harness.common.tool_progress_context import (
    bind_tool_progress,
    reset_tool_progress,
)
from jiuwenswarm.agents.harness.common.tools.symphony_toolkits import TEAM_EXPERT_PLANNING_UNSUPPORTED
from jiuwenswarm.common.utils import logger


class SymphonyToolStreamHandler:
    """Own Symphony-specific stream progress and completion behavior."""

    COMPOSE_TOOL_NAME = "symphony_compose_graph"
    _PROGRESS_TOKEN_KEY = "_symphony_tool_progress_token"
    _BEAM_SNAPSHOT_KEY = "_symphony_beam_snapshot"
    _RESULT_FIELDS = (
        "graph_status",
        "graph_build",
    )

    @classmethod
    def matches(cls, tool_call: Any) -> bool:
        return cls._tool_name(tool_call) == cls.COMPOSE_TOOL_NAME

    @classmethod
    def is_model_only_result(cls, tool_call: Any, raw_output: Any) -> bool:
        return (
            cls.matches(tool_call)
            and isinstance(raw_output, dict)
            and raw_output.get("reason") == TEAM_EXPERT_PLANNING_UNSUPPORTED
        )

    def bind_progress(
        self,
        ctx: AgentCallbackContext,
        session: Session,
        tool_call: Any,
    ) -> None:
        if not self.matches(tool_call):
            return

        async def progress_callback(event: dict[str, Any]) -> None:
            if ctx.extra.get(self._PROGRESS_TOKEN_KEY) is not token:
                return
            event_name = event.get("event")
            if event_name in ("route_reconsidered", "plan_started", "started"):
                ctx.extra.pop(self._BEAM_SNAPSHOT_KEY, None)
            elif event_name == "completed":
                ctx.extra[self._BEAM_SNAPSHOT_KEY] = self._beam_snapshot(event)
            await self._emit_progress(
                session,
                tool_call,
                event,
            )

        token = bind_tool_progress(progress_callback)
        ctx.extra[self._PROGRESS_TOKEN_KEY] = token

    def finish_progress(self, ctx: AgentCallbackContext) -> dict[str, Any] | None:
        """Release per-call progress and return its final display snapshot."""
        snapshot = ctx.extra.pop(self._BEAM_SNAPSHOT_KEY, None)
        reset_tool_progress(ctx.extra.pop(self._PROGRESS_TOKEN_KEY, None))
        return snapshot

    @staticmethod
    def _beam_snapshot(event: dict[str, Any]) -> dict[str, Any] | None:
        graph = event.get("graph")
        if not isinstance(graph, dict):
            return None
        nodes, edges = graph.get("nodes"), graph.get("edges")
        if not isinstance(nodes, list) or not isinstance(edges, list):
            return None
        return {
            "language": event.get("language", "cn"),
            "round_index": event.get("round_index", 0),
            "graph": {
                "nodes": [
                    {key: node[key] for key in ("id", "label", "status", "seed") if key in node}
                    for node in nodes if isinstance(node, dict)
                ],
                "edges": [
                    {key: edge[key] for key in ("source", "target", "status") if key in edge}
                    for edge in edges if isinstance(edge, dict)
                ],
            },
        }

    def enrich_result_payload(
        self,
        tool_call: Any,
        payload: dict[str, Any],
        raw_output: Any,
    ) -> None:
        if not self.matches(tool_call) or not isinstance(raw_output, dict):
            return
        for key in self._RESULT_FIELDS:
            if key in raw_output:
                payload[key] = raw_output[key]

    def request_force_finish(
        self,
        ctx: AgentCallbackContext,
        tool_call: Any,
        result: Any,
    ) -> None:
        """Honor Symphony direct-display results without another model turn."""
        if not self.matches(tool_call):
            return
        content = self._direct_display_content(result)
        if not content or self._continues_after_display(result):
            return
        ctx.request_force_finish({"output": content, "result_type": "answer"})

    @staticmethod
    def _direct_display_content(result: Any) -> str:
        if not isinstance(result, dict) or not bool(result.get("direct_display")):
            return ""
        return str(result.get("content") or result.get("result") or "").strip()

    @staticmethod
    def _continues_after_display(result: Any) -> bool:
        return bool(isinstance(result, dict) and result.get("continue_after_display"))

    @staticmethod
    def _tool_name(tool_call: Any) -> str:
        return str(getattr(tool_call, "name", "") if tool_call else "").strip()

    @staticmethod
    async def _emit_progress(
        session: Session,
        tool_call: Any,
        event: dict[str, Any],
    ) -> None:
        if not isinstance(event.get("graph"), dict):
            return
        try:
            payload = {
                "tool_name": getattr(tool_call, "name", ""),
                "tool_call_id": getattr(tool_call, "id", ""),
                "status": "in_progress",
                "beam_search_event": event,
            }
            await session.write_stream(
                OutputSchema(
                    type="tool_update",
                    index=0,
                    payload={"tool_update": payload},
                )
            )
        except Exception:
            logger.debug(
                "Symphony tool progress emit failed",
                exc_info=True,
            )


__all__ = ["SymphonyToolStreamHandler"]
