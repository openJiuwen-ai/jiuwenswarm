"""Apply per-request IM permissions to every JiuwenMemory transport."""

import json
from collections.abc import Awaitable, Callable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from openjiuwen.core.foundation.llm import ToolMessage

from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
    TOOL_PERMISSION_CONTEXT,
)

_ACCESS_KEY = "jiuwenswarm.memory_access.v1"
_ACCESS: ContextVar[tuple[bool, bool] | None] = ContextVar("jiuwenswarm_memory_access", default=None)


@contextmanager
def memory_access_scope(access: tuple[bool, bool]):
    """Apply a host-captured request snapshot inside a reused execution task."""
    token = _ACCESS.set(access)
    try:
        yield
    finally:
        _ACCESS.reset(token)


def with_memory_access(inputs: dict[str, Any], metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Carry Host-authenticated memory access into the persistent execution task."""
    group = bool(metadata.get("group_digital_avatar") and metadata.get("avatar_mode"))
    access = [not group or metadata.get("enable_memory", True) is True, not group]
    updated = dict(inputs)
    run = dict(updated.get("run") or {})
    context = dict(run.get("context") or {})
    extra = dict(context.get("extra") or {})
    extra[_ACCESS_KEY] = access
    context["extra"] = extra
    run["context"] = context
    updated["run"] = run
    return updated


def _callback_access(ctx: Any) -> tuple[bool, bool] | None:
    run = getattr(getattr(ctx, "inputs", None), "run_context", None)
    if run is None:
        run = (getattr(ctx, "extra", None) or {}).get("run_context")
    extra = run.get("extra") if isinstance(run, Mapping) else getattr(run, "extra", None)
    if not isinstance(extra, Mapping) or _ACCESS_KEY not in extra:
        return _ACCESS.get()
    access = extra[_ACCESS_KEY]
    if (
        not isinstance(access, (list, tuple))
        or len(access) != 2
        or any(not isinstance(item, bool) for item in access)
    ):
        return False, False
    return tuple(access)


@contextmanager
def _callback_scope(ctx: Any):
    token = _ACCESS.set(_callback_access(ctx))
    try:
        yield
    finally:
        _ACCESS.reset(token)


def memory_access_allowed(*, write: bool = False) -> bool:
    access = _ACCESS.get()
    if access is not None:
        return access[1 if write else 0]
    context = TOOL_PERMISSION_CONTEXT.get()
    if context is None or not (context.group_digital_avatar and context.avatar_mode):
        return True
    return not write and context.enable_memory


def memory_tool_allowed(name: str) -> bool:
    # All mutating operations are denied, including future tools not classified as reads.
    reads = {"agent_memory_search", "agent_memory_read_md_file", "agent_memory_profile", "agent_memory_video_status",
             "agent_memory_coding_memory_search", "agent_memory_coding_memory_read",
             "team_memory_search", "team_memory_read"}
    return memory_access_allowed(write=name not in reads)


def guard_document_memory_rail(base: type) -> type:
    class ChannelDocumentMemoryRail(base):
        async def before_invoke(self, ctx: Any) -> None:
            with _callback_scope(ctx):
                await super().before_invoke(ctx)

        async def before_model_call(self, ctx: Any) -> None:
            with _callback_scope(ctx):
                await super().before_model_call(ctx)

        async def after_invoke(self, ctx: Any) -> None:
            with _callback_scope(ctx):
                await super().after_invoke(ctx)

        async def before_tool_call(self, ctx: Any) -> None:
            with _callback_scope(ctx):
                inputs = ctx.inputs
                name = getattr(inputs, "tool_name", "")
                if name.startswith(("agent_memory_", "team_memory_")) and not memory_tool_allowed(name):
                    from jiuwenswarm.common.i18n import t

                    result = {"success": False, "error": t("tools.memory.channel_access_denied")}
                    tool_call_id = getattr(getattr(inputs, "tool_call", None), "id", "")
                    ctx.extra["_skip_tool"] = True
                    inputs.tool_result = result
                    inputs.tool_msg = ToolMessage(content=json.dumps(result), tool_call_id=tool_call_id)
                    return
                await super().before_tool_call(ctx)

        async def after_tool_call(self, ctx: Any) -> None:
            with _callback_scope(ctx):
                await super().after_tool_call(ctx)

        async def on_tool_exception(self, ctx: Any) -> None:
            with _callback_scope(ctx):
                await super().on_tool_exception(ctx)

        def _enqueue_write(self, write: Callable[[], Awaitable[None]]) -> None:
            if memory_access_allowed(write=True):
                super()._enqueue_write(write)

    return ChannelDocumentMemoryRail
