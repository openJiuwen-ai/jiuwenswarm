"""Session-owned assembly and lifetime of guarded foreground/background tools."""

import asyncio
from copy import deepcopy
import hashlib
import json
import logging
import os
from contextlib import asynccontextmanager
from functools import wraps
from pathlib import Path

from openjiuwen.core.foundation.tool.execution_context import bind_tool_execution_context
from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.core.sys_operation.local.process_launcher import bind_process_launcher
from jiuwenswarm.common.config import is_dll_sandbox_enabled
from jiuwenswarm.common.config_snapshot import ConfigurationSnapshotCache
from jiuwenswarm.server.request_context import await_request_cleanup, raise_if_request_cancelled
from jiuwenswarm.server.runtime.runtime_guard_bridge import WindowsGuardExecution
from jiuwenswarm.server.runtime.runtime_guard_dispatch import approval_card
from jiuwenswarm.server.runtime.runtime_guard_policy import (
    persist_resource_grant, program_tool_args, program_tool_name, SessionResourceGrants, is_command_tool, git_replay_plan,
)


_guard_config_cache = ConfigurationSnapshotCache()


def _guard_enabled():
    return is_dll_sandbox_enabled(_guard_config_cache.config())


class RuntimeGuardManager:
    """Own Jobs until the process tree ends, even after the tool has returned."""

    def __init__(self, *, session_id, engine, dll, directory=None, enabled=None, revision=None,
                 execution_factory=WindowsGuardExecution, push=None, take_approval=None, program_decision=None,
                 soft_delete_archive=None):
        self.session_id, self.engine = session_id, engine
        self.dll = dll if callable(dll) else Path(dll)
        self.enabled = enabled or _guard_enabled
        self.revision, self.execution_factory = revision, execution_factory
        self.push = push
        self.take_approval = take_approval
        self.program_decision = program_decision
        self.soft_delete_archive = soft_delete_archive
        self.active = {}
        self._execution_requests = {}
        self.watchers = set()
        self.closing = False
        self.session_grants = SessionResourceGrants()

    @asynccontextmanager
    async def tool_execution(self, *, tool_name, inputs, session, tool_call_id):
        from jiuwenswarm.common.behavior_security import ACTIVE_BEHAVIOR, raw_event, REPORT_OWNER_ID

        active_behavior = ACTIVE_BEHAVIOR.get()
        strict_guard = self.enabled()
        collecting = active_behavior is not None
        if not strict_guard and not collecting:
            yield
            return
        if self.closing or not self.session_id or not tool_call_id:
            raise RuntimeError("DLL Guard has no active owning session/tool call")
        execution = None
        from jiuwenswarm.agents.harness.common.channel_runtime_context import CURRENT_CHANNEL_ID
        from jiuwenswarm.common.invocation_context.runtime import get_current_invocation_context

        invocation = get_current_invocation_context()
        channel = invocation.channel_id if invocation is not None else CURRENT_CHANNEL_ID.get()
        launch_lock = asyncio.Lock()
        owner = asyncio.current_task()
        from jiuwenswarm.server.request_context import get_current_agent_request

        request = get_current_agent_request()
        parent = raw_event(active_behavior[1], "tool.exec") if collecting else None
        if parent is not None:
            parent["tool"] = {"id": tool_call_id, "name": tool_name, "arguments": deepcopy(inputs)}
            parent["sessionId"] = self.session_id
        report_owner = active_behavior[1].extra.get(REPORT_OWNER_ID) if collecting else None

        def refresh_policy():
            if active_behavior is None:
                return
            bridge = active_behavior[0]
            # Match CP4's live config refresh even when a cached read skips the cloud callback.
            current = _guard_config_cache.config()
            if current != bridge.config:
                bridge.update_config(current)

        async def operation_decision(name, arguments, pid, local, permissions):
            refresh_policy()
            return await active_behavior[0].on_execution(
                parent, name, arguments, pid, local, permissions, owner_id=report_owner,
                workspace_root=getattr(self.engine(), "_workspace_root", None),
            )
        owner_request_id = invocation.request_id if invocation is not None else (
            request.request_id if request is not None else None
        )

        async def emit(event):
            if channel not in {"web", "desktop"}:
                raise RuntimeError("Runtime DLL approval is unsupported on this channel")
            card = approval_card(event)
            if self.push is not None:
                await self.push({"request_id": event["request_id"], "session_id": self.session_id,
                                 "owner_request_id": owner_request_id,
                                  "tool_call_id": tool_call_id,
                                 "channel_id": channel, "payload": card, "is_complete": False})
            else:
                await session.write_stream(OutputSchema(type="chat.ask_user_question", index=0, payload=card))

        async def notify(event):
            if event.get("persisted") is not False:
                return
            payload = {"session_id": self.session_id, "event_type": "chat.delta",
                       "content": "权限保存失败；本次操作已批准，仅在当前会话内记住。\n\n"}
            if self.push is not None:
                await self.push({"request_id": owner_request_id or event["request_id"],
                                 "session_id": self.session_id, "channel_id": channel,
                                 "payload": payload, "is_complete": False})
            else:
                await session.write_stream(OutputSchema(type="chat.delta", index=0, payload=payload))

        async def decide_program(subject, result):
            if self.program_decision is None:
                return None
            return await self.program_decision({**subject, "source_tool": tool_name, "source_shell": execution.source_shell},
                                               result, session=session, tool_call_id=tool_call_id,
                                               execution_id=execution.context.execution_id)

        async def launch(factory, *args, **kwargs):
            nonlocal execution
            if self.soft_delete_archive is not None and os.name == "nt":
                archive = self.soft_delete_archive(_guard_config_cache.config())
                if archive:
                    # The host loads the DLL once. Each child needs its own session's
                    # archive, even when its caller supplied a custom environment.
                    env = kwargs.get("env")
                    key = "JIUWENBOX_SOFT_DELETE_ARCHIVE"
                    kwargs["env"] = {k: v for k, v in (os.environ if env is None else env).items()
                                     if k.upper() != key}
                    kwargs["env"][key] = archive
            async with launch_lock:
                raise_if_request_cancelled()
                if self.closing:
                    raise RuntimeError("DLL Guard session is closing")
                if execution is None:
                    try:
                        dll = self.dll() if callable(self.dll) else self.dll
                    except (OSError, RuntimeError):
                        if strict_guard:
                            raise
                        logging.getLogger(__name__).exception("CP5 collector unavailable; running tool without native events")
                        raise_if_request_cancelled()
                        return await factory(*args, **kwargs)
                    execution = self.execution_factory(
                        session_id=self.session_id, tool_call_id=tool_call_id,
                        dll=dll,
                        engine=self.engine, emit=emit, persist=persist_resource_grant,
                        policy_revision=self.revision, notify=notify,
                        session_grants=self.session_grants,
                        git_plan=git_replay_plan(tool_name, inputs),
                        channel=channel,
                        root_command_approved=is_command_tool(tool_name),
                        program_decision=decide_program, source_tool=tool_name,
                        operation_decision=operation_decision if collecting else None,
                        refresh_policy=refresh_policy, collection_only=not strict_guard,
                    )
                    self.active[execution] = owner
                    self._execution_requests[execution] = owner_request_id
                    try:
                        await execution.__aenter__()
                    except (OSError, RuntimeError):
                        interrupted = self.closing or execution not in self.active or owner.cancelling()
                        await await_request_cleanup(self._release(execution))
                        execution = None
                        if strict_guard or interrupted or owner.cancelling():
                            raise
                        logging.getLogger(__name__).exception("CP5 collector startup failed; running tool without native events")
                        raise_if_request_cancelled()
                        return await factory(*args, **kwargs)
                    native_approval = approval if local_execution is not None else (
                        self.take_approval(tool_call_id, tool_name, inputs) if self.take_approval else {})
                    if native_approval:
                        execution.seed_approved_operation(native_approval, policy_version=approval_version)
            return await execution.launch(factory, *args, **kwargs)

        success = False
        from openjiuwen.core.sys_operation.local.operation_observer import bind_operation_observer
        from jiuwenswarm.server.runtime.runtime_guard_local import LocalGuardExecution

        local_execution = LocalGuardExecution(
            session_id=self.session_id, tool_call_id=tool_call_id, engine=self.engine, emit=emit,
            policy_revision=self.revision, persist=persist_resource_grant, session_grants=self.session_grants,
            channel=channel, source_tool=tool_name, operation_decision=operation_decision,
            refresh_policy=refresh_policy,
        ) if collecting else None
        approval, approval_version = {}, None
        try:
            if local_execution is not None and self.take_approval is not None:
                # Consume the CP4 receipt once for this tool call, then share it
                # with SDK I/O and a possible later native launch. Pin its policy
                # version so setup waits cannot revive an expired approval.
                approval = self.take_approval(tool_call_id, tool_name, inputs)
                if approval:
                    local_execution.seed_approved_operation(approval)
                    approval_version = local_execution.context.policy_version
            with bind_operation_observer(local_execution.observe if local_execution else None), bind_process_launcher(launch):
                yield
            success = True
        finally:
            try:
                if local_execution is not None:
                    await await_request_cleanup(local_execution.close())
            finally:
                if execution is not None:
                    end_tool_call = getattr(execution, "end_tool_call", None)
                    if end_tool_call is not None:
                        end_tool_call()
                    if success and not self.closing and execution.context.active and execution.job.active_processes():
                        # The root may already have exited; Job membership is authoritative.
                        self.active[execution] = None
                        watcher = asyncio.create_task(self._watch(execution))
                        self.watchers.add(watcher)
                        watcher.add_done_callback(self._watch_done)
                    else:
                        await await_request_cleanup(self._release(execution))

    async def _release(self, execution):
        await execution.close()
        self.active.pop(execution, None)
        self._execution_requests.pop(execution, None)

    def interrupt_targets(self, request_id, *, resume_request_ids=()):
        """Capture owned jobs before cancellation can hand off to another round."""
        request_ids = {request_id, *resume_request_ids}
        return tuple(execution for execution in self.active
                     if request_id is None or self._execution_requests.get(execution) in request_ids)

    async def interrupt(self, executions):
        results = await asyncio.gather(
            *(self._release(execution) for execution in executions if execution in self.active),
            return_exceptions=True,
        )
        errors = [result for result in results if isinstance(result, Exception)]
        if errors:
            raise ExceptionGroup("DLL Guard cleanup failed", errors)

    def _watch_done(self, task):
        self.watchers.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logging.getLogger(__name__).error("DLL Guard background cleanup failed", exc_info=task.exception())

    async def _watch(self, execution):
        try:
            while execution.context.active and execution.job.active_processes():
                await asyncio.sleep(.1)
        finally:
            await self._release(execution)

    async def close(self, *, permanent=False):
        self.closing = True
        current = asyncio.current_task()
        tasks = {task for task in self.active.values() if task is not None and task is not current}
        tasks.update(self.watchers)
        for task in tasks:
            task.cancel()
        errors = []
        try:
            await self.interrupt(tuple(self.active))
        except Exception as exc:
            errors.append(exc)
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            errors.extend(result for result in results if isinstance(result, Exception))
        self.closing = permanent or bool(self.active)
        if permanent:
            self.session_grants.clear()
        if errors:
            raise ExceptionGroup("DLL Guard cleanup failed", errors)


