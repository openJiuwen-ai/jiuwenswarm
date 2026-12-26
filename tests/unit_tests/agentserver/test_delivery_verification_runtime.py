# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for protected delivery verification and trusted Skill selection."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.server.runtime.agent_adapter import sysop_builder, team_helpers


def _patch_service_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[Path, Path]:
    """Bind service-owned session/workspace dirs to the test tmp tree."""
    from jiuwenswarm.common import utils

    tenant = tmp_path / "tenant"
    sessions = tenant / "agent" / "sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setattr(utils, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(utils, "get_user_workspace_dir", lambda: tenant)
    return tenant, sessions


# ── build_delivery_verification_policy ─────────────────────────────────────


def test_policy_mounts_candidate_and_inputs_read_only_and_scratch_writable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, _sessions = _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    inputs = tmp_path / "inputs"
    skills = tmp_path / "skills"
    project = tmp_path / "project"
    scratch = tmp_path / "scratch"
    for path in (candidate, inputs, skills, project):
        path.mkdir()

    policy, upload_list = sysop_builder.build_delivery_verification_policy(
        candidate_dir=candidate,
        scratch_dir=scratch,
        inputs_dir=inputs,
        project_dir=project,
        extra_read_only_paths=[skills],
        shared_dir=tenant,
    )

    assert upload_list == []
    fs = policy["filesystem_policy"]
    mounts = fs["bind_mounts"]
    modes = {mount["host_path"]: mount["mode"] for mount in mounts}

    assert modes[str(candidate.resolve())] == "ro"
    assert modes[str(inputs.resolve())] == "ro"
    assert modes[str(skills.resolve())] == "ro"
    assert modes[str(scratch.resolve())] == "rw"

    # scratch is the only writable mount, and project/shared are not mounted.
    rw_mounts = [mount for mount in mounts if mount["mode"] == "rw"]
    assert rw_mounts == [
        {
            "host_path": str(scratch.resolve()),
            "sandbox_path": str(scratch.resolve()),
            "mode": "rw",
        }
    ]
    assert str(project.resolve()) not in modes
    assert str(tenant.resolve()) not in modes
    assert fs["read_only"] == [
        str(candidate.resolve()),
        str(inputs.resolve()),
        str(skills.resolve()),
    ]
    assert fs["read_write"] == [str(scratch.resolve())]


def test_policy_creates_missing_scratch_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    scratch = tmp_path / "nested" / "scratch"

    sysop_builder.build_delivery_verification_policy(
        candidate_dir=candidate, scratch_dir=scratch
    )

    assert scratch.is_dir()


@pytest.mark.parametrize("relation", ["equal", "child", "parent"])
def test_scratch_cannot_overlap_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relation: str
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    container = tmp_path / "container"
    container.mkdir()
    candidate = container / "candidate"
    candidate.mkdir()
    if relation == "equal":
        scratch = candidate
    elif relation == "child":
        scratch = candidate / "scratch"
    else:
        scratch = container

    with pytest.raises(ValueError, match="scratch_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate, scratch_dir=scratch
        )


def test_scratch_cannot_overlap_inputs_or_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    project = tmp_path / "project"
    project.mkdir()

    with pytest.raises(ValueError, match="inputs_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate, scratch_dir=inputs / "scratch", inputs_dir=inputs
        )
    with pytest.raises(ValueError, match="project_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate, scratch_dir=project, project_dir=project
        )


def test_scratch_cannot_overlap_extra_read_only_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    skills = tmp_path / "skills"
    skills.mkdir()

    with pytest.raises(ValueError, match="extra_read_only_paths"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate,
            scratch_dir=skills / "scratch",
            extra_read_only_paths=[skills],
        )


