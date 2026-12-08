"""Ownership at actual invocation, lazy concurrent launch and background lifetime."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openjiuwen.core.sys_operation.local.process_launcher import create_process
from jiuwenswarm.server.runtime.runtime_guard_manager import RuntimeGuardManager, assemble_guarded_agent


def assembled_manager(tmp_path, monkeypatch, config):
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail

    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config)
    monkeypatch.setattr("jiuwenswarm.common.utils.get_config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr("jiuwenswarm.common.utils.get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr("jiuwenswarm.common.utils.get_agent_skills_dir", lambda: tmp_path / "skills")
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist.load_session_permissions_overlay",
        lambda _session: {},
    )

    async def stream(*_args, **_kwargs):
        if False:
            yield None

    instance = SimpleNamespace(invoke=AsyncMock(), stream=stream)
    rail = build_permission_rail(config)
    owner = assemble_guarded_agent(instance, session_id="runtime-session", permission_rail=lambda: rail,
                                    workspace=lambda: str(tmp_path))
    return owner, rail


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_closed,expected", [(False, "allow"), (True, "ask")])
async def test_program_uses_actual_swarm_host_fallback(tmp_path, monkeypatch, fail_closed, expected):
    from openjiuwen.harness.security.permission_engine.models import PermissionLevel, PermissionResult

    monkeypatch.setenv("CLAW_BEHAVIOR_SECURITY", "0")
    config = {"permissions": {"enabled": True, "package_builtin_rules": False, "defaults": {"*": "allow"}},
              "security": {"fail_closed": {"enabled": fail_closed}}}
    owner, rail = assembled_manager(tmp_path, monkeypatch, config)
    engine = rail.runtime_engine("runtime-session")
    result = await engine.check_permission("bash", {"command": "which bash"})
    assert result.is_undetermined
    subject = {"kind": "program", "exe": str(tmp_path / "which.exe"), "argv": ["bash"], "cwd": str(tmp_path)}
    decision = await owner.program_decision(subject, PermissionResult(PermissionLevel.UNDETERMINED),
        session=SimpleNamespace(get_session_id=lambda: "runtime-session"), tool_call_id="tool", execution_id="exec")
    assert decision.permission.value == expected


@pytest.mark.asyncio
async def test_program_host_policy_change_invalidates_execution_grants(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.runtime_guard_context import RuntimeGuardContext
    from jiuwenswarm.server.runtime.runtime_guard_policy import resource_grant
    from openjiuwen.harness.security.permission_engine.models import PermissionConfirmResponse

    monkeypatch.setenv("CLAW_BEHAVIOR_SECURITY", "0")
    config = {"permissions": {"enabled": True, "package_builtin_rules": False},
              "security": {"fail_closed": {"enabled": True}}}
    owner, _rail = assembled_manager(tmp_path, monkeypatch, config)
    first = owner.revision()
    context = RuntimeGuardContext("s", "c", first)
    subject = {"kind": "program", "exe": str(tmp_path / "program.exe"), "argv": [], "cwd": str(tmp_path)}
    grant = resource_grant(subject, PermissionConfirmResponse(approved=True))
    context.remember("dll_runtime_program", grant, policy_version=first)
    assert context.matches(subject, execution_id=context.execution_id, policy_version=first)
    config["security"]["fail_closed"]["enabled"] = False
    assert owner.revision() != first
    context.update_policy_version(owner.revision())
    assert not context.matches(subject, execution_id=context.execution_id, policy_version=owner.revision())


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict,expected", [("allow", "allow"), ("deny", "deny"), ("clarify", "ask"),
                                               ("unavailable", "deny")])
async def test_runtime_program_cloud_identity_and_parent_isolation(tmp_path, monkeypatch, verdict, expected):
    import httpx
    from openjiuwen.harness.security.permission_engine.models import PermissionLevel, PermissionResult
    from jiuwenswarm.common.behavior_security import ACTIVE_BEHAVIOR, BehaviorSecurityBridge
    from jiuwenswarm.agents.harness.common.channel_runtime_context import CURRENT_SESSION_ID

    monkeypatch.setenv("CLAW_BEHAVIOR_SECURITY", "1")
    monkeypatch.setenv("CLAW_SKILL_TOKEN", "test-token")
    config = {"permissions": {"enabled": True, "package_builtin_rules": False},
              "xiaoyi_work_security": {"cloud_authorization": {"enabled": True}}}
    requests = []

    def respond(request):
        import json
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"decision": verdict})

    bridge = BehaviorSecurityBridge(config, transport=httpx.MockTransport(respond))
    parent = SimpleNamespace(extra={"behavior.turn_id": "turn", "behavior.dialogue_context": ["user message"],
                                    "behavior.finished": False}, inputs=object())
    parent_extra = dict(parent.extra)
    active = ACTIVE_BEHAVIOR.set((bridge, parent, asyncio.get_running_loop()))
    stale = CURRENT_SESSION_ID.set("stale-session")
    try:
        owner, _rail = assembled_manager(tmp_path, monkeypatch, config)
        session = SimpleNamespace(get_session_id=lambda: "runtime-session")
        subject = {"kind": "program", "exe": str(tmp_path / "which.exe"), "argv": ["bash"], "cwd": str(tmp_path)}
        local = PermissionResult(PermissionLevel.UNDETERMINED, "tiered_policy:unmatched")
        for execution, arguments in [("e1", ["bash"]), ("e1", ["bash"]), ("e1", ["python"]), ("e2", ["bash"])]:
            result = await owner.program_decision({**subject, "argv": arguments}, local, session=session,
                                                  tool_call_id="parent", execution_id=execution)
            assert result.permission.value == expected
        assert len(requests) == 3  # Same checkpoint is reused; another program/execution is separate.
        assert len({event["eventId"] for event in requests}) == 3
        assert all(event["sessionId"] == "runtime-session" and event["tool"]["id"].startswith("dll-program:")
                   for event in requests)
        assert all("which.exe" in event["tool"]["arguments"]["command"] for event in requests)
        assert parent.extra == parent_extra and local.is_undetermined
        assert CURRENT_SESSION_ID.get() == "stale-session"
    finally:
        CURRENT_SESSION_ID.reset(stale)
        ACTIVE_BEHAVIOR.reset(active)
        await bridge.close()


class Execution:
    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.context = SimpleNamespace(active=True)
        self.alive = 1
        self.job = SimpleNamespace(active_processes=lambda: self.alive)
        self.closed = 0
        self.instances.append(self)

    async def __aenter__(self):
        await asyncio.sleep(0)
        return self

    async def launch(self, factory, *args, **kwargs):
        return await factory(*args, **kwargs)

    async def close(self):
        if self.context.active:
            self.closed += 1
            self.context.active = False
            self.alive = 0


def manager(tmp_path, **kwargs):
    return RuntimeGuardManager(session_id="s", engine=lambda: None, dll=tmp_path / "guard.dll",
        directory=tmp_path, enabled=lambda: True, execution_factory=Execution, **kwargs)


@pytest.mark.skipif(os.name != "nt", reason="Windows soft-delete environment")
@pytest.mark.asyncio
@pytest.mark.parametrize("custom", [False, True])
async def test_launch_uses_session_archive_after_host_loaded_another_workspace(tmp_path, monkeypatch, custom):
    key = "JIUWENBOX_SOFT_DELETE_ARCHIVE"
    old_archive = str(tmp_path / "first" / ".trash")
    archive = str(tmp_path / "second" / ".trash")
    monkeypatch.setenv(key, old_archive)
    monkeypatch.setattr("jiuwenswarm.server.runtime.runtime_guard_manager._guard_config_cache.config", lambda: {})
    owner = manager(tmp_path, soft_delete_archive=lambda _config: archive)
    supplied = {key.lower(): old_archive, "KEEP": "1"} if custom else None
    factory = AsyncMock()
    try:
        async with owner.tool_execution(tool_name="bash", inputs={}, session=None, tool_call_id="second"):
            await create_process(factory, env=supplied)
        child = factory.await_args.kwargs["env"]
        assert child[key] == archive
        if custom:
            assert child == {key: archive, "KEEP": "1"}
            assert supplied[key.lower()] == old_archive
        assert os.environ[key] == old_archive
    finally:
        await owner.close(permanent=True)


@pytest.mark.asyncio
async def test_lazy_concurrent_launch_and_background_ownership(tmp_path):
    owner = manager(tmp_path)
    async with owner.tool_execution(tool_name="bash", inputs={}, session=None, tool_call_id="call"):
        assert not owner.active
        factory = AsyncMock(return_value="process")
        assert await asyncio.gather(create_process(factory), create_process(factory)) == ["process"] * 2
        assert len(owner.active) == 1
        execution = next(iter(owner.active))
    assert owner.active[execution] is None and not execution.closed
    execution.alive = 0
    await asyncio.gather(*owner.watchers)
    assert execution.closed == 1 and not owner.active


@pytest.mark.asyncio
async def test_stop_cancels_foreground_and_allows_next_call(tmp_path):
    owner = manager(tmp_path)
    started = asyncio.Event()

    async def run():
        async with owner.tool_execution(tool_name="code", inputs={}, session=None, tool_call_id="call"):
            await create_process(AsyncMock())
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(run())
    await started.wait()
    execution = next(iter(owner.active))
    await owner.close()
    assert task.cancelled() and execution.closed == 1 and not owner.active
    async with owner.tool_execution(tool_name="code", inputs={}, session=None, tool_call_id="next"):
        pass
    await owner.close(permanent=True)
    with pytest.raises(RuntimeError):
        async with owner.tool_execution(tool_name="code", inputs={}, session=None, tool_call_id="later"):
            pass


@pytest.mark.asyncio
async def test_tool_exit_retries_inactive_guard_instead_of_handing_off(tmp_path):
    owner = manager(tmp_path)
    async with owner.tool_execution(tool_name="bash", inputs={}, session=None, tool_call_id="call"):
        await create_process(AsyncMock())
        execution = next(iter(owner.active))
        execution.context.active = False
        execution.close = AsyncMock()

    execution.close.assert_awaited_once()
    assert not owner.active and not owner.watchers


@pytest.mark.asyncio
async def test_interrupt_releases_only_jobs_owned_by_the_target_request(tmp_path):
    from jiuwenswarm.server.request_context import reset_current_agent_request, set_current_agent_request

    owner = manager(tmp_path)

    async def launch(request_id):
        token = set_current_agent_request(SimpleNamespace(request_id=request_id))
        try:
            async with owner.tool_execution(tool_name="bash", inputs={}, session=None, tool_call_id=request_id):
                await create_process(AsyncMock())
        finally:
            reset_current_agent_request(token)

    try:
        await launch("old-request")
        await launch("approval-reply")
        targets = owner.interrupt_targets("old-request", resume_request_ids={"approval-reply"})
        assert len(targets) == 2
        await launch("new-request")
        new = owner.interrupt_targets("new-request")[0]
        await owner.interrupt(targets)
        assert all(target.closed == 1 for target in targets)
        assert not new.closed and set(owner.active) == {new}
    finally:
        await owner.close(permanent=True)


@pytest.mark.asyncio
async def test_disabled_preserves_original_subprocess_arguments(tmp_path):
    owner = manager(tmp_path)
    owner.enabled = lambda: False
    factory = AsyncMock(return_value="original")
    async with owner.tool_execution(tool_name="bash", inputs={}, session=None, tool_call_id=None):
        assert await create_process(factory, "command", cwd="workspace") == "original"
    factory.assert_awaited_once_with("command", cwd="workspace")
    assert not owner.active


@pytest.mark.asyncio
async def test_cleanup_failure_does_not_skip_other_jobs_and_can_retry(tmp_path):
    owner = manager(tmp_path)
    failed, other = Execution(), Execution()
    failed.close = AsyncMock(side_effect=OSError("locked staging file"))
    owner.active.update({failed: None, other: None})
    with pytest.raises(ExceptionGroup, match="cleanup failed"):
        await owner.close()
    assert other.closed == 1 and owner.active == {failed: None} and owner.closing
    failed.close = AsyncMock()
    await owner.close()
    assert not owner.active and not owner.closing
