# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Host wiring for the local Security DLL Guard."""

import json
import os
from collections.abc import Callable
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any

from agent_shield.intercepts.native_call.dll_guard import (
    PermissionConfirmResponse,
    RuntimeApprovalEvent,
    RuntimeApprovalRequests,
    RuntimeGuardManager,
    RuntimePermissionEngine,
    validate_guard_platform,
)
from agent_shield.intercepts.native_call.dll_guard.launcher import bind_process_launcher as bind_guard_launcher
from openjiuwen.core.foundation.tool.execution_context import bind_tool_execution_context
from openjiuwen.core.sys_operation.local.process_launcher import bind_process_launcher

from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import single_use_permission_options
from jiuwenswarm.agents.harness.common.rails.interrupt.permission_options import (
    ALLOW_ONCE, REJECT, resolve_permission_action,
)
from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import TOOL_PERMISSION_CHANNEL_ID
from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.host_services import send_runtime_push
from jiuwenswarm.common.i18n import t
from jiuwenswarm.enterprise.config.preferred_language import resolve_preferred_language
from jiuwenswarm.enterprise.edition import is_enterprise

_approvals = RuntimeApprovalRequests()
_SOFT_DELETE_ENABLED = "JIUWENBOX_SOFT_DELETE"
_SOFT_DELETE_ARCHIVE = "JIUWENBOX_SOFT_DELETE_ARCHIVE"


@contextmanager
def _bind_launchers(launcher, soft_delete_archive: Callable[[], Path | None]):
    async def launch(factory, *args, **kwargs):
        archive = soft_delete_archive()
        supplied_env = kwargs.get("env")
        env = os.environ if supplied_env is None else supplied_env
        recovery_keys = {_SOFT_DELETE_ENABLED, _SOFT_DELETE_ARCHIVE}
        if archive is not None or any(os.fsdecode(key).upper() in recovery_keys for key in env):
            child_env = {key: value for key, value in env.items() if os.fsdecode(key).upper() not in recovery_keys}
            if archive is not None:
                child_env[_SOFT_DELETE_ENABLED] = "1"
                child_env[_SOFT_DELETE_ARCHIVE] = str(archive)
            kwargs["env"] = child_env
        return await launcher(factory, *args, **kwargs)

    with bind_process_launcher(launch), bind_guard_launcher(launch):
        yield


async def _emit_approval(event: RuntimeApprovalEvent, channel: str) -> None:
    request_id = event["request_id"]
    resource = event["resource"]
    language = resolve_preferred_language()
    delivered = await send_runtime_push(
        {
            "request_id": request_id,
            "session_id": event["session_id"],
            "channel_id": channel,
            "payload": {
                "event_type": "chat.ask_user_question",
                "request_id": request_id,
                "source": "permission_interrupt",
                "questions": [{
                    "card_id": request_id,
                    "tool_call_id": event["tool_call_id"],
                    "header": t("runtime.dll_guard.approval_title", language=language),
                    "question": t(
                        "runtime.dll_guard.approval_question",
                        language=language,
                        resource=json.dumps(resource, ensure_ascii=False, indent=2),
                    ),
                    "tool_payload": resource,
                    "options": single_use_permission_options(),
                    "multi_select": False,
                }],
            },
        }
    )
    if not delivered:
        raise RuntimeError("No active delivery channel for DLL Guard approval")


def resolve_runtime_reply(session_id: str, request_id: str, params: dict[str, Any]) -> bool:
    """Resolve only the pending native operation authorized by this answer."""
    answers = params.get("answers")
    from_permission_interrupt = params.get("source") == "permission_interrupt"
    single_answer_for_request = (
        isinstance(answers, list) and len(answers) == 1
        and isinstance(answers[0], dict) and answers[0].get("card_id") == request_id
    )
    if not from_permission_interrupt or not single_answer_for_request:
        return False
    selected = answers[0].get("selected_options")
    if not isinstance(selected, list) or len(selected) != 1 or not isinstance(selected[0], str):
        return False
    action = resolve_permission_action(selected[0])
    if action not in {ALLOW_ONCE, REJECT}:
        return False
    return _approvals.resolve(session_id, request_id, PermissionConfirmResponse(approved=action == ALLOW_ONCE))


