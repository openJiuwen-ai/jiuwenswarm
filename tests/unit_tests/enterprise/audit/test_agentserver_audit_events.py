# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
    FileSkillGrantStore,
    bind_session_file_context,
    clear_session_file_context,
)
from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import (
    SkillAuthorizationRail,
)
from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
    SendFileToolkit,
    _SendFileRuntimeEnvelope,
)
from jiuwenswarm.server.sandbox.jiuwenbox_runner import JiuwenBoxRunner
from openjiuwen.harness.rails.skills.skill_authorization_rail import (
    SkillAuthorizationRail as CoreSkillAuthorizationRail,
)
from openjiuwen.harness.security.skill_authorization.grant_store import (
    get_skill_authorization_generation,
    peek_skill_grant_store,
    set_skill_grant_store,
)


@pytest.fixture(autouse=True)
def isolated_skill_authorization(tmp_path, monkeypatch):
    """Keep the process-wide grant store and session identity off real user state.

    ``get_skill_authorization_generation`` reads the global store, so a
    ``FileSkillGrantStore`` installed by an earlier test made this module fail
    with ``AbortError [110600]`` once no session context was bound.
    """
    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization import (
        file_store,
    )

    monkeypatch.setattr(file_store, "_WORKER_OWNERS", {})
    sessions = tmp_path / "sessions"
    (sessions / "audit-session").mkdir(parents=True)
    original = peek_skill_grant_store()
    set_skill_grant_store(
        FileSkillGrantStore(sessions_root=lambda: sessions, data_root=lambda: tmp_path)
    )
    bind_session_file_context("audit-session", sessions)
    yield
    clear_session_file_context()
    file_store._close_worker_locks(remove_files=True)
    if original is None:
        set_skill_grant_store(None)
    else:
        set_skill_grant_store(original)


class _Proc:
    def __init__(self, *, returncode=None, exit_code=0):
        self.returncode = returncode
        self.exit_code = exit_code
        self.pid = 42
        self.terminated = False
        self.killed = False

    def terminate(self):
        self.terminated = True
        self.returncode = self.exit_code

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        return self.returncode


def _runner(proc) -> JiuwenBoxRunner:
    runner = object.__new__(JiuwenBoxRunner)
    runner._process = proc
    runner._owns_process = True
    runner._stdout_pump_task = None
    runner._stderr_pump_task = None
    runner._spawned_policy_path = None
    runner._spawned_api_token = None
    return runner


