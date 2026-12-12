# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""File writes eligible for the Harness named-attachment closeout."""

from __future__ import annotations

import json
import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from openjiuwen.core.foundation.llm import ToolCall
from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    AgentRail,
    ToolCallInputs,
)

from jiuwenswarm.agents.harness.common.tools.attachment_receipts import (
    AttachmentReceipts,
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
    r"|\b(?:do not|don't|never)\b[^!?\n]{0,35}\b(?:send|attach|save)\b"
    r"|\bonly\s+save\b",
    re.IGNORECASE,
)


# Only unambiguous filename tokens in the attachment request form an obligation.
_FILE_NAME = re.compile(
    r'["“「`\']([^"”」`\'\n/\\]+\.[a-zA-Z][a-zA-Z0-9]{0,10})["”」`\']'
    r"|(?<![\w.-])([\w-]+(?:\.[\w-]+)*\.[a-zA-Z][a-zA-Z0-9]{0,10})(?![a-zA-Z0-9_.-])"
)
_OUTPUT_VERB = re.compile(
    r"生成|另存为|输出为|导出为|创建|\b(?:create|generate|export as)\s+", re.IGNORECASE
)


def requested_attachments(query: object) -> set[str]:
    if not isinstance(query, str) or not _SEND_AS_ATTACHMENT.search(query):
        return set()
    # 否定只作用于对应子句，不能把明确要求发送的另一份成品一并排除。
    candidates = set()
    required = set()
    for clause in re.split(r"[，。！？,；;!?\n]|(?<=\.)\s+", query):
        if _DECLINE_ATTACHMENT.search(clause):
            excluded = {quoted or plain for quoted, plain in _FILE_NAME.findall(clause)}
            if excluded:
                required.difference_update(excluded)
                candidates.difference_update(excluded)
            else:
                candidates.clear()
                required.clear()
            continue
        parts = _OUTPUT_VERB.split(clause, maxsplit=1)
        names = {quoted or plain for quoted, plain in _FILE_NAME.findall(parts[-1])}
        if len(parts) == 1 and re.search(r"根据|基于|读取|参考|\b(?:read|based on)\b", clause, re.I):
            continue
        if len(parts) == 2:
            # “请把 report.pdf 生成后…”保留前置成品名，格式转换时不能误发源文件。
            if not names and re.search(r"(?:生成|创建)\s*(?:后|好|完成|并)", clause):
                names = {quoted or plain for quoted, plain in _FILE_NAME.findall(parts[0])}
        candidates.update(names)
        if _SEND_AS_ATTACHMENT.search(clause):
            required.update(candidates)
            candidates.clear()
    return required


@dataclass
class ExplicitAttachmentWrites:
    query: str
    workspace: Path | None
    request_id: str = ""
    paths: set[str] = field(default_factory=set)
    attempted: dict[str, dict] = field(default_factory=dict)
    unknown: set[str] = field(default_factory=set)
    required: set[str] = field(default_factory=set)
    channel_id: str = ""
    receipts: AttachmentReceipts | None = None

    @classmethod
    def from_request(
        cls, query: object, workspace: str, request_id: str
    ) -> ExplicitAttachmentWrites | None:
        names = requested_attachments(query)
        if not names:
            return None
        try:
            root = Path(workspace)
            if root.is_absolute() and root.is_dir():
                return cls(query, root.resolve(strict=True), request_id, required=names)
        except (OSError, RuntimeError):
            pass
        return cls(query, None, request_id, required=names)

    def matches(self, name: str) -> bool:
        return name in self.required and not name.startswith(".")

    def add(self, path: str) -> None:
        p = Path(path)
        if self.workspace is None or not p.is_absolute() or not self.matches(p.name):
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
            exact = []
            for path in matches:
                if re.search(r"(?<![\w./-])" + re.escape(path) + r"(?![\w./-])", self.query):
                    exact.append(path)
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
    child = (
        ExplicitAttachmentWrites(
            parent.query, parent.workspace, required=parent.required
        )
        if parent
        else None
    )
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


async def invoke_attachment_tool(
    ctx: AgentCallbackContext, paths: list[str], channel: str
) -> str:
    """Run the registered tool through its normal permission and execution hooks."""
    call = ToolCall(
        id=f"attachment-{uuid.uuid4().hex}",
        type="function",
        name="send_file_to_user",
        arguments=json.dumps(
            {"abs_file_path_list": paths, "target_channels": [channel]}
        ),
    )
    results = await ctx.agent.ability_manager.execute(ctx, call, ctx.session)
    result, _ = results[0] if results else (None, None)
    # 工具文本仅用于诊断，成功与否由同版本的投递回执决定。
    return result if isinstance(result, str) else ""