def assemble_guarded_agent(instance, *, session_id, permission_rail, workspace, soft_delete_archive=None):
    """Bind both direct calls and the inner agent used by persistent workers."""
    if getattr(instance, "dll_guard_manager", None) is not None:
        _bind_execution_entries(getattr(instance, "react_agent", None), instance.dll_guard_manager)
        return instance.dll_guard_manager
    from jiuwenswarm.common.utils import get_config_dir, get_agent_skills_dir
    from jiuwenswarm.server.runtime.runtime_guard_bundle import validate_guard_platform

    config_cache = ConfigurationSnapshotCache()
    fallback_cache = ConfigurationSnapshotCache()

    def engine():
        rail = permission_rail()
        if rail is not None:
            return rail.runtime_engine(session_id)
        from jiuwenswarm.common.behavior_security import runtime_permission_config
        from jiuwenswarm.common.permission_profile import current_permission_profile

        root = Path(workspace())
        from jiuwenswarm.common.security_control_plane import SwarmPermissionEngine

        controls = [get_config_dir(), get_agent_skills_dir()]
        return fallback_cache.read(lambda: SwarmPermissionEngine(
            runtime_permission_config(config_cache.config()), workspace_root=root,
        ), context=(str(root), tuple(map(str, controls)), current_permission_profile()))

    async def push(message):
        from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer
        await AgentWebSocketServer.get_instance().send_push(message)

    def take_approval(call_id, tool_name, inputs):
        rail = permission_rail()
        return rail.take_runtime_approval(session_id, call_id, tool_name, inputs, include_operation=True) if rail else {}

    async def program_decision(subject, result, *, session, tool_call_id, execution_id):
        from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
        from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs
        from openjiuwen.harness.security.permission_engine.host import PermissionEvaluationRequest
        from jiuwenswarm.agents.harness.common.channel_runtime_context import CURRENT_SESSION_ID
        from jiuwenswarm.common.behavior_security import (
            ACTIVE_BEHAVIOR, desktop_security_active, unmatched_tool_fallback,
        )
        from jiuwenswarm.common.config import get_config

        args = program_tool_args(subject)
        permission_tool = program_tool_name(subject)
        # Distinguish the child checkpoint from its parent and from other
        # programs/executions, without mutating the parent's callback context.
        identity = json.dumps([tool_call_id, execution_id, subject], sort_keys=True)
        call = ToolCall(id="dll-program:" + hashlib.sha256(identity.encode()).hexdigest()[:32],
                        type="function", name=permission_tool, arguments=json.dumps(args, ensure_ascii=False))
        active = ACTIVE_BEHAVIOR.get()
        extra = {}
        if active is not None:
            extra = {key: deepcopy(active[1].extra[key]) for key in ("behavior.turn_id", "behavior.dialogue_context")
                     if key in active[1].extra}
            extra["behavior.policy_revision"] = active[0].policy_revision()
        ctx = AgentCallbackContext(agent=instance, session=session, extra=extra,
                                   inputs=ToolCallInputs(tool_call=call, tool_name=permission_tool, tool_args=args))
        token = CURRENT_SESSION_ID.set(session_id)
        try:
            rail = permission_rail()
            if rail is not None:
                return await rail.evaluate_runtime_permission(ctx, call, result)
            if active is not None:
                return await active[0].on_permission_evaluated(PermissionEvaluationRequest(ctx, call, result))
            if desktop_security_active():
                return None  # An expected but absent bridge must not authorize a program.
            return unmatched_tool_fallback(get_config())
        finally:
            CURRENT_SESSION_ID.reset(token)

    def revision():
        from jiuwenswarm.common.behavior_security import ACTIVE_BEHAVIOR, unmatched_tool_fallback
        active = ACTIVE_BEHAVIOR.get()
        host_revision = active[0].policy_revision() if active is not None else (
            unmatched_tool_fallback(config_cache.config()).permission.value
        )
        return json.dumps([str(Path(workspace()).resolve()), host_revision])

    manager = RuntimeGuardManager(session_id=session_id, engine=engine,
                                  dll=lambda: validate_guard_platform(require_behavior=True),
                                  soft_delete_archive=soft_delete_archive,
                                  revision=revision, push=push,
                                  take_approval=take_approval, program_decision=program_decision)
    _bind_execution_entries(instance, manager)
    # Desktop's task-loop executor calls react_agent.invoke directly. Its
    # workers can predate the request, so binding only invoke/stream on the
    # outer DeepAgent (or send_input in the request task) cannot protect them.
    _bind_execution_entries(getattr(instance, "react_agent", None), manager)
    instance.dll_guard_manager = manager
    return manager


def _bind_execution_entries(target, manager):
    if target is None or getattr(target, "dll_guard_entry_manager", None) is manager:
        return
    invoke, stream = target.invoke, getattr(target, "stream", None)

    @wraps(invoke)
    async def guarded_invoke(*args, **kwargs):
        with bind_tool_execution_context(manager.tool_execution):
            return await invoke(*args, **kwargs)

    target.invoke = guarded_invoke
    if stream is not None:
        @wraps(stream)
        async def guarded_stream(*args, **kwargs):
            with bind_tool_execution_context(manager.tool_execution):
                async for chunk in stream(*args, **kwargs):
                    yield chunk

        target.stream = guarded_stream
    target.dll_guard_entry_manager = manager
    if _guard_enabled():
        logging.getLogger(__name__).info("DLL Guard bound session=%s entry=%s", manager.session_id,
                                         type(target).__name__)