def _patch_delete_audit(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    calls: list[dict] = []
    monkeypatch.setattr(
        "jiuwenswarm.server.sandbox.jiuwenbox_runner._audit_delete_sandbox",
        lambda **kwargs: calls.append(kwargs),
    )
    return calls


@pytest.mark.asyncio
async def test_delete_sandbox_success_after_graceful_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_delete_audit(monkeypatch)
    proc = _Proc()
    await _runner(proc)._stop_no_lock(audit_delete=True)
    assert proc.terminated is True
    assert calls == [{"success": True, "message": "jiuwenbox sandboxes deleted"}]


@pytest.mark.asyncio
async def test_delete_sandbox_evt_when_sidecar_already_exited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _patch_delete_audit(monkeypatch)
    proc = _Proc(returncode=1)
    await _runner(proc)._stop_no_lock(audit_delete=True)
    assert proc.terminated is False
    assert calls == [{"success": False, "message": "jiuwenbox sidecar already exited"}]


@pytest.mark.asyncio
async def test_delete_sandbox_skipped_on_maintenance_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ensure_running 复用的默认 _stop_no_lock 不写 delete_sandbox。"""
    calls = _patch_delete_audit(monkeypatch)
    await _runner(_Proc(returncode=1))._stop_no_lock()
    assert calls == []


@pytest.mark.asyncio
async def test_delete_sandbox_sigkill_is_not_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_delete_audit(monkeypatch)

    async def _timeout(awaitable, timeout):
        close = getattr(awaitable, "close", None)
        if close is not None:
            close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(
        "jiuwenswarm.server.sandbox.jiuwenbox_runner.asyncio.wait_for", _timeout,
    )
    proc = _Proc()
    await _runner(proc)._stop_no_lock(audit_delete=True)
    assert proc.killed is True
    assert calls == []


def _skill_rail() -> SkillAuthorizationRail:
    rail = object.__new__(SkillAuthorizationRail)
    return rail


@pytest.mark.asyncio
async def test_skill_check_and_decision_are_evt(monkeypatch: pytest.MonkeyPatch) -> None:
    events = []
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.skill_authorization_rail._audit_skill_authorize",
        lambda event, name: events.append((event, name)),
    )

    async def _parent(self, call):
        events.append(("super",))

    monkeypatch.setattr(CoreSkillAuthorizationRail, "_run_approval_flow", _parent)
    rail = _skill_rail()
    rail._feature_enabled = lambda: True
    generation = get_skill_authorization_generation()
    ask = SimpleNamespace(
        ctx=object(),
        tool_call_id="call-1",
        authorization_generation=generation,
        manifest=SimpleNamespace(skill_name="demo"),
    )
    rail._get_user_input = lambda ctx, tool_call_id: None
    await rail._run_approval_flow(ask)
    rail._get_user_input = lambda ctx, tool_call_id: {"action": "approve"}
    await rail._run_approval_flow(ask)
    assert events == [
        ("skill_authorize_check", "demo"),
        ("super",),
        ("skill_authorize_decision", "demo"),
        ("super",),
    ]


@pytest.mark.asyncio
async def test_skill_without_confirmation_is_not_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    events = []
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.skill_authorization_rail._audit_skill_authorize",
        lambda event, name: events.append((event, name)),
    )

    async def _parent(self, call):
        return None

    monkeypatch.setattr(CoreSkillAuthorizationRail, "_run_approval_flow", _parent)
    rail = _skill_rail()
    rail._feature_enabled = lambda: False
    rail._get_user_input = lambda ctx, tool_call_id: None
    call = SimpleNamespace(
        ctx=object(),
        tool_call_id="call-1",
        authorization_generation=get_skill_authorization_generation(),
        manifest=SimpleNamespace(skill_name="demo"),
    )
    await rail._run_approval_flow(call)
    assert events == []


@pytest.mark.asyncio
async def test_send_file_enterprise_delivery_audits_outcome(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    calls = []
    monkeypatch.setattr(
        "jiuwenswarm.telemetry.audit.audit_claw_log",
        lambda **kwargs: calls.append(kwargs),
    )
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.team.session_live.publish_team_session_file",
        lambda msg: False,
    )
    sent = {"ok": True}

    async def _push(msg):
        if not sent["ok"]:
            raise RuntimeError("push down")
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.send_file_to_user.send_runtime_push",
        _push,
    )
    import jiuwenswarm.agents.harness.common.tools.send_file_to_user as send_mod

    monkeypatch.setattr(send_mod, "_partition_sent_files", lambda sid, paths: (list(paths), []))
    monkeypatch.setattr(send_mod, "_mark_files_sent", lambda sid, paths: None)

    async def _history(*args, **kwargs):
        return None

    monkeypatch.setattr(send_mod, "run_history_io", _history)
    target = tmp_path / "report.txt"
    target.write_text("hello", encoding="utf-8")
    toolkit = object.__new__(SendFileToolkit)
    toolkit._build_files_payload = lambda envelope, *, valid_files, assets_by_path: [
        {"path": valid_files[0]}
    ]
    toolkit._build_push_message = lambda envelope, *, files_payload, target_channels: {
        "session_id": envelope.session_id,
        "metadata": {},
    }
    toolkit._t = lambda message_id, **params: message_id
    envelope = _SendFileRuntimeEnvelope(
        routing_request_id="req-9",
        session_id="session-9",
        channel_id="web",
        user_id="user-9",
        metadata=None,
        project_dir=None,
        team_workspace_root=None,
        require_execution_authorization=False,
        asset_owner=None,
    )
    result = await toolkit._send_file_with_envelope(
        envelope, abs_file_path_list=[str(target)], target_channels=None,
    )
    assert "tools.send_file.sent" in result
    assert calls[-1]["proc"] == "send_file_to_user"
    assert calls[-1]["success"] is True
    assert calls[-1]["uid"] == "user-9"

    calls.clear()
    sent["ok"] = False
    with pytest.raises(RuntimeError, match="push down"):
        await toolkit._send_file_with_envelope(
            envelope, abs_file_path_list=[str(target)], target_channels=None,
        )
    assert calls[-1]["success"] is False
    assert calls[-1]["proc"] == "send_file_to_user"


@pytest.mark.asyncio
async def test_send_file_personal_delivery_is_not_audited(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    calls = []
    monkeypatch.setattr(
        "jiuwenswarm.telemetry.audit.audit_claw_log",
        lambda **kwargs: calls.append(kwargs),
    )
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)

    async def _push(msg):
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.send_file_to_user.send_runtime_push",
        _push,
    )
    import jiuwenswarm.agents.harness.common.tools.send_file_to_user as send_mod

    monkeypatch.setattr(send_mod, "_partition_sent_files", lambda sid, paths: (list(paths), []))
    monkeypatch.setattr(send_mod, "_mark_files_sent", lambda sid, paths: None)

    async def _history(*args, **kwargs):
        return None

    monkeypatch.setattr(send_mod, "run_history_io", _history)
    target = tmp_path / "note.txt"
    target.write_text("hello", encoding="utf-8")
    toolkit = object.__new__(SendFileToolkit)
    toolkit._build_files_payload = lambda envelope, *, valid_files, assets_by_path: [
        {"path": valid_files[0]}
    ]
    toolkit._build_push_message = lambda envelope, *, files_payload, target_channels: {
        "session_id": envelope.session_id,
        "metadata": {},
    }
    toolkit._t = lambda message_id, **params: message_id
    envelope = _SendFileRuntimeEnvelope(
        routing_request_id="req-1",
        session_id="session-1",
        channel_id="web",
        user_id="user-1",
        metadata=None,
        project_dir=None,
        team_workspace_root=None,
        require_execution_authorization=False,
        asset_owner=None,
    )
    await toolkit._send_file_with_envelope(
        envelope, abs_file_path_list=[str(target)], target_channels=None,
    )
    assert calls == []