def test_scratch_cannot_alias_inputs_via_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    alias = tmp_path / "inputs-alias"
    try:
        alias.symlink_to(inputs, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation requires privilege on this platform")

    with pytest.raises(ValueError, match="inputs_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate,
            scratch_dir=alias,
            inputs_dir=inputs,
        )


def test_policy_deduplicates_canonical_read_only_mounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    scratch = tmp_path / "scratch"

    policy, _ = sysop_builder.build_delivery_verification_policy(
        candidate_dir=candidate,
        scratch_dir=scratch,
        inputs_dir=candidate,
        extra_read_only_paths=[candidate],
    )

    fs = policy["filesystem_policy"]
    candidate_path = str(candidate.resolve())
    ro_mounts = [
        mount
        for mount in fs["bind_mounts"]
        if mount["host_path"] == candidate_path
    ]
    assert ro_mounts == [
        {"host_path": candidate_path, "sandbox_path": candidate_path, "mode": "ro"}
    ]
    assert fs["read_only"].count(candidate_path) == 1


def test_scratch_cannot_alias_candidate_or_project_via_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(candidate, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation requires privilege on this platform")

    with pytest.raises(ValueError, match="scratch_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate, scratch_dir=alias
        )

    project_alias = tmp_path / "project-alias"
    project_alias.symlink_to(project, target_is_directory=True)
    with pytest.raises(ValueError, match="project_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate,
            scratch_dir=project_alias,
            project_dir=project,
        )


def test_scratch_cannot_touch_service_owned_session_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, sessions = _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()

    with pytest.raises(ValueError, match="service-owned session state"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate,
            scratch_dir=sessions,
            shared_dir=tenant,
        )
    with pytest.raises(ValueError, match="service-owned session state"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate,
            scratch_dir=sessions / "scratch",
            shared_dir=tenant,
        )


def test_scratch_cannot_overlap_shared_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, _sessions = _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    shared_sub = tenant / "sub"
    shared_sub.mkdir()

    with pytest.raises(ValueError, match="shared_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate,
            scratch_dir=shared_sub,
            shared_dir=tenant,
        )

    alias = tmp_path / "shared-sub-alias"
    try:
        alias.symlink_to(shared_sub, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation requires privilege on this platform")
    with pytest.raises(ValueError, match="shared_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate,
            scratch_dir=alias,
            shared_dir=tenant,
        )

    # Aliasing the shared root itself must be rejected too (it overlaps the
    # service-owned session state nested under it).
    with pytest.raises(ValueError):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate,
            scratch_dir=tenant,
            shared_dir=tenant,
        )


def test_candidate_cannot_overlap_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    scratch = tmp_path / "scratch"

    with pytest.raises(ValueError, match="candidate_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=project, scratch_dir=scratch, project_dir=project
        )
    with pytest.raises(ValueError, match="candidate_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=project / "candidate",
            scratch_dir=scratch,
            project_dir=project,
        )


def test_candidate_symlink_cannot_alias_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    alias = tmp_path / "candidate-alias"
    try:
        alias.symlink_to(project, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation requires privilege on this platform")

    with pytest.raises(ValueError, match="candidate_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=alias,
            scratch_dir=tmp_path / "scratch",
            project_dir=project,
        )


def test_missing_candidate_and_inputs_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="candidate_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=tmp_path / "missing", scratch_dir=tmp_path / "scratch"
        )
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    with pytest.raises(ValueError, match="inputs_dir"):
        sysop_builder.build_delivery_verification_policy(
            candidate_dir=candidate,
            scratch_dir=tmp_path / "scratch",
            inputs_dir=tmp_path / "missing-inputs",
        )


# ── create_delivery_verification_sysop_card ────────────────────────────────


def test_card_jiuwenbox_policy_is_read_only_candidate_and_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, _sessions = _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    inputs = tmp_path / "inputs"
    project = tmp_path / "project"
    scratch = tmp_path / "scratch"
    for path in (candidate, inputs, project):
        path.mkdir()

    card = sysop_builder.create_delivery_verification_sysop_card(
        "http://sandbox:8090",
        "jiuwenbox",
        candidate_dir=candidate,
        scratch_dir=scratch,
        inputs_dir=inputs,
        project_dir=project,
        shared_dir=tenant,
        excluded_commands=["rm"],
        idle_ttl_seconds=30,
    )

    assert card is not None
    launcher = card.gateway_config.launcher_config
    extra = launcher.extra_params
    fs = extra["policy"]["filesystem_policy"]
    modes = {mount["host_path"]: mount["mode"] for mount in fs["bind_mounts"]}
    assert modes[str(candidate.resolve())] == "ro"
    assert modes[str(inputs.resolve())] == "ro"
    assert modes[str(scratch.resolve())] == "rw"
    assert [m for m in fs["bind_mounts"] if m["mode"] == "rw"] == [
        {
            "host_path": str(scratch.resolve()),
            "sandbox_path": str(scratch.resolve()),
            "mode": "rw",
        }
    ]
    assert str(project.resolve()) not in modes
    assert str(tenant.resolve()) not in modes
    assert extra["excluded_commands"] == ["rm"]
    assert extra["fallback_on_failure"] is False
    assert card.gateway_config.isolation.custom_id.startswith("delivery_verify_")


def test_card_yuanrong_marks_only_scratch_writable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, _sessions = _patch_service_state(monkeypatch, tmp_path)
    monkeypatch.setattr(
        sysop_builder,
        "get_sandbox_endpoint",
        lambda: {"executor": "docker", "image": "test-image", "workdir": "/ignored"},
    )
    candidate = tmp_path / "candidate"
    inputs = tmp_path / "inputs"
    project = tmp_path / "project"
    scratch = tmp_path / "scratch"
    for path in (candidate, inputs, project):
        path.mkdir()

    card = sysop_builder.create_delivery_verification_sysop_card(
        "http://sandbox:8090",
        "yuanrong",
        candidate_dir=candidate,
        scratch_dir=scratch,
        inputs_dir=inputs,
        project_dir=project,
        shared_dir=tenant,
    )

    assert card is not None
    extra = card.gateway_config.launcher_config.extra_params
    mounts = extra["mounts"]
    read_only = {
        mount["source"] for mount in mounts if mount["readonly"] is True
    }
    writable = [mount for mount in mounts if mount["readonly"] is False]
    assert read_only == {str(candidate.resolve()), str(inputs.resolve())}
    assert writable == [
        {
            "source": str(scratch.resolve()),
            "target": str(scratch.resolve()),
            "readonly": False,
        }
    ]
    assert extra["workdir"] == str(scratch.resolve())
    assert extra["image"] == "test-image"
    assert str(project.resolve()) not in read_only
    assert str(tenant.resolve()) not in read_only


def test_card_yuanrong_mounts_extra_paths_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, _sessions = _patch_service_state(monkeypatch, tmp_path)
    monkeypatch.setattr(
        sysop_builder, "get_sandbox_endpoint", lambda: {"executor": "docker"}
    )
    candidate = tmp_path / "candidate"
    inputs = tmp_path / "inputs"
    skills = tmp_path / "skills"
    scratch = tmp_path / "scratch"
    for path in (candidate, inputs, skills):
        path.mkdir()

    card = sysop_builder.create_delivery_verification_sysop_card(
        "http://sandbox:8090",
        "yuanrong",
        candidate_dir=candidate,
        scratch_dir=scratch,
        inputs_dir=inputs,
        extra_read_only_paths=[skills],
        shared_dir=tenant,
    )

    assert card is not None
    mounts = card.gateway_config.launcher_config.extra_params["mounts"]
    read_only = {mount["source"] for mount in mounts if mount["readonly"] is True}
    assert read_only == {
        str(candidate.resolve()),
        str(inputs.resolve()),
        str(skills.resolve()),
    }


def test_card_yuanrong_propagates_alias_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    monkeypatch.setattr(
        sysop_builder, "get_sandbox_endpoint", lambda: {"executor": "docker"}
    )
    candidate = tmp_path / "candidate"
    candidate.mkdir()

    with pytest.raises(ValueError, match="scratch_dir"):
        sysop_builder.create_delivery_verification_sysop_card(
            "http://sandbox:8090",
            "yuanrong",
            candidate_dir=candidate,
            scratch_dir=candidate,
        )


def test_card_propagates_alias_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()

    with pytest.raises(ValueError, match="scratch_dir"):
        sysop_builder.create_delivery_verification_sysop_card(
            "http://sandbox:8090",
            "jiuwenbox",
            candidate_dir=candidate,
            scratch_dir=candidate,
        )


def test_card_plugin_launcher_cannot_inject_mounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    project = tmp_path / "project"
    scratch = tmp_path / "scratch"
    for path in (candidate, project):
        path.mkdir()

    card = sysop_builder.create_delivery_verification_sysop_card(
        "http://sandbox:8090",
        "jiuwenbox",
        candidate_dir=candidate,
        scratch_dir=scratch,
        project_dir=project,
        launcher_type="demo_launcher",
        launcher_params={"mounts": [{"source": str(project), "readonly": False}]},
    )

    assert card is not None
    extra = card.gateway_config.launcher_config.extra_params
    assert "mounts" not in extra
    fs = extra["policy"]["filesystem_policy"]
    modes = {mount["host_path"]: mount["mode"] for mount in fs["bind_mounts"]}
    assert modes[str(scratch.resolve())] == "rw"
    assert str(project.resolve()) not in modes


@pytest.mark.parametrize("launcher_type", [None, "pre_deploy", "demo_launcher"])
def test_card_forces_fallback_off_for_every_carrier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, launcher_type: str | None
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    scratch = tmp_path / "scratch"

    card = sysop_builder.create_delivery_verification_sysop_card(
        "http://sandbox:8090",
        "jiuwenbox",
        candidate_dir=candidate,
        scratch_dir=scratch,
        fallback_on_failure=True,
        launcher_type=launcher_type,
        launcher_params={"sandbox_workspace": "/remote"} if launcher_type else None,
    )

    assert card is not None
    extra = card.gateway_config.launcher_config.extra_params
    assert extra["fallback_on_failure"] is False


def test_card_plugin_launcher_strips_workspace_and_policy_params(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    project = tmp_path / "project"
    scratch = tmp_path / "scratch"
    for path in (candidate, project):
        path.mkdir()
    project_path = str(project.resolve())

    card = sysop_builder.create_delivery_verification_sysop_card(
        "http://sandbox:8090",
        "jiuwenbox",
        candidate_dir=candidate,
        scratch_dir=scratch,
        project_dir=project,
        launcher_type="demo_launcher",
        launcher_params={
            "mounts": [{"source": project_path, "readonly": False}],
            "bind_mounts": [{"host_path": project_path, "mode": "rw"}],
            "volumes": [f"{project_path}:{project_path}"],
            "sandbox_workspace": project_path,
            "host_workspace": project_path,
            "read_write": [project_path],
            "filesystem_policy": {"read_write": [project_path]},
            "policy": {"filesystem_policy": {"read_write": [project_path]}},
            "keep_me": "plugin-owned",
        },
    )

    assert card is not None
    extra = card.gateway_config.launcher_config.extra_params
    for key in (
        "mounts",
        "bind_mounts",
        "volumes",
        "sandbox_workspace",
        "host_workspace",
        "read_write",
        "filesystem_policy",
    ):
        assert key not in extra
    # The framework policy wins; the injected one is not merged in.
    assert extra["policy"] != {"filesystem_policy": {"read_write": [project_path]}}
    fs = extra["policy"]["filesystem_policy"]
    modes = {mount["host_path"]: mount["mode"] for mount in fs["bind_mounts"]}
    assert modes == {str(candidate.resolve()): "ro", str(scratch.resolve()): "rw"}
    assert project_path not in modes
    assert extra["keep_me"] == "plugin-owned"


# ── trusted explicit Skill selection ───────────────────────────────────────


def test_normalize_explicit_skills_drops_invalid_names() -> None:
    assert team_helpers.normalize_explicit_skills(
        ["deliberative-delivery", "bad name", "../escape", 3, "deliberative-delivery"]
    ) == ("deliberative-delivery",)
    assert team_helpers.normalize_explicit_skills("") == ()
    assert team_helpers.normalize_explicit_skills(None) == ()
    assert team_helpers.normalize_explicit_skills({"not": "a list"}) == ()


def test_resolve_explicit_skills_rejects_wire_params_and_adapter_inputs() -> None:
    request = SimpleNamespace(
        metadata={"explicit_skills": ["deliberative-delivery", "bad name"]},
        params={"explicit_skills": ["other-skill"]},
    )
    assert team_helpers.resolve_explicit_skills(request) == ("deliberative-delivery",)

    request = SimpleNamespace(
        metadata={"explicit_skills": []},
        params={"explicit_skills": ["deliberative-delivery"]},
    )
    assert team_helpers.resolve_explicit_skills(request) == ()

    request = SimpleNamespace(metadata=None, params=None)
    assert team_helpers.resolve_explicit_skills(
        request, {"explicit_skills": ["deliberative-delivery"]}
    ) == ()
    assert team_helpers.resolve_explicit_skills(request) == ()


class _ConsumeManager:
    def __init__(self) -> None:
        self.controllers: dict[str, Any] = {}

    def get_background_task_controller(self, session_id: str):
        return self.controllers.setdefault(session_id, _new_controller())

    @staticmethod
    def owns_stream_task(session_id: str, task: Any) -> bool:
        return True

    @staticmethod
    def get_session_runtime_epoch(session_id: str) -> int:
        return 0

    @staticmethod
    def reset_seen_team_events(session_id: str) -> None:
        return None

    @staticmethod
    def reset_round_complete(session_id: str) -> None:
        return None

    @staticmethod
    def reset_workflow_completed(session_id: str) -> None:
        return None

    @staticmethod
    def claim_round_complete(session_id: str) -> bool:
        return False

    @staticmethod
    def get_monitor_handler(session_id: str):
        return None

    @staticmethod
    def clear_pending_runtime(session_id: str) -> None:
        return None

    @staticmethod
    def clear_active_runtime(session_id: str) -> None:
        return None

    @staticmethod
    def pop_stream_task(session_id: str) -> None:
        return None

    @staticmethod
    def clear_session_initialized(session_id: str) -> None:
        return None


def _new_controller():
    from openjiuwen.agent_teams.runtime.background_task_controller import (
        BackgroundTaskController,
    )

    return BackgroundTaskController()


async def _run_consume(
    monkeypatch: pytest.MonkeyPatch, query: str, **kwargs: Any
) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    async def _fake_stream(**stream_kwargs: Any):
        captured.update(stream_kwargs)
        if False:  # pragma: no cover - keeps this an async generator
            yield None

    manager = _ConsumeManager()
    monkeypatch.setattr(team_helpers, "_run_agent_team_streaming", _fake_stream)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(team_helpers, "_broadcast_event", lambda *args, **kwargs: None)

    await team_helpers._consume_stream_with_query(
        None,
        "sess-delivery",
        SimpleNamespace(team_name="demo-team"),
        query,
        round_id=1,
        **kwargs,
    )
    return captured


@pytest.mark.anyio
async def test_consume_stream_default_inputs_are_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = await _run_consume(monkeypatch, "hello")

    assert captured["inputs"] == {"query": "hello"}
    assert "explicit_skills" not in captured["inputs"]


@pytest.mark.anyio
async def test_consume_stream_forwards_explicit_skills_only_when_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = await _run_consume(
        monkeypatch,
        "hello",
        explicit_skills=("deliberative-delivery",),
    )
    assert captured["inputs"] == {
        "query": "hello",
        "explicit_skills": ["deliberative-delivery"],
    }

    captured = await _run_consume(monkeypatch, "hello", explicit_skills=())
    assert captured["inputs"] == {"query": "hello"}

    captured = await _run_consume(monkeypatch, "hello", explicit_skills=("bad name",))
    assert captured["inputs"] == {"query": "hello"}


class _StartRoundManager:
    def __init__(self) -> None:
        self.registered: list[asyncio.Task] = []

    async def prepare_runtime_activation(self, session_id: str, team_name: str) -> None:
        return None

    def add_waiter(self, session_id: str, request_id: str, queue: asyncio.Queue) -> None:
        return None

    def register_stream_task(self, session_id: str, task: asyncio.Task) -> None:
        self.registered.append(task)


@pytest.mark.anyio
async def test_start_team_stream_round_forwards_explicit_skills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import jiuwenswarm.agents.harness.team.team_manager as team_manager_module

    captured: dict[str, Any] = {}

    async def _fake_consume(*args: Any, **kwargs: Any) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume)
    monkeypatch.setattr(
        team_manager_module, "sync_team_observability", lambda: None
    )
    monkeypatch.setattr(
        team_helpers, "increment_session_round_count", lambda session_id: 7
    )

    manager = _StartRoundManager()
    await team_helpers._start_team_stream_round(
        channel_id=None,
        session_id="sess-delivery",
        request_id="rid-1",
        team_manager=manager,
        team_name="demo-team",
        team_spec=SimpleNamespace(team_name="demo-team"),
        query="hello",
        explicit_skills=["deliberative-delivery"],
    )
    await asyncio.gather(*manager.registered)

    assert captured["explicit_skills"] == ["deliberative-delivery"]
    assert captured["round_id"] == 7


@pytest.mark.anyio
async def test_start_team_stream_round_omits_explicit_skills_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import jiuwenswarm.agents.harness.team.team_manager as team_manager_module

    captured: dict[str, Any] = {}

    async def _fake_consume(*args: Any, **kwargs: Any) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(team_helpers, "_consume_stream_with_query", _fake_consume)
    monkeypatch.setattr(
        team_manager_module, "sync_team_observability", lambda: None
    )
    monkeypatch.setattr(
        team_helpers, "increment_session_round_count", lambda session_id: 8
    )

    manager = _StartRoundManager()
    await team_helpers._start_team_stream_round(
        channel_id=None,
        session_id="sess-delivery",
        request_id="rid-2",
        team_manager=manager,
        team_name="demo-team",
        team_spec=SimpleNamespace(team_name="demo-team"),
        query="hello",
    )
    await asyncio.gather(*manager.registered)

    assert "explicit_skills" not in captured


# ── delivery result transport ──────────────────────────────────────────────


def test_format_delivery_result_partial_preserved() -> None:
    event = team_helpers.format_delivery_result(
        {
            "outcome": "partial_preserved",
            "safe_candidate_path": "/safe/candidate",
            "missing_items": ["report.html"],
            "failed_checks": ["browser smoke test"],
        },
        session_id="sess-1",
        request_id="rid-1",
    )

    assert event["event_type"] == team_helpers.DELIVERY_RESULT_EVENT_TYPE
    assert event["session_id"] == "sess-1"
    assert event["rid"] == "rid-1"
    delivery = event["delivery"]
    assert delivery["outcome"] == "partial_preserved"
    assert delivery["safe_candidate_path"] == "/safe/candidate"
    assert delivery["missing_items"] == ["report.html"]
    assert delivery["failed_checks"] == ["browser smoke test"]
    assert "missing=report.html" in delivery["summary"]
    assert "failed_checks=browser smoke test" in delivery["summary"]


def test_format_delivery_result_accepts_object_and_rejects_unknown_outcome() -> None:
    result = SimpleNamespace(
        outcome="published",
        safe_candidate_path=None,
        missing_items=None,
        failed_checks=[],
    )
    event = team_helpers.format_delivery_result(result)
    assert event["delivery"]["outcome"] == "published"
    assert event["delivery"]["missing_items"] == []

    with pytest.raises(ValueError, match="invalid delivery outcome"):
        team_helpers.format_delivery_result({"outcome": "success"})


def test_format_delivery_result_accepts_agent_core_outcome_shape() -> None:
    outcome = SimpleNamespace(
        status="partial_preserved",
        preserved_path="/delivery/task/preserved/v1",
        published_paths=[],
        missing_required=["report.html"],
        blocking_reasons=["missing required paths: report.html"],
        detail="delivery review round ceiling reached",
    )

    delivery = team_helpers.format_delivery_result(outcome)["delivery"]

    assert delivery["outcome"] == "partial_preserved"
    assert delivery["safe_candidate_path"] == "/delivery/task/preserved/v1"
    assert delivery["published_paths"] == []
    assert delivery["missing_items"] == ["report.html"]
    assert "missing required paths: report.html" in delivery["failed_checks"]
    assert delivery["detail"] == "delivery review round ceiling reached"


def test_format_delivery_result_keeps_published_paths() -> None:
    event = team_helpers.format_delivery_result(
        {
            "outcome": "published",
            "published_paths": ["/out/report.html", "/out/data.csv"],
            "detail": "candidate published after verified acceptance checks",
        }
    )

    delivery = event["delivery"]
    assert delivery["outcome"] == "published"
    assert delivery["safe_candidate_path"] is None
    assert delivery["published_paths"] == ["/out/report.html", "/out/data.csv"]
    assert delivery["detail"] == "candidate published after verified acceptance checks"


def test_build_delivery_result_chunk_uses_existing_team_carrier() -> None:
    chunk = team_helpers.build_delivery_result_chunk(
        {"outcome": "rejected_unsafe", "safe_candidate_path": "/quarantine/v1"},
        request_id="rid-2",
        channel_id="web",
        session_id="sess-2",
    )

    assert chunk.request_id == "rid-2"
    assert chunk.channel_id == "web"
    assert chunk.is_complete is False
    assert chunk.payload["event_type"] == "team.delivery_result"
    assert chunk.payload["delivery"]["outcome"] == "rejected_unsafe"


# ── agent-core delivery event parsing ─────────────────────────────────────


@pytest.mark.parametrize(
    ("outcome", "record"),
    [
        (
            "published",
            {
                "status": "published",
                "published_paths": ["/publish/report.html"],
                "detail": "candidate published after verified acceptance checks",
            },
        ),
        (
            "partial_preserved",
            {
                "status": "partial_preserved",
                "preserved_path": "/delivery/task/preserved/round-2",
                "missing_required": ["report.html"],
                "blocking_reasons": ["missing required paths: report.html"],
                "detail": "review round ceiling reached",
            },
        ),
        (
            "unverified_preserved",
            {
                "status": "unverified_preserved",
                "preserved_path": "/delivery/task/preserved/unverified",
                "blocking_reasons": ["acceptance checks did not run"],
            },
        ),
        (
            "rejected_unsafe",
            {
                "status": "rejected_unsafe",
                "preserved_path": "/delivery/task/quarantine/v1",
                "blocking_reasons": ["write outside output root"],
            },
        ),
    ],
)
def test_parse_team_stream_chunk_normalizes_agent_core_delivery_result(
    outcome: str, record: dict[str, Any]
) -> None:
    chunk = SimpleNamespace(
        type="message",
        payload={"type": team_helpers.DELIVERY_RESULT_EVENT_TYPE, **record},
        role="teammate",
    )

    parsed = team_helpers._parse_team_stream_chunk(chunk)

    assert parsed == team_helpers.format_delivery_result(record)
    assert parsed["event_type"] == team_helpers.DELIVERY_RESULT_EVENT_TYPE
    delivery = parsed["delivery"]
    assert delivery["outcome"] == outcome
    assert set(delivery) == {
        "outcome",
        "safe_candidate_path",
        "published_paths",
        "missing_items",
        "failed_checks",
        "detail",
        "summary",
    }


def test_parse_team_stream_chunk_normalizes_delivery_outcome_object() -> None:
    outcome = SimpleNamespace(
        status="published",
        preserved_path=None,
        published_paths=["/publish/a.html", "/publish/b.csv"],
        missing_required=[],
        blocking_reasons=[],
        detail="published",
    )

    parsed = team_helpers._parse_team_stream_chunk(outcome)

    assert parsed is not None
    assert parsed["delivery"]["outcome"] == "published"
    assert parsed["delivery"]["published_paths"] == [
        "/publish/a.html",
        "/publish/b.csv",
    ]


def test_parse_team_stream_chunk_does_not_misclassify_ordinary_chunks() -> None:
    chunk = SimpleNamespace(type="llm_output", payload={"content": "hello"}, role="leader")

    parsed = team_helpers._parse_team_stream_chunk(chunk)

    assert parsed == {"event_type": "chat.delta", "content": "hello"}


def test_build_logical_targets_routes_delivery_result_to_godview() -> None:
    event = team_helpers.format_delivery_result({"outcome": "published"})
    # Even a mis-tagged teammate delivery result stays on the team-level
    # godview fan-out instead of being diverted to a single member.
    event["role"] = "teammate"
    event["member_name"] = "writer"

    assert team_helpers._build_logical_targets(event) == [{"intent": "godview"}]


# ── _consume_stream_with_query end-to-end delivery event flow ─────────────


class _ConsumeStreamManager:
    """Minimal TeamManager surface required by ``_consume_stream_with_query``."""

    def __init__(self) -> None:
        self._seen_team_events = False
        self._controllers: dict[str, Any] = {}

    def get_background_task_controller(self, session_id: str) -> Any:
        from openjiuwen.agent_teams.runtime.background_task_controller import (
            BackgroundTaskController,
        )

        return self._controllers.setdefault(session_id, BackgroundTaskController())

    @staticmethod
    def owns_stream_task(session_id: str, task: asyncio.Task | None) -> bool:
        return True

    def reset_seen_team_events(self, session_id: str) -> None:
        self._seen_team_events = False

    def mark_seen_team_events(self, session_id: str) -> None:
        self._seen_team_events = True

    def has_seen_team_events(self, session_id: str) -> bool:
        return self._seen_team_events

    @staticmethod
    def reset_round_complete(session_id: str) -> None:
        pass

    @staticmethod
    def reset_workflow_completed(session_id: str) -> None:
        pass

    @staticmethod
    def claim_round_complete(session_id: str) -> bool:
        return False

    @staticmethod
    def get_monitor_handler(session_id: str) -> None:
        return None

    @staticmethod
    def clear_pending_runtime(session_id: str) -> None:
        pass

    @staticmethod
    def clear_active_runtime(session_id: str) -> None:
        pass

    @staticmethod
    def pop_stream_task(session_id: str) -> None:
        pass

    @staticmethod
    def clear_session_initialized(session_id: str) -> None:
        pass


def _teammate_delta(content: str) -> SimpleNamespace:
    return SimpleNamespace(
        type="llm_output",
        payload={"content": content},
        role="teammate",
        source_member="writer",
    )


def _delivery_result_chunk(result: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        type="message",
        payload={"type": team_helpers.DELIVERY_RESULT_EVENT_TYPE, **result},
        role="teammate",
        source_member="writer",
    )


async def _run_consume_stream(
    monkeypatch: pytest.MonkeyPatch,
    *,
    chunks: list[Any],
    session_id: str,
    hide_teammates: bool,
) -> list[dict[str, Any]]:
    broadcasted: list[dict[str, Any]] = []
    manager = _ConsumeStreamManager()

    async def _fake_stream(**kwargs: Any):
        for chunk in chunks:
            yield chunk

    async def _noop(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(team_helpers, "_run_agent_team_streaming", _fake_stream)
    monkeypatch.setattr(team_helpers, "_await_runner_pool_release", _noop)
    monkeypatch.setattr(team_helpers, "get_team_manager", lambda channel_id: manager)
    monkeypatch.setattr(
        team_helpers,
        "_broadcast_event",
        lambda channel_id, sid, event: broadcasted.append(dict(event)),
    )
    if hide_teammates:
        monkeypatch.setenv(team_helpers._HIDE_TEAMMATE_ENV_KEY, "true")
    else:
        monkeypatch.delenv(team_helpers._HIDE_TEAMMATE_ENV_KEY, raising=False)

    await team_helpers._consume_stream_with_query(
        "web",
        session_id,
        SimpleNamespace(team_name="demo-team"),
        "hello",
        round_id=7,
    )
    return broadcasted


@pytest.mark.anyio
async def test_consume_stream_broadcasts_delivery_result_when_teammates_hidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delivery = {
        "status": "partial_preserved",
        "preserved_path": "/delivery/task/preserved/round-2",
        "published_paths": ["/publish/report.html"],
        "missing_required": ["appendix.csv"],
        "blocking_reasons": ["missing required paths: appendix.csv"],
        "detail": "review round ceiling reached",
    }

    broadcasted = await _run_consume_stream(
        monkeypatch,
        chunks=[_teammate_delta("draft"), _delivery_result_chunk(delivery)],
        session_id="sess-delivery-stream",
        hide_teammates=True,
    )

    event_types = [event["event_type"] for event in broadcasted]
    # The teammate draft is hidden, but the team-level delivery result is not.
    assert "chat.delta" not in event_types
    assert event_types.count(team_helpers.DELIVERY_RESULT_EVENT_TYPE) == 1

    delivered = next(
        event
        for event in broadcasted
        if event["event_type"] == team_helpers.DELIVERY_RESULT_EVENT_TYPE
    )
    assert delivered["session_id"] == "sess-delivery-stream"
    assert delivered["rid"] == 7
    assert delivered["delivery"]["outcome"] == "partial_preserved"
    assert delivered["delivery"]["safe_candidate_path"] == (
        "/delivery/task/preserved/round-2"
    )
    assert delivered["delivery"]["published_paths"] == ["/publish/report.html"]
    assert delivered["delivery"]["missing_items"] == ["appendix.csv"]


@pytest.mark.anyio
async def test_consume_stream_default_chain_has_no_extra_events_without_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    baseline = await _run_consume_stream(
        monkeypatch,
        chunks=[_teammate_delta("draft")],
        session_id="sess-baseline",
        hide_teammates=False,
    )
    with_delivery = await _run_consume_stream(
        monkeypatch,
        chunks=[
            _teammate_delta("draft"),
            _delivery_result_chunk({"status": "published", "published_paths": ["/publish/a"]}),
        ],
        session_id="sess-baseline",
        hide_teammates=False,
    )

    baseline_types = [event["event_type"] for event in baseline]
    delivery_types = [event["event_type"] for event in with_delivery]
    assert baseline_types == ["chat.processing_status", "chat.delta", "team.completed"]
    # Ordinary chunks are byte-for-byte unchanged; exactly one extra team-level
    # event is added for the delivery result and nothing else changes.
    assert delivery_types == [
        "chat.processing_status",
        "chat.delta",
        team_helpers.DELIVERY_RESULT_EVENT_TYPE,
        "team.completed",
    ]
    assert with_delivery[:-2] + [with_delivery[-1]] == baseline


# ── make_delivery_verification_sysop_factory ──────────────────────────────


def test_make_delivery_verification_sysop_factory_is_side_effect_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    calls: list[dict[str, Any]] = []

    def _fail_if_called(*args: Any, **kwargs: Any) -> None:
        calls.append(kwargs)
        raise AssertionError("factory construction must not create a sandbox")

    monkeypatch.setattr(
        sysop_builder, "create_delivery_verification_sysop_card", _fail_if_called
    )

    factory = sysop_builder.make_delivery_verification_sysop_factory(
        sandbox_url="http://sandbox:8090",
        sandbox_type="jiuwenbox",
        project_dir=tmp_path / "project",
        shared_dir=tmp_path / "shared",
    )

    assert callable(factory)
    assert calls == []
    # Constructing the factory creates neither the scratch directory nor the
    # candidate/inputs it will later be handed.
    assert not (tmp_path / "scratch").exists()
    assert not (tmp_path / "candidate").exists()


def test_make_delivery_verification_sysop_factory_delegates_read_only_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tenant, _sessions = _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    inputs = tmp_path / "inputs"
    project = tmp_path / "project"
    shared = tmp_path / "shared"
    scratch = tmp_path / "scratch"
    for path in (candidate, inputs, project, shared):
        path.mkdir()

    captured: dict[str, Any] = {}
    real_create = sysop_builder.create_delivery_verification_sysop_card

    def _spy(*args: Any, **kwargs: Any) -> Any:
        captured.update(kwargs)
        return real_create(*args, **kwargs)

    monkeypatch.setattr(sysop_builder, "create_delivery_verification_sysop_card", _spy)

    factory = sysop_builder.make_delivery_verification_sysop_factory(
        sandbox_url="http://sandbox:8090",
        sandbox_type="jiuwenbox",
        project_dir=project,
        shared_dir=shared,
        excluded_commands=["rm"],
        idle_ttl_seconds=30,
    )

    card = factory(candidate_dir=candidate, scratch_dir=scratch, inputs_dir=inputs)

    assert card is not None
    assert captured["project_dir"] == project
    assert captured["shared_dir"] == shared
    assert captured["excluded_commands"] == ["rm"]
    assert captured["fallback_on_failure"] is False

    fs = card.gateway_config.launcher_config.extra_params["policy"]["filesystem_policy"]
    modes = {mount["host_path"]: mount["mode"] for mount in fs["bind_mounts"]}
    assert modes[str(candidate.resolve())] == "ro"
    assert modes[str(inputs.resolve())] == "ro"
    assert modes[str(scratch.resolve())] == "rw"
    assert [m for m in fs["bind_mounts"] if m["mode"] == "rw"] == [
        {
            "host_path": str(scratch.resolve()),
            "sandbox_path": str(scratch.resolve()),
            "mode": "rw",
        }
    ]
    assert str(project.resolve()) not in modes
    assert str(shared.resolve()) not in modes
    assert card.gateway_config.launcher_config.extra_params["fallback_on_failure"] is False


@pytest.mark.parametrize("bound", ["project_dir", "shared_dir"])
def test_make_delivery_verification_sysop_factory_rejects_scratch_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bound: str
) -> None:
    _patch_service_state(monkeypatch, tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    bound_dir = tmp_path / bound
    bound_dir.mkdir()

    factory = sysop_builder.make_delivery_verification_sysop_factory(
        sandbox_url="http://sandbox:8090",
        sandbox_type="jiuwenbox",
        **{bound: bound_dir},
    )

    with pytest.raises(ValueError, match="scratch_dir"):
        factory(candidate_dir=candidate, scratch_dir=bound_dir / "scratch")
    with pytest.raises(ValueError, match="scratch_dir"):
        factory(candidate_dir=candidate, scratch_dir=bound_dir)


def test_team_delivery_factory_uses_trusted_project_as_read_only_input(monkeypatch):
    monkeypatch.setattr(sysop_builder, "get_sandbox_runtime", lambda: {"enabled": True})
    monkeypatch.setattr(sysop_builder, "get_sandbox_endpoint", lambda: {
        "url": "http://sandbox.test", "type": "yuanrong",
    })
    from unittest.mock import Mock

    build = Mock()
    monkeypatch.setattr(sysop_builder, "create_delivery_verification_sysop_card", build)
    assert sysop_builder.delivery_verification_card_for_team(
        candidate_dir="/isolated/candidate", scratch_dir="/isolated/scratch",
        project_dir="/project", extra_read_only_paths=["/skill"],
    ) is build.return_value
    assert build.call_args.kwargs["inputs_dir"] is None
    assert build.call_args.kwargs["project_dir"] == "/project"
    assert build.call_args.kwargs["fallback_on_failure"] is False
    assert build.call_args.kwargs["extra_read_only_paths"] == ["/skill"]


def test_review_mount_change_rotates_only_verification_sandbox(tmp_path, monkeypatch):
    _patch_service_state(monkeypatch, tmp_path)
    candidate, scratch, inputs, v1, v2, skill = [
        tmp_path / name for name in ("candidate", "scratch", "inputs", "v1", "v2", "skill")
    ]
    for path in (candidate, inputs, v1, v2, skill):
        path.mkdir()

    def identity(extra, root=inputs):
        card = sysop_builder.create_delivery_verification_sysop_card(
            "http://localhost:12345", "jiuwenbox", candidate_dir=candidate,
            scratch_dir=scratch, inputs_dir=root, extra_read_only_paths=extra,
        )
        return card.gateway_config.isolation.custom_id

    original = identity([skill, v1])
    assert original == identity([v1, skill])
    assert original != identity([skill, v2])
    assert original != identity([skill, v1], None)


def test_protected_delivery_separates_workspace_and_publication(tmp_path, monkeypatch):
    from openjiuwen.agent_teams.schema.deep_agent_spec import SysOperationSpec
    from jiuwenswarm.server.runtime.agent_adapter.delivery_isolation import seal_delivery_mounts
    _patch_service_state(monkeypatch, tmp_path)
    project, shared = tmp_path / "project", tmp_path / "workspace"
    project.mkdir()
    shared.mkdir()
    card = sysop_builder.create_sandbox_sysop_card(
        "http://localhost:12345", "jiuwenbox", project_dir=project, shared_dir=shared)
    original = SysOperationSpec(id="ordinary", mode=card.mode, gateway_config=card.gateway_config)
    member = SimpleNamespace(sys_operation=original)
    spec = SimpleNamespace(agents={"leader": member}, build_context=SimpleNamespace(team_ws_root=shared))
    policy = original.gateway_config.launcher_config.extra_params["policy"]["filesystem_policy"]
    policy["bind_mounts"].append({"host_path": str(shared), "sandbox_path": "/alias", "mode": "rw"})
    seal_delivery_mounts(spec, project)
    sealed = member.sys_operation.gateway_config.launcher_config.extra_params["policy"]["filesystem_policy"]
    assert "/alias/delivery" in sealed["read_only"]
    assert str(shared / "delivery") in sealed["read_only"]
    def modes(op):
        fs = op.gateway_config.launcher_config.extra_params["policy"]["filesystem_policy"]
        return {Path(m["host_path"]): m["mode"] for m in fs["bind_mounts"]}
    assert modes(original)[project] == "rw"
    assert modes(member.sys_operation)[project] == "ro"
    assert modes(member.sys_operation)[shared] == "rw"
    assert modes(member.sys_operation)[shared / "delivery"] == "ro"
    assert member.sys_operation.id != original.id
    member.sys_operation = None
    with pytest.raises(ValueError, match="sandboxed members"):
        seal_delivery_mounts(spec, project)


def test_team_delivery_factory_returns_none_when_sandbox_disabled_or_dll(tmp_path, monkeypatch):
    monkeypatch.setattr(sysop_builder, "get_sandbox_runtime", lambda: {"enabled": False})
    assert sysop_builder.delivery_verification_card_for_team(
        candidate_dir=str(tmp_path / "cand"),
        scratch_dir=str(tmp_path / "scratch"),
    ) is None

    from jiuwenswarm.common import config as cfg
    monkeypatch.setattr(sysop_builder, "get_sandbox_runtime", lambda: {"enabled": True})
    monkeypatch.setattr(cfg, "is_dll_sandbox_enabled", lambda *_a, **_kw: True)
    assert sysop_builder.delivery_verification_card_for_team(
        candidate_dir=str(tmp_path / "cand"),
        scratch_dir=str(tmp_path / "scratch"),
    ) is None


@pytest.mark.asyncio
async def test_panorama_delivery_monitor_events(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    class Handler:
        team_id = "team"

        async def delivery_events(self):
            for kind in ("team.delivery_progress", "team.delivery_result"):
                yield SimpleNamespace(event_type=kind, payload={
                    "task_id": "final", "outcome": "published", "candidate_digest": "digest", "review_round": 2,
                })

    frames = []
    snapshot = {"taskId": "final", "writer": "author", "outcome": {"status": "published"}}
    monkeypatch.setattr(team_helpers, "_read_delivery_snapshot", AsyncMock(return_value=snapshot))
    monkeypatch.setattr(team_helpers, "_broadcast_event", lambda c, s, e: frames.append(e))
    await team_helpers._consume_delivery_events("officeclaw", "session", Handler())
    assert frames[0]["event"]["delivery"] == snapshot
    assert "status" not in frames[0]["event"]
    assert frames[-1]["event_type"] == "team.delivery_result"
    assert frames[-1]["delivery"]["task_id"] == "final"
    assert frames[-1]["delivery"]["review_round"] == 2
    assert frames[-1]["delivery"]["candidate_digest"] == "digest"
