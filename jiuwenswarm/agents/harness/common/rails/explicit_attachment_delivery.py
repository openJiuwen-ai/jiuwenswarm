# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""File writes eligible for the Flash named-attachment closeout."""

from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    AgentRail,
    ToolCallInputs,
)

_SEND_AS_ATTACHMENT = re.compile(
    r"(?:作为|以)附件(?:形式)?\s*(?:发送|交付|发|提供)"
    r"(?:\s*(?:给我|(?:到|至)(?:当前|本)(?:会话|对话|聊天)))?\s*(?=[，。！？,；\n]|$)"
    r"|\b(?:send|deliver|provide)\s+(?:me\s+)?[-\w./ ]{1,100}\bas (?:an? )?attachment"
    r"(?:\s+(?:here|in this (?:chat|conversation)))?\s*(?=[.!?,;\n]|$)",
    re.IGNORECASE,
)
_DECLINE_ATTACHMENT = re.compile(
    r"(?:无需|不用|不要|不必|不需要|禁止)[^，。！？\n]{0,24}(?:发送|附件|发给|发到)"
    r"|(?:只|仅)(?:需|需要)?\s*(?:在[^，。！？\n]{0,12})?保存"
    r"|\b(?:do not|don't|never|only)\b[^.!?\n]{0,35}\b(?:send|attach|save)\b",
    re.IGNORECASE,
)


@dataclass
class ExplicitAttachmentWrites:
    query: str
    workspace: Path
    request_id: str = ""
    paths: set[str] = field(default_factory=set)
    attempted: dict[str, dict] = field(default_factory=dict)

    @classmethod
    def from_request(
        cls, query: object, workspace: str, request_id: str
    ) -> ExplicitAttachmentWrites | None:
        if (
            not isinstance(query, str)
            or not workspace
            or not _SEND_AS_ATTACHMENT.search(query)
        ):
            return None
        if _DECLINE_ATTACHMENT.search(query):
            return None
        try:
            root = Path(workspace)
            if root.is_absolute():
                return cls(query, root.resolve(strict=True), request_id)
        except (OSError, RuntimeError):
            pass
        return None

    def matches(self, name: str) -> bool:
        if name.startswith(".") or not Path(name).suffix:
            return False
        # Match the supplied filename, not a suffix of another name.
        return bool(
            re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w.-])", self.query)
        )

    def add(self, path: str) -> None:
        p = Path(path)
        if not p.is_absolute() or not self.matches(p.name):
            return
        try:
            real = p.resolve(strict=True)
        except (OSError, RuntimeError):
            return
        if (
            real.is_relative_to(self.workspace)
            and real.name == p.name
            and real.is_file()
        ):
            self.paths.add(str(real))

    def selected(self) -> list[str]:
        groups: dict[str, list[str]] = {}
        for path in sorted(self.paths):
            groups.setdefault(Path(path).name, []).append(path)
        selected = []
        for matches in groups.values():
            exact = [
                path for path in matches
                if re.search(r"(?<![\w./-])" + re.escape(path) + r"(?![\w./-])", self.query)
            ]
            if len(exact or matches) == 1:
                selected.append((exact or matches)[0])
        return selected


_delegated_writes: ContextVar[ExplicitAttachmentWrites | None] = ContextVar(
    "flash_delegated_attachment_writes",
    default=None,
)


@contextmanager
def collect_delegated_attachment_writes(parent_session_id: str):
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
        active_attachment_writes,
    )

    parent = active_attachment_writes(parent_session_id)
    child = ExplicitAttachmentWrites(parent.query, parent.workspace) if parent else None
    token = _delegated_writes.set(child)
    try:
        yield parent, child
    finally:
        _delegated_writes.reset(token)


def accept_delegated_attachment_writes(
    parent_session_id: str,
    parent: ExplicitAttachmentWrites | None,
    child: ExplicitAttachmentWrites | None,
    result,
) -> None:
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
        active_attachment_writes,
    )

    if (
        child is None
        or not isinstance(result, dict)
        or result.get("result_type") != "answer"
    ):
        return
    if parent is not None and active_attachment_writes(parent_session_id) is parent:
        for path in child.paths:
            parent.add(path)


class AttachmentWriteRail(AgentRail):
    """Record successful write results, including writes in the delegated call."""

    priority = 86

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        if (
            not isinstance(ctx.inputs, ToolCallInputs)
            or ctx.exception is not None
            or ctx.session is None
        ):
            return
        if ctx.inputs.tool_name not in ("write_file", "write_text_file"):
            return
        from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
            active_attachment_writes,
        )

        writes = _delegated_writes.get() or active_attachment_writes(
            str(ctx.session.get_session_id())
        )
        if writes is None:
            return
        result = ctx.inputs.tool_result
        success = (
            result.get("success")
            if isinstance(result, dict)
            else getattr(result, "success", None)
        )
        if success is not True:
            return
        data = (
            result.get("data")
            if isinstance(result, dict)
            else getattr(result, "data", None)
        )
        if isinstance(data, dict) and isinstance(data.get("file_path"), str):
            writes.add(data["file_path"])


async def write_attachment_notice(session, paths) -> None:
    names = "、".join(sorted({Path(path).name for path in paths}))
    if names:
        await session.write_stream(
            OutputSchema(
                type="llm_output",
                index=0,
                payload={
                    "content": f"\n\n未能确认会话附件已发送：{names}。",
                    "result_type": "answer",
                },
            )
        )
