"""Opt-in first-turn diagnostics for an isolated benchmark process.

Call install(mark, identity) once after loading the runtime. mark accepts
(step, elapsed_ms, **fields). identity returns request and session IDs.
No arguments, headers, credentials or callable representations are logged.
"""
import asyncio
import contextvars
import functools
import gc
import itertools
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from contextlib import asynccontextmanager


def executor_name(fn: Callable, args: tuple) -> str:
    """Unwrap asyncio.to_thread and explicit Context.run submissions."""
    while True:
        if isinstance(fn, functools.partial):
            args = fn.args + args
            fn = fn.func
            continue
        if not isinstance(getattr(fn, "__self__", None), contextvars.Context):
            return getattr(fn, "__qualname__", type(fn).__qualname__)
        if getattr(fn, "__name__", "") != "run" or not args or not callable(args[0]):
            return getattr(fn, "__qualname__", type(fn).__qualname__)
        fn, args = args[0], args[1:]


def install(mark: Callable, identity: Callable) -> None:
    """Attach process-lifetime probes to the benchmark server."""
    import httpx
    from openjiuwen.core.runner.resources_manager.resource_manager import ResourceMgr
    from openjiuwen.core.sys_operation import SysOperation
    from openjiuwen.harness import deep_agent
    from openjiuwen.harness.deep_agent import DeepAgent
    from openjiuwen.harness.rails.progressive_tool_rail import ProgressiveToolRail
    from openjiuwen.harness.schema.deep_agent_spec import SysOperationSpec

    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
        JiuwenSwarmCodeAdapter,
    )

    submit = asyncio.BaseEventLoop.run_in_executor
    if getattr(submit, "_first_turn_profile", False):
        return
    sequence = itertools.count()
    active_job = contextvars.ContextVar("first_turn_job", default=None)
    pending_gc = deque(maxlen=128)

    def flush_gc():
        # Collection can interrupt the sink while it holds a non-reentrant
        # lock. Only call the sink from a subsequent ordinary probe.
        for _ in range(len(pending_gc)):
            try:
                generation, duration, end, rid, sid = pending_gc.popleft()
            except IndexError:
                break
            mark(f"gc:{generation}", duration, t=end, rid=rid, sid=sid)

    def elapsed(name, start):
        tags = active_job.get() or {}
        mark(name, (time.perf_counter() - start) * 1000, **tags)
        flush_gc()

    @functools.wraps(submit)
    def traced_submit(loop, executor, func, *args):
        if isinstance(executor, ProcessPoolExecutor):
            return submit(loop, executor, func, *args)
        name = executor_name(func, args)
        rid, sid = identity()
        tags = {"rid": rid, "sid": sid, "task_id": next(sequence)}
        queued = time.perf_counter()

        def run():
            wait = time.perf_counter() - queued
            mark("xpool:" + name, None, wait_ms=wait * 1000, **tags)
            token = active_job.set(tags)
            start = time.perf_counter()
            try:
                return func(*args)
            finally:
                active_job.reset(token)
                mark("xpool_exec:" + name, (time.perf_counter() - start) * 1000, **tags)
                flush_gc()

        return submit(loop, executor, run)

    traced_submit._first_turn_profile = True  # pylint: disable=protected-access
    asyncio.BaseEventLoop.run_in_executor = traced_submit
    starts = {}

    def on_gc(phase, info):
        generation = info["generation"]
        if phase == "start":
            starts[generation] = time.perf_counter()
        elif generation in starts:
            end = time.perf_counter()
            duration = (end - starts.pop(generation)) * 1000
            if duration >= 1:
                rid, sid = identity()
                pending_gc.append((generation, duration, end, rid, sid))

    gc.callbacks.append(on_gc)
    init = deep_agent.init_rail

    @functools.wraps(init)
    def traced_init(rail, agent):
        start = time.perf_counter()
        try:
            return init(rail, agent)
        finally:
            elapsed("rail_init:" + type(rail).__name__, start)

    deep_agent.init_rail = traced_init
    finalize = ProgressiveToolRail.finalize_startup_async

    @functools.wraps(finalize)
    async def traced_finalize(rail, agent):
        start = time.perf_counter()
        try:
            return await finalize(rail, agent)
        finally:
            elapsed("rail_index:" + type(rail).__name__, start)

    ProgressiveToolRail.finalize_startup_async = traced_finalize
    register = DeepAgent._register_rail_selective  # pylint: disable=protected-access

    @functools.wraps(register)
    async def traced_register(agent, rail):
        start = time.perf_counter()
        try:
            return await register(agent, rail)
        finally:
            elapsed("rail_register:" + type(rail).__name__, start)

    DeepAgent._register_rail_selective = traced_register  # pylint: disable=protected-access

    def trace_method(owner: type, method: str, label: str) -> None:
        original = getattr(owner, method, None)
        if original is None:
            return

        @functools.wraps(original)
        def traced(*args, **kwargs):
            start = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                elapsed(label, start)

        setattr(owner, method, staticmethod(traced) if isinstance(vars(owner).get(method), staticmethod) else traced)

    # Inclusive spans: add includes construction and tool registration.
    trace_method(SysOperationSpec, "resolve", "sysop:resolve")
    trace_method(ResourceMgr, "get_sys_operation", "sysop:get")
    trace_method(ResourceMgr, "add_sys_operation", "sysop:add")
    trace_method(SysOperation, "__init__", "sysop:construct")
    trace_method(ResourceMgr, "_register_sys_operation_tools", "sysop:register_tools")
    adapter = interface_deep.JiuWenSwarmDeepAdapter
    trace_method(adapter, "_create_sys_operation", "sysop:create")
    trace_method(adapter, "_capture_permission_version", "permission:capture")
    trace_method(JiuwenSwarmCodeAdapter, "_build_code_spec_snapshot", "code:spec_snapshot")
    trace_method(adapter, "_build_agent_rails", "work:rails")
    trace_method(adapter, "_sync_browser_runtime_environment", "work:browser_env")
    trace_method(adapter, "_sync_mcp_credentials_environment", "work:mcp_env")
    trace_method(adapter, "_build_configured_subagents", "work:configured_subagents")
    trace_method(adapter, "_build_subagents_with_general_purpose", "work:subagents")

    guard = interface_deep._agent_build_registry_guard  # pylint: disable=protected-access

    @asynccontextmanager
    async def traced_guard():
        start = time.perf_counter()
        acquired = None
        try:
            async with guard():
                acquired = time.perf_counter()
                yield
        finally:
            end = time.perf_counter()
            mark("registry:wait", ((acquired or end) - start) * 1000, t=acquired or end)
            if acquired is not None:
                mark("registry:held", (end - acquired) * 1000, t=end)
            flush_gc()

    interface_deep._agent_build_registry_guard = traced_guard  # pylint: disable=protected-access
    send = httpx.AsyncClient.send

    @functools.wraps(send)
    async def traced_send(client, request, *args, **kwargs):
        if request.url.path.endswith("/chat/completions") and "trace" not in request.extensions:
            async def trace(event, info):
                if event in ("connection.connect_tcp.started", "http11.send_request_headers.started",
                             "http2.send_request_headers.started"):
                    mark("http:" + event, None, client_id=id(client))

            request.extensions["trace"] = trace
        return await send(client, request, *args, **kwargs)

    httpx.AsyncClient.send = traced_send