def assemble_guarded_agent(adapter: Any, workspace: str) -> RuntimeGuardManager:
    """Bind the session policy and local launcher at the Agent execution entries."""
    if is_enterprise():
        raise RuntimeError("DLL Guard requires a local personal edition Worker")
    validate_guard_platform()
    session_id = getattr(adapter, "_parent_session_id")
    engine = None
    engine_key = None

    def snapshot():
        rail = getattr(adapter, "_permission_rail", None)
        if rail is not None:
            return rail.get_permission_snapshot(session_id)
        return (get_config() or {}).get("permissions") or {}

    def policy():
        nonlocal engine, engine_key
        config = snapshot()
        root_path = getattr(adapter, "_permission_workspace_root", None) or workspace
        if not getattr(adapter, "_enable_auto_permission", False):
            paths = adapter.get_session_workspace_paths(session_id)
            if paths is not None and paths.is_projectless:
                # Work binds its projectless task directory after agent initialization.
                root_path = paths.runtime_workspace_root
        root = Path(root_path).resolve()
        key = (root, json.dumps(config, sort_keys=True, ensure_ascii=False, default=str))
        if key != engine_key:
            runtime = config.get("runtime") or {}
            engine = RuntimePermissionEngine(
                config, workspace_root=root, trusted_dirs=runtime.get("trusted_dirs") or (),
            )
            engine_key = key
        return engine

    def revision():
        policy()
        return json.dumps([str(engine_key[0]), engine_key[1]])

    def soft_delete_archive() -> Path | None:
        current = policy()
        section = current.config.get("soft_delete")
        if not isinstance(section, dict) or section.get("enabled") is not True:
            return None
        archive = section.get("archive_dir")
        if archive is not None and not isinstance(archive, str):
            raise ValueError("permissions.soft_delete.archive_dir must be a path string")
        if archive and archive.strip():
            return Path(os.path.expandvars(archive.strip())).expanduser().resolve()
        paths = adapter.get_session_workspace_paths(session_id)
        root = paths.runtime_workspace_root if paths is not None else current.workspace_root
        return root / ".trash"

    async def emit(event: RuntimeApprovalEvent) -> None:
        channel = TOOL_PERMISSION_CHANNEL_ID.get() or getattr(adapter, "_channel_id")
        await _emit_approval(event, channel)

    manager = RuntimeGuardManager(
        session_id=session_id,
        engine=policy,
        dll=validate_guard_platform,
        revision=revision,
        emit=emit,
        approvals=_approvals,
        bind_launcher=lambda launcher: _bind_launchers(launcher, soft_delete_archive),
    )
    _bind_agent(getattr(adapter, "_instance"), manager)
    inner = getattr(getattr(adapter, "_instance"), "react_agent", None)
    if inner is not None:
        _bind_agent(inner, manager)
    return manager


def _bind_agent(agent: Any, manager: RuntimeGuardManager) -> None:
    # 幂等绑定：重复初始化会先 close(permanent=True) 旧 manager 再重新装配，
    # 但 agent.invoke / agent.stream 已是上一层的 guard 闭包——直接再包一层
    # 会让工具实际跑在已关闭的旧 manager 上下文里（内层绑定覆盖外层）。
    # 始终从最初捕获的原始入口重新包装，保证任意次重复装配都只有一层 guard。
    original = getattr(agent, "dll_guard_entry", None)
    if original is None:
        original = (agent.invoke, agent.stream)
        agent.dll_guard_entry = original
    invoke, stream = original

    @wraps(invoke)
    async def guarded_invoke(*args, **kwargs):
        with bind_tool_execution_context(manager.tool_execution):
            return await invoke(*args, **kwargs)

    @wraps(stream)
    async def guarded_stream(*args, **kwargs):
        source = stream(*args, **kwargs)
        try:
            while True:
                # Release the task-local binding before handing a chunk to the caller.
                with bind_tool_execution_context(manager.tool_execution):
                    try:
                        chunk = await anext(source)
                    except StopAsyncIteration:
                        break
                yield chunk
        finally:
            with bind_tool_execution_context(manager.tool_execution):
                await source.aclose()

    agent.invoke = guarded_invoke
    agent.stream = guarded_stream
