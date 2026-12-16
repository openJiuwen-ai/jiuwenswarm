"""Host-side binding at the actual Tool.invoke/stream boundary.

Focused foreground binding for embedders/tests. Product assembly and background
ownership use RuntimeGuardManager. Model arguments and DLL messages never supply identity.
"""

from functools import wraps

from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.core.sys_operation.local.process_launcher import bind_process_launcher

from jiuwenswarm.server.runtime.runtime_guard_dispatch import approval_card
from jiuwenswarm.server.runtime.runtime_guard_policy import is_command_tool


def bind_guarded_tool(tool, *, session_id: str, execution_factory) -> None:
    """Wrap an owned tool once. The factory receives trusted ids and card output.

    The caller must install this on per-session LOCAL tools after ordinary
    permission rails are configured. Background ownership is not supported in
    this helper: the Job is closed when invocation/stream consumption ends.
    """
    if getattr(tool, "dll_guard_bound", False):
        raise ValueError("Tool already has a DLL Guard binding")
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("An owning session is required")

    def execution(kwargs):
        call_id, session = kwargs.get("tool_call_id"), kwargs.get("session")
        if not isinstance(call_id, str) or not call_id.strip() or session is None:
            raise ValueError("Runtime guard requires the SDK tool call id and session")

        async def emit(event):
            await session.write_stream(OutputSchema(type="chat.ask_user_question", index=0,
                                                   payload=approval_card(event)))

        name = getattr(getattr(tool, "card", None), "name", "")
        return execution_factory(session_id=session_id, tool_call_id=call_id, emit=emit,
                                 root_command_approved=is_command_tool(name))

    invoke, stream = tool.invoke, tool.stream

    @wraps(invoke)
    async def guarded_invoke(inputs, **kwargs):
        async with execution(kwargs) as guard:
            with bind_process_launcher(guard.launch):
                return await invoke(inputs, **kwargs)

    @wraps(stream)
    async def guarded_stream(inputs, **kwargs):
        async with execution(kwargs) as guard:
            with bind_process_launcher(guard.launch):
                async for chunk in stream(inputs, **kwargs):
                    yield chunk

    tool.invoke, tool.stream = guarded_invoke, guarded_stream
    tool.dll_guard_bound = True
