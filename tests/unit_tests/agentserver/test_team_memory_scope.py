# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Cross-session team shared-memory scoping and extraction serialization."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from openjiuwen.agent_teams.memory import TeamMemoryConfig

from jiuwenswarm.agents.harness.team import team_memory_scope as scope
from jiuwenswarm.agents.harness.team.team_manager import TeamManager


@pytest.fixture
def agent_home(tmp_path: Path):
    """Point core's agent-teams home at a temp dir for the duration of a test."""
    from openjiuwen.agent_teams import paths

    original = paths.get_openjiuwen_home()
    home = tmp_path / "jiuwen_home"
    paths.configure_openjiuwen_home(home)
    try:
        yield home
    finally:
        paths.configure_openjiuwen_home(original)


@pytest.fixture(autouse=True)
def _restore_extraction_patch():
    yield
    scope._reset_extraction_patch_for_tests()


def _make_spec(
    *,
    lifecycle: str = "persistent",
    enabled: bool = True,
    shared_memory: bool = True,
) -> SimpleNamespace:
    return SimpleNamespace(
        team_name="runtime_placeholder",
        lifecycle=lifecycle,
        memory=TeamMemoryConfig(
            enabled=enabled,
            shared_memory=shared_memory,
            auto_extract=True,
        ),
    )


def _install_spec_loader(
    monkeypatch: pytest.MonkeyPatch,
    identity_by_session: dict[str, tuple[str, str]],
    *,
    spec_factory=_make_spec,
) -> None:
    def _identity(session_id: str, **kwargs):
        team_name, runtime_name = identity_by_session[session_id]
        return team_name, runtime_name, None, None

    def _load_team_spec(session_id: str, **kwargs):
        return spec_factory()

    monkeypatch.setattr(
        TeamManager, "_lookup_bound_team_identity", staticmethod(_identity)
    )
    monkeypatch.setattr(TeamManager, "_load_team_spec", staticmethod(_load_team_spec))


def _load(
    manager: TeamManager,
    session_id: str,
    *,
    sessions_root: Path,
    request_metadata: dict | None = None,
):
    spec, has_binding = manager._load_session_team_spec(
        session_id,
        sessions_root=sessions_root,
        request_metadata=request_metadata,
    )
    assert has_binding is True
    return spec


def _sessions_root(tmp_path: Path, tenant: str = "tenant_a") -> Path:
    root = tmp_path / tenant / "agent" / "sessions"
    root.mkdir(parents=True, exist_ok=True)
    return root


def test_same_logical_team_different_sessions_share_a_directory(
    agent_home, tmp_path, monkeypatch
):
    sessions_root = _sessions_root(tmp_path)
    monkeypatch.setattr(
        scope, "_get_session_metadata", lambda session_id, root: {}
    )
    _install_spec_loader(
        monkeypatch,
        {
            "sess_1": ("oc_team_preset-software-dev", "oc_team_preset-software-dev_sess_1"),
            "sess_2": ("oc_team_preset-software-dev", "oc_team_preset-software-dev_sess_2"),
        },
    )
    manager = TeamManager()
    spec_1 = _load(
        manager,
        "sess_1",
        sessions_root=sessions_root,
        request_metadata={"user_id": "officeclaw_user_abc"},
    )
    spec_2 = _load(
        manager,
        "sess_2",
        sessions_root=sessions_root,
        request_metadata={"user_id": "officeclaw_user_abc"},
    )

    assert spec_1.memory.team_memory_dir == spec_2.memory.team_memory_dir
    assert spec_1.memory.team_memory_dir.startswith(str(agent_home))
    # Runtime isolation must stay session-scoped.
    assert spec_1.team_name == "oc_team_preset-software-dev_sess_1"
    assert spec_2.team_name == "oc_team_preset-software-dev_sess_2"


def test_different_logical_teams_do_not_share(agent_home, tmp_path, monkeypatch):
    sessions_root = _sessions_root(tmp_path)
    monkeypatch.setattr(scope, "_get_session_metadata", lambda session_id, root: {})
    _install_spec_loader(
        monkeypatch,
        {
            "sess_1": ("team_a", "team_a_sess_1"),
            "sess_2": ("team_b", "team_b_sess_2"),
        },
    )
    manager = TeamManager()
    spec_a = _load(
        manager, "sess_1", sessions_root=sessions_root,
        request_metadata={"user_id": "u1"},
    )
    spec_b = _load(
        manager, "sess_2", sessions_root=sessions_root,
        request_metadata={"user_id": "u1"},
    )
    assert spec_a.memory.team_memory_dir != spec_b.memory.team_memory_dir


def test_different_users_do_not_share(agent_home, tmp_path, monkeypatch):
    sessions_root = _sessions_root(tmp_path)
    monkeypatch.setattr(scope, "_get_session_metadata", lambda session_id, root: {})
    _install_spec_loader(
        monkeypatch,
        {
            "sess_1": ("team_a", "team_a_sess_1"),
            "sess_2": ("team_a", "team_a_sess_2"),
        },
    )
    manager = TeamManager()
    spec_a = _load(
        manager, "sess_1", sessions_root=sessions_root,
        request_metadata={"user_id": "officeclaw_user_a"},
    )
    spec_b = _load(
        manager, "sess_2", sessions_root=sessions_root,
        request_metadata={"user_id": "officeclaw_user_b"},
    )
    assert spec_a.memory.team_memory_dir != spec_b.memory.team_memory_dir


def test_different_tenants_do_not_share_even_for_same_user(
    agent_home, tmp_path, monkeypatch
):
    root_a = _sessions_root(tmp_path, "tenant_a")
    root_b = _sessions_root(tmp_path, "tenant_b")
    monkeypatch.setattr(scope, "_get_session_metadata", lambda session_id, root: {})
    _install_spec_loader(
        monkeypatch,
        {"sess_1": ("team_a", "team_a_sess_1")},
    )
    manager = TeamManager()
    spec_a = _load(
        manager, "sess_1", sessions_root=root_a,
        request_metadata={"user_id": "user_same"},
    )
    spec_b = _load(
        manager, "sess_1", sessions_root=root_b,
        request_metadata={"user_id": "user_same"},
    )
    assert spec_a.memory.team_memory_dir != spec_b.memory.team_memory_dir


def test_temporary_lifecycle_keeps_session_scoped_memory(
    agent_home, tmp_path, monkeypatch
):
    sessions_root = _sessions_root(tmp_path)
    monkeypatch.setattr(scope, "_get_session_metadata", lambda session_id, root: {})
    _install_spec_loader(
        monkeypatch,
        {"sess_1": ("team_a", "team_a_sess_1")},
        spec_factory=lambda: _make_spec(lifecycle="temporary"),
    )
    spec = _load(
        TeamManager(), "sess_1", sessions_root=sessions_root,
        request_metadata={"user_id": "u1"},
    )
    assert spec.memory.team_memory_dir is None


def test_shared_memory_disabled_keeps_session_scoped_memory(
    agent_home, tmp_path, monkeypatch
):
    sessions_root = _sessions_root(tmp_path)
    monkeypatch.setattr(scope, "_get_session_metadata", lambda session_id, root: {})
    _install_spec_loader(
        monkeypatch,
        {"sess_1": ("team_a", "team_a_sess_1")},
        spec_factory=lambda: _make_spec(shared_memory=False),
    )
    spec = _load(
        TeamManager(), "sess_1", sessions_root=sessions_root,
        request_metadata={"user_id": "u1"},
    )
    assert spec.memory.team_memory_dir is None


def test_missing_identity_falls_back_to_session_scope(
    agent_home, tmp_path, monkeypatch
):
    sessions_root = _sessions_root(tmp_path)
    monkeypatch.setattr(scope, "_get_session_metadata", lambda session_id, root: {})
    _install_spec_loader(
        monkeypatch,
        {"sess_1": ("team_a", "team_a_sess_1")},
    )
    spec = _load(TeamManager(), "sess_1", sessions_root=sessions_root)
    assert spec.memory.team_memory_dir is None


def test_untrusted_user_id_cannot_escape_memory_root(
    agent_home, tmp_path, monkeypatch
):
    sessions_root = _sessions_root(tmp_path)
    monkeypatch.setattr(scope, "_get_session_metadata", lambda session_id, root: {})
    _install_spec_loader(
        monkeypatch,
        {"sess_1": ("team_a", "team_a_sess_1")},
    )
    spec = _load(
        TeamManager(), "sess_1", sessions_root=sessions_root,
        request_metadata={"user_id": "../../other_account"},
    )
    resolved = Path(spec.memory.team_memory_dir).resolve()
    assert agent_home.resolve() in resolved.parents
    assert ".." not in spec.memory.team_memory_dir


def test_session_metadata_user_id_is_used_when_request_has_none(
    agent_home, tmp_path, monkeypatch
):
    sessions_root = _sessions_root(tmp_path)
    monkeypatch.setattr(
        scope,
        "_get_session_metadata",
        lambda session_id, root: {"user_id": "stored_user"},
    )
    _install_spec_loader(
        monkeypatch,
        {"sess_1": ("team_a", "team_a_sess_1")},
    )
    spec = _load(TeamManager(), "sess_1", sessions_root=sessions_root)
    assert spec.memory.team_memory_dir is not None
    assert "stored_user" in spec.memory.team_memory_dir


def test_wire_user_id_is_persisted_when_session_metadata_is_empty(
    agent_home, tmp_path, monkeypatch
):
    sessions_root = _sessions_root(tmp_path)
    persisted: list[tuple] = []
    monkeypatch.setattr(scope, "_get_session_metadata", lambda session_id, root: {})
    monkeypatch.setattr(
        scope,
        "_persist_user_id",
        lambda session_id, user_id, root: persisted.append(
            (session_id, user_id, root)
        ),
    )
    _install_spec_loader(
        monkeypatch,
        {"sess_1": ("team_a", "team_a_sess_1")},
    )
    _load(
        TeamManager(), "sess_1", sessions_root=sessions_root,
        request_metadata={"user_id": "wire_user"},
    )
    assert persisted == [("sess_1", "wire_user", sessions_root)]


def test_fresh_shared_dir_is_seeded_from_current_session_legacy_dir(
    agent_home, tmp_path, monkeypatch
):
    from openjiuwen.agent_teams.paths import team_memory_dir

    sessions_root = _sessions_root(tmp_path)
    monkeypatch.setattr(scope, "_get_session_metadata", lambda session_id, root: {})
    _install_spec_loader(
        monkeypatch,
        {"sess_1": ("team_a", "team_a_sess_1")},
    )
    legacy = team_memory_dir("team_a_sess_1")
    legacy.mkdir(parents=True)
    (legacy / scope.TEAM_MEMORY_FILENAME).write_text("legacy memory", encoding="utf-8")

    spec = _load(
        TeamManager(), "sess_1", sessions_root=sessions_root,
        request_metadata={"user_id": "u1"},
    )
    target = Path(spec.memory.team_memory_dir) / scope.TEAM_MEMORY_FILENAME
    assert target.read_text(encoding="utf-8") == "legacy memory"


def test_seed_does_not_overwrite_existing_shared_memory(
    agent_home, tmp_path, monkeypatch
):
    from openjiuwen.agent_teams.paths import team_memory_dir

    sessions_root = _sessions_root(tmp_path)
    monkeypatch.setattr(scope, "_get_session_metadata", lambda session_id, root: {})
    _install_spec_loader(
        monkeypatch,
        {"sess_1": ("team_a", "team_a_sess_1")},
    )
    legacy = team_memory_dir("team_a_sess_1")
    legacy.mkdir(parents=True)
    (legacy / scope.TEAM_MEMORY_FILENAME).write_text("legacy", encoding="utf-8")
    shared = scope.shared_team_memory_dir(
        "team_a", scope._tenant_token(sessions_root), scope._user_token("u1")
    )
    shared.mkdir(parents=True)
    (shared / scope.TEAM_MEMORY_FILENAME).write_text("shared", encoding="utf-8")

    spec = _load(
        TeamManager(), "sess_1", sessions_root=sessions_root,
        request_metadata={"user_id": "u1"},
    )
    target = Path(spec.memory.team_memory_dir) / scope.TEAM_MEMORY_FILENAME
    assert target.read_text(encoding="utf-8") == "shared"


def test_team_home_deletion_does_not_touch_shared_memory(agent_home, tmp_path):
    from jiuwenswarm.server.runtime.team_entity_store import TeamEntityStore

    # Importing the server package re-runs the agent-teams home bootstrap;
    # re-pin the temp home before building paths under test.
    from openjiuwen.agent_teams import paths

    paths.configure_openjiuwen_home(agent_home)
    sessions_root = _sessions_root(tmp_path)
    shared = scope.shared_team_memory_dir(
        "team_a", scope._tenant_token(sessions_root), scope._user_token("u1")
    )
    assert shared is not None
    shared.mkdir(parents=True)
    memory_file = shared / scope.TEAM_MEMORY_FILENAME
    memory_file.write_text("memory", encoding="utf-8")

    team_home = agent_home / ".agent_teams" / "team_a"
    team_home.mkdir(parents=True)
    store = TeamEntityStore(teams_home=agent_home / ".agent_teams")
    assert store.delete_team_directory("team_a") is True

    # Memory lives outside team_home precisely so a logical-team delete cannot
    # recursively erase every account's namespace.
    assert memory_file.exists()


@pytest.mark.asyncio
async def test_team_delete_helper_removes_only_caller_namespace(agent_home, tmp_path):
    from openjiuwen.agent_teams import paths

    paths.configure_openjiuwen_home(agent_home)
    sessions_root = _sessions_root(tmp_path)
    tenant = scope._tenant_token(sessions_root)
    caller = scope.shared_team_memory_dir("team_a", tenant, scope._user_token("u1"))
    other = scope.shared_team_memory_dir("team_a", tenant, scope._user_token("u2"))
    for directory in (caller, other):
        assert directory is not None
        directory.mkdir(parents=True)
        (directory / scope.TEAM_MEMORY_FILENAME).write_text("memory", encoding="utf-8")

    assert await scope.delete_shared_team_memory_dir(
        logical_team_name="team_a",
        request_metadata={"user_id": "u1"},
        sessions_root=sessions_root,
    ) == scope.MEMORY_DELETE_DELETED

    assert not (caller / scope.TEAM_MEMORY_FILENAME).exists()
    assert (other / scope.TEAM_MEMORY_FILENAME).exists()


@pytest.mark.asyncio
async def test_team_delete_helper_keeps_other_tenants(agent_home, tmp_path):
    from openjiuwen.agent_teams import paths

    paths.configure_openjiuwen_home(agent_home)
    root_a = _sessions_root(tmp_path, "tenant_a")
    root_b = _sessions_root(tmp_path, "tenant_b")
    caller = scope.shared_team_memory_dir(
        "team_a", scope._tenant_token(root_a), scope._user_token("same_user")
    )
    other = scope.shared_team_memory_dir(
        "team_a", scope._tenant_token(root_b), scope._user_token("same_user")
    )
    for directory in (caller, other):
        assert directory is not None
        directory.mkdir(parents=True)
        (directory / scope.TEAM_MEMORY_FILENAME).write_text("memory", encoding="utf-8")

    assert await scope.delete_shared_team_memory_dir(
        logical_team_name="team_a",
        request_metadata={"user_id": "same_user"},
        sessions_root=root_a,
    ) == scope.MEMORY_DELETE_DELETED

    assert not (caller / scope.TEAM_MEMORY_FILENAME).exists()
    assert (other / scope.TEAM_MEMORY_FILENAME).exists()
    # Deleting tenant A must not bump tenant B's generation.
    other_after = scope.shared_team_memory_dir(
        "team_a", scope._tenant_token(root_b), scope._user_token("same_user")
    )
    assert other_after == other
    assert (other_after / scope.TEAM_MEMORY_FILENAME).exists()


def test_lossy_team_names_do_not_share_a_directory(agent_home, tmp_path):
    from openjiuwen.agent_teams import paths

    paths.configure_openjiuwen_home(agent_home)
    sessions_root = _sessions_root(tmp_path)
    tenant = scope._tenant_token(sessions_root)
    user = scope._user_token("u1")

    directories = {
        scope.shared_team_memory_dir(name, tenant, user)
        for name in ("team a", "team_a", "软件团", "产品团")
    }
    assert None not in directories
    assert len(directories) == 4


def test_seed_never_waits_on_the_extraction_lock(agent_home, tmp_path, monkeypatch):
    from openjiuwen.agent_teams.paths import team_memory_dir

    sessions_root = _sessions_root(tmp_path)
    monkeypatch.setattr(scope, "_get_session_metadata", lambda session_id, root: {})
    _install_spec_loader(
        monkeypatch,
        {"sess_1": ("team_a", "team_a_sess_1")},
    )
    legacy = team_memory_dir("team_a_sess_1")
    legacy.mkdir(parents=True)
    (legacy / scope.TEAM_MEMORY_FILENAME).write_text("legacy", encoding="utf-8")

    def _forbidden_lock_path(*args, **kwargs):
        raise AssertionError("seeding must not take the extraction file lock")

    monkeypatch.setattr(scope, "_lock_path", _forbidden_lock_path)

    spec = _load(
        TeamManager(), "sess_1", sessions_root=sessions_root,
        request_metadata={"user_id": "u1"},
    )
    target = Path(spec.memory.team_memory_dir) / scope.TEAM_MEMORY_FILENAME
    assert target.read_text(encoding="utf-8") == "legacy"


@pytest.mark.asyncio
async def test_team_delete_handler_cleans_caller_shared_memory(tmp_path, monkeypatch):
    from jiuwenswarm.server.handlers import team as team_handlers

    sessions_root = _sessions_root(tmp_path)
    request = SimpleNamespace(
        params={"team_name": "team_a", "mode": "team"},
        request_id="req-delete",
        channel_id="officeclaw",
        metadata={"user_id": "u1"},
    )
    ctx = MagicMock()
    ctx.request = request
    ctx.sink.send_wire = AsyncMock()
    binding_store = MagicMock()
    binding_store.get.return_value = SimpleNamespace(team_name="team_a")
    entity_store = MagicMock()
    entity_store.exists.return_value = True
    order: list[str] = []

    async def _cleanup(**kwargs):
        order.append("memory")
        return scope.MEMORY_DELETE_DELETED

    cleanup = AsyncMock(side_effect=_cleanup)
    entity_store.delete_team_directory.side_effect = lambda *a, **k: order.append("entity")
    binding_store.delete.side_effect = lambda *a, **k: order.append("binding")

    with patch.object(
        team_handlers, "_find_team_session_ids", new=AsyncMock(return_value=[]),
    ), patch(
        "jiuwenswarm.server.runtime.team_binding_store.get_team_binding_store",
        return_value=binding_store,
    ), patch(
        "jiuwenswarm.server.runtime.team_entity_store.get_team_entity_store",
        return_value=entity_store,
    ), patch.object(
        team_handlers, "_sessions_dir_for_request", return_value=sessions_root,
    ), patch.object(
        team_handlers, "delete_shared_team_memory_dir", new=cleanup,
    ), patch.object(
        team_handlers, "encode_agent_response_for_wire", return_value=b"wire",
    ):
        await team_handlers.handle_team_delete(ctx)

    cleanup.assert_awaited_once_with(
        logical_team_name="team_a",
        request_metadata={"user_id": "u1"},
        user_id="u1",
        sessions_root=sessions_root,
    )
    # Memory cleanup must happen before entity/binding deletion so a failure
    # can leave a retryable team behind.
    assert order == ["memory", "entity", "binding"]


@pytest.mark.asyncio
async def test_team_delete_handler_reports_memory_cleanup_failure(
    tmp_path, monkeypatch
):
    from jiuwenswarm.server.handlers import team as team_handlers

    sessions_root = _sessions_root(tmp_path)
    request = SimpleNamespace(
        params={"team_name": "team_a", "mode": "team"},
        request_id="req-delete-fail",
        channel_id="officeclaw",
        metadata={"user_id": "u1"},
    )
    ctx = MagicMock()
    ctx.request = request
    ctx.sink.send_wire = AsyncMock()
    binding_store = MagicMock()
    binding_store.get.return_value = SimpleNamespace(team_name="team_a")
    entity_store = MagicMock()
    entity_store.exists.return_value = True
    cleanup = AsyncMock(return_value=scope.MEMORY_DELETE_FAILED)
    captured: dict = {}

    def _encode(resp, response_id=None):  # noqa: ANN001
        captured["resp"] = resp
        return b"wire"

    with patch.object(
        team_handlers, "_find_team_session_ids", new=AsyncMock(return_value=[]),
    ), patch(
        "jiuwenswarm.server.runtime.team_binding_store.get_team_binding_store",
        return_value=binding_store,
    ), patch(
        "jiuwenswarm.server.runtime.team_entity_store.get_team_entity_store",
        return_value=entity_store,
    ), patch.object(
        team_handlers, "_sessions_dir_for_request", return_value=sessions_root,
    ), patch.object(
        team_handlers, "delete_shared_team_memory_dir", new=cleanup,
    ), patch.object(
        team_handlers, "encode_agent_response_for_wire", side_effect=_encode,
    ):
        await team_handlers.handle_team_delete(ctx)

    resp = captured["resp"]
    assert resp.ok is False
    assert resp.payload["code"] == "DELETE_FAILED"
    assert resp.payload["reason"] == "TEAM_MEMORY_DELETE_FAILED"
    # Entity/binding must survive so a retry does not become NOT_FOUND.
    entity_store.delete_team_directory.assert_not_called()
    binding_store.delete.assert_not_called()


@pytest.mark.asyncio
async def test_same_directory_extractions_are_serialized(tmp_path):
    active = 0
    max_active = 0
    order: list[str] = []

    async def operation() -> None:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        order.append("start")
        await asyncio.sleep(0.02)
        order.append("end")
        active -= 1

    await asyncio.gather(
        *(
            scope.run_serialized_team_memory_operation(tmp_path / "shared", operation)
            for _ in range(4)
        )
    )
    assert max_active == 1
    assert order == ["start", "end"] * 4


@pytest.mark.asyncio
async def test_different_directories_can_extract_concurrently(tmp_path):
    both_started = asyncio.Event()
    started = 0

    async def operation() -> None:
        nonlocal started
        started += 1
        if started == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=1.0)

    await asyncio.wait_for(
        asyncio.gather(
            scope.run_serialized_team_memory_operation(tmp_path / "a", operation),
            scope.run_serialized_team_memory_operation(tmp_path / "b", operation),
        ),
        timeout=2.0,
    )


@pytest.mark.asyncio
async def test_installed_extractor_lock_serializes_cross_session_runs(
    tmp_path, monkeypatch
):
    from openjiuwen.agent_teams.memory import extractor

    scope._reset_extraction_patch_for_tests()
    original = extractor.run_team_memory_extraction
    active = 0
    max_active = 0

    async def fake(*, team_name, team_memory_dir, context, model):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.02)
        active -= 1

    monkeypatch.setattr(extractor, "run_team_memory_extraction", fake)
    try:
        assert scope.install_team_memory_extraction_lock() is True
        await asyncio.gather(
            *(
                extractor.run_team_memory_extraction(
                    team_name=f"team_{index}",
                    team_memory_dir=str(tmp_path / "shared"),
                    context="ctx",
                    model=None,
                )
                for index in range(3)
            )
        )
        assert max_active == 1
    finally:
        monkeypatch.setattr(extractor, "run_team_memory_extraction", original)



def _memory_file_for(logical_team: str) -> Path:
    shared = scope.shared_team_memory_dir(logical_team, "tenant", "user")
    shared.mkdir(parents=True, exist_ok=True)
    path = shared / scope.TEAM_MEMORY_FILENAME
    path.write_text("shared memory", encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_session_reset_keeps_shared_team_memory(agent_home, tmp_path):
    from openjiuwen.agent_teams import paths
    from jiuwenswarm.server import agent_ws_server as mod
    from jiuwenswarm.server.handlers import team as team_handlers

    paths.configure_openjiuwen_home(agent_home)
    memory_file = _memory_file_for("team_a")

    request = SimpleNamespace(
        params={"team_name": "team_a", "session_id": "sess_1"},
        request_id="req-reset",
        channel_id="officeclaw",
        metadata={},
    )
    ctx = MagicMock()
    ctx.request = request
    ctx.sink.send_wire = AsyncMock()
    fake_tm = MagicMock()
    fake_tm.stop_session_runtime = AsyncMock(return_value=True)
    fake_tm.clear_session_initialized = MagicMock()

    with patch(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        return_value={"channel_id": "officeclaw", "team_name": "team_a"},
    ), patch(
        "jiuwenswarm.server.runtime.session.session_metadata."
        "resolve_session_runtime_team_name",
        return_value="team_a_sess_1",
    ), patch(
        "jiuwenswarm.agents.harness.team.get_team_manager", return_value=fake_tm,
    ), patch(
        "openjiuwen.core.runner.Runner.reset_agent_team_session",
        new=AsyncMock(return_value=True),
    ), patch.object(
        team_handlers, "_sessions_dir_for_request", return_value=tmp_path / "sessions",
    ), patch.object(
        team_handlers, "encode_agent_response_for_wire", return_value=b"wire",
    ):
        await team_handlers.handle_team_session_reset(ctx)

    assert memory_file.exists()


@pytest.mark.asyncio
async def test_runtime_dissolve_keeps_shared_team_memory(agent_home, tmp_path):
    from openjiuwen.agent_teams import paths
    from jiuwenswarm.server.handlers import team as team_handlers

    paths.configure_openjiuwen_home(agent_home)
    memory_file = _memory_file_for("team_b")

    request = SimpleNamespace(
        params={"team_name": "team_b", "session_id": "sess_2"},
        request_id="req-dissolve",
        channel_id="officeclaw",
        metadata={},
    )
    ctx = MagicMock()
    ctx.request = request
    ctx.sink.send_wire = AsyncMock()
    fake_tm = MagicMock()
    fake_tm.stop_session_runtime = AsyncMock(return_value=True)
    fake_tm.clear_session_initialized = MagicMock()

    with patch(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        return_value={"channel_id": "officeclaw", "team_name": "team_b"},
    ), patch(
        "jiuwenswarm.server.runtime.session.session_metadata."
        "resolve_session_runtime_team_name",
        return_value="team_b_sess_2",
    ), patch(
        "jiuwenswarm.agents.harness.team.get_team_manager", return_value=fake_tm,
    ), patch(
        "openjiuwen.core.runner.Runner.reset_agent_team_session",
        new=AsyncMock(return_value=True),
    ), patch.object(
        team_handlers, "_sessions_dir_for_request", return_value=tmp_path / "sessions",
    ), patch.object(
        team_handlers, "_effective_config_for_request", return_value={},
    ), patch(
        "jiuwenswarm.server.runtime.team_snapshot_refresh.resolve_dissolve_keep_members",
        return_value=None,
    ), patch.object(
        team_handlers, "encode_agent_response_for_wire", return_value=b"wire",
    ):
        await team_handlers.handle_team_runtime_dissolve(ctx)

    assert memory_file.exists()


def test_user_tokens_are_collision_proof():
    first = scope._user_token("a/b")
    # This raw id literally equals the first id's sanitized+digest form.
    second = scope._user_token(first)
    assert first != second


@pytest.mark.asyncio
async def test_late_extraction_after_delete_is_skipped(agent_home, tmp_path):
    from openjiuwen.agent_teams import paths

    paths.configure_openjiuwen_home(agent_home)
    sessions_root = _sessions_root(tmp_path)
    old_dir = scope.shared_team_memory_dir(
        "team_a", scope._tenant_token(sessions_root), scope._user_token("u1")
    )
    assert old_dir is not None
    old_dir.mkdir(parents=True)
    memory_file = old_dir / scope.TEAM_MEMORY_FILENAME
    memory_file.write_text("old", encoding="utf-8")

    assert await scope.delete_shared_team_memory_dir(
        logical_team_name="team_a",
        request_metadata={"user_id": "u1"},
        sessions_root=sessions_root,
    ) == scope.MEMORY_DELETE_DELETED
    assert not memory_file.exists()

    ran: list[str] = []

    async def late_extraction() -> None:
        ran.append("ran")
        old_dir.mkdir(parents=True, exist_ok=True)
        memory_file.write_text("late", encoding="utf-8")

    result = await scope.run_serialized_team_memory_operation(
        old_dir, late_extraction
    )
    assert result is None
    assert ran == []
    assert not memory_file.exists()


def test_recreated_team_reads_a_fresh_generation(agent_home, tmp_path):
    from openjiuwen.agent_teams import paths

    paths.configure_openjiuwen_home(agent_home)
    sessions_root = _sessions_root(tmp_path)
    tenant = scope._tenant_token(sessions_root)
    user = scope._user_token("u1")
    before = scope.shared_team_memory_dir("team_a", tenant, user)
    assert before is not None and before.name == "gen-0"
    # Simulate a delete's generation bump (the delete helper covers the full
    # path in the async test above).
    guard = scope._generation_guard(before)
    assert guard is not None
    scope._bump_generation(guard[0])
    after = scope.shared_team_memory_dir("team_a", tenant, user)
    assert after is not None and after.name == "gen-1"
    assert before != after


def test_hardlink_fallback_never_overwrites_newer_memory(tmp_path, monkeypatch):
    target = tmp_path / scope.TEAM_MEMORY_FILENAME
    target.write_text("new", encoding="utf-8")

    def _no_link(*args, **kwargs):
        raise OSError("hard link unsupported")

    monkeypatch.setattr(scope.os, "link", _no_link)
    assert scope._publish_seed_file(tmp_path, b"old") is False
    assert target.read_text(encoding="utf-8") == "new"


@pytest.mark.asyncio
async def test_delete_keeps_new_generation_written_concurrently(
    agent_home, tmp_path, monkeypatch
):
    from openjiuwen.agent_teams import paths

    paths.configure_openjiuwen_home(agent_home)
    sessions_root = _sessions_root(tmp_path)
    tenant = scope._tenant_token(sessions_root)
    user = scope._user_token("u1")
    old_dir = scope.shared_team_memory_dir("team_a", tenant, user)
    assert old_dir is not None
    old_dir.mkdir(parents=True)
    (old_dir / scope.TEAM_MEMORY_FILENAME).write_text("old", encoding="utf-8")

    original_bump = scope._bump_generation
    new_file = None

    def _bump_and_publish_new_generation(state_path):
        nonlocal new_file
        generation = original_bump(state_path)
        # state_path = <team_root>/.state/<tenant>/<user>.json
        team_root = state_path.parent.parent.parent
        owner_dir = team_root / tenant / user
        new_dir = owner_dir / f"gen-{generation}"
        new_dir.mkdir(parents=True, exist_ok=True)
        new_file = new_dir / scope.TEAM_MEMORY_FILENAME
        new_file.write_text("new", encoding="utf-8")
        return generation

    monkeypatch.setattr(scope, "_bump_generation", _bump_and_publish_new_generation)

    assert await scope.delete_shared_team_memory_dir(
        logical_team_name="team_a",
        request_metadata={"user_id": "u1"},
        sessions_root=sessions_root,
    ) == scope.MEMORY_DELETE_DELETED

    assert not (old_dir / scope.TEAM_MEMORY_FILENAME).exists()
    assert new_file is not None
    assert new_file.read_text(encoding="utf-8") == "new"


def test_user_token_uses_full_digest():
    raw = "x" * 128
    token = scope._user_token(raw)
    assert scope._full_digest(raw) in token
    # prefix (<=16) + "_" + full base64url digest (43)
    assert len(token) <= 16 + 1 + 43


@pytest.mark.asyncio
async def test_team_delete_can_retry_after_memory_cleanup_failure(
    tmp_path, monkeypatch
):
    from jiuwenswarm.server.handlers import team as team_handlers

    sessions_root = _sessions_root(tmp_path)
    request = SimpleNamespace(
        params={"team_name": "team_a", "mode": "team"},
        request_id="req-delete-retry",
        channel_id="officeclaw",
        metadata={"user_id": "u1"},
    )
    ctx = MagicMock()
    ctx.request = request
    ctx.sink.send_wire = AsyncMock()
    binding_store = MagicMock()
    binding_store.get.return_value = SimpleNamespace(team_name="team_a")
    entity_store = MagicMock()
    entity_store.exists.return_value = True
    cleanup = AsyncMock(
        side_effect=[scope.MEMORY_DELETE_FAILED, scope.MEMORY_DELETE_DELETED]
    )
    responses: list = []

    def _encode(resp, response_id=None):  # noqa: ANN001
        responses.append(resp)
        return b"wire"

    with patch.object(
        team_handlers, "_find_team_session_ids", new=AsyncMock(return_value=[]),
    ), patch(
        "jiuwenswarm.server.runtime.team_binding_store.get_team_binding_store",
        return_value=binding_store,
    ), patch(
        "jiuwenswarm.server.runtime.team_entity_store.get_team_entity_store",
        return_value=entity_store,
    ), patch.object(
        team_handlers, "_sessions_dir_for_request", return_value=sessions_root,
    ), patch.object(
        team_handlers, "delete_shared_team_memory_dir", new=cleanup,
    ), patch.object(
        team_handlers, "encode_agent_response_for_wire", side_effect=_encode,
    ):
        await team_handlers.handle_team_delete(ctx)
        assert responses[-1].ok is False
        assert responses[-1].payload["code"] == "DELETE_FAILED"
        entity_store.delete_team_directory.assert_not_called()
        binding_store.delete.assert_not_called()

        # Retry uses the entity/binding that the first attempt deliberately kept.
        await team_handlers.handle_team_delete(ctx)
        assert responses[-1].ok is True
        assert responses[-1].payload["deleted"] is True
        entity_store.delete_team_directory.assert_called_once_with("team_a")
        binding_store.delete.assert_called_once_with("team_a")


@pytest.mark.asyncio
async def test_delete_resolves_params_only_user_id(agent_home, tmp_path):
    from openjiuwen.agent_teams import paths

    paths.configure_openjiuwen_home(agent_home)
    sessions_root = _sessions_root(tmp_path)
    target = scope.shared_team_memory_dir(
        "team_a", scope._tenant_token(sessions_root), scope._user_token("params_user")
    )
    assert target is not None
    target.mkdir(parents=True)
    (target / scope.TEAM_MEMORY_FILENAME).write_text("memory", encoding="utf-8")

    # Compatibility requests carry the id in params only; the session-create
    # path persists it, and delete must resolve the same identity.
    assert await scope.delete_shared_team_memory_dir(
        logical_team_name="team_a",
        request_metadata={},
        user_id="params_user",
        sessions_root=sessions_root,
    ) == scope.MEMORY_DELETE_DELETED
    assert not (target / scope.TEAM_MEMORY_FILENAME).exists()


@pytest.mark.asyncio
async def test_with_sessions_delete_checks_memory_before_history(tmp_path):
    from jiuwenswarm.server.handlers import team as team_handlers

    sessions_root = _sessions_root(tmp_path)
    session_dir = sessions_root / "sess_1"
    session_dir.mkdir(parents=True)
    request = SimpleNamespace(
        params={"team_name": "team_a", "mode": "team"},
        request_id="req-delete-sessions-fail",
        channel_id="officeclaw",
        metadata={"user_id": "u1"},
    )
    ctx = MagicMock()
    ctx.request = request
    ctx.sink.send_wire = AsyncMock()
    ctx.services.ensure_persistent_checkpointer_response = AsyncMock(return_value=None)
    binding_store = MagicMock()
    entity_store = MagicMock()
    cleanup = AsyncMock(return_value=scope.MEMORY_DELETE_FAILED)
    stop_runtime = AsyncMock()
    delete_agent_team = AsyncMock(return_value=True)
    captured: dict = {}

    def _encode(resp, response_id=None):  # noqa: ANN001
        captured["resp"] = resp
        return b"wire"

    with patch.object(
        team_handlers, "_find_team_session_ids",
        new=AsyncMock(return_value=["sess_1"]),
    ), patch(
        "jiuwenswarm.server.runtime.team_binding_store.get_team_binding_store",
        return_value=binding_store,
    ), patch(
        "jiuwenswarm.server.runtime.team_entity_store.get_team_entity_store",
        return_value=entity_store,
    ), patch(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        return_value={"team_name": "team_a"},
    ), patch(
        "jiuwenswarm.server.runtime.session.session_metadata."
        "resolve_session_runtime_team_name",
        return_value="team_a_sess_1",
    ), patch(
        "jiuwenswarm.agents.harness.team.kv_cache_hooks."
        "stop_runtime_before_terminal_delete",
        new=stop_runtime,
    ), patch(
        "openjiuwen.core.runner.Runner.delete_agent_team",
        new=delete_agent_team,
    ), patch.object(
        team_handlers, "_sessions_dir_for_request", return_value=sessions_root,
    ), patch.object(
        team_handlers, "delete_shared_team_memory_dir", new=cleanup,
    ), patch.object(
        team_handlers, "encode_agent_response_for_wire", side_effect=_encode,
    ):
        await team_handlers.handle_team_delete(ctx)

    assert captured["resp"].ok is False
    assert captured["resp"].payload["reason"] == "TEAM_MEMORY_DELETE_FAILED"
    cleanup.assert_awaited_once()
    # The failure-prone step must run before stopping runtimes or deleting
    # conversation history.
    stop_runtime.assert_not_awaited()
    delete_agent_team.assert_not_awaited()
    assert session_dir.exists()


@pytest.mark.asyncio
async def test_team_delete_handler_uses_params_only_user_id(tmp_path):
    from jiuwenswarm.server.handlers import team as team_handlers

    sessions_root = _sessions_root(tmp_path)
    request = SimpleNamespace(
        params={
            "team_name": "team_a",
            "mode": "team",
            "user_id": "params_user",
        },
        request_id="req-delete-params",
        channel_id="officeclaw",
        metadata={},
    )
    ctx = MagicMock()
    ctx.request = request
    ctx.sink.send_wire = AsyncMock()
    binding_store = MagicMock()
    binding_store.get.return_value = SimpleNamespace(team_name="team_a")
    entity_store = MagicMock()
    entity_store.exists.return_value = True
    cleanup = AsyncMock(return_value=scope.MEMORY_DELETE_DELETED)

    with patch.object(
        team_handlers, "_find_team_session_ids", new=AsyncMock(return_value=[]),
    ), patch(
        "jiuwenswarm.server.runtime.team_binding_store.get_team_binding_store",
        return_value=binding_store,
    ), patch(
        "jiuwenswarm.server.runtime.team_entity_store.get_team_entity_store",
        return_value=entity_store,
    ), patch.object(
        team_handlers, "_sessions_dir_for_request", return_value=sessions_root,
    ), patch.object(
        team_handlers, "delete_shared_team_memory_dir", new=cleanup,
    ), patch.object(
        team_handlers, "encode_agent_response_for_wire", return_value=b"wire",
    ):
        await team_handlers.handle_team_delete(ctx)

    assert cleanup.await_args.kwargs["user_id"] == "params_user"


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime_cleanup_succeeds", [True, False])
async def test_team_delete_fences_memory_load_and_reports_partial_cleanup(
    agent_home, tmp_path, monkeypatch, runtime_cleanup_succeeds
):
    from openjiuwen.agent_teams import paths

    from jiuwenswarm.server.handlers import team as team_handlers

    paths.configure_openjiuwen_home(agent_home)
    sessions_root = _sessions_root(tmp_path)
    session_dir = sessions_root / "sess_1"
    session_dir.mkdir()
    history = session_dir / "history.txt"
    history.write_text("history", encoding="utf-8")
    metadata = {"user_id": "u1"}
    arguments = {
        "session_id": "sess_1",
        "logical_team_name": "team_a",
        "runtime_team_name": "team_a_sess_1",
        "request_metadata": metadata,
        "sessions_root": sessions_root,
    }
    monkeypatch.setattr(
        scope,
        "_get_session_metadata",
        lambda session_id, _: metadata if session_id == "sess_1" else {"user_id": "u2"},
    )
    legacy_dir = paths.team_memory_dir("team_a_sess_1")
    legacy_dir.mkdir(parents=True)
    (legacy_dir / scope.TEAM_MEMORY_FILENAME).write_text("legacy", encoding="utf-8")
    old_dir = Path(scope.apply_shared_team_memory_dir(_make_spec(), **arguments))
    old_file = old_dir / scope.TEAM_MEMORY_FILENAME
    assert old_file.read_text(encoding="utf-8") == "legacy"

    async def resume_during_delete(*args, **kwargs):
        assert not old_file.exists()
        with pytest.raises(scope.TeamMemoryLifecycleError, match="busy"):
            scope.apply_shared_team_memory_dir(_make_spec(), **arguments)
        # Another owner's session can still resolve memory for the same preset.
        assert scope.apply_shared_team_memory_dir(
            _make_spec(),
            **{
                **arguments,
                "session_id": "sess_2",
                "runtime_team_name": "team_a_sess_2",
                "request_metadata": {"user_id": "u2"},
            },
        )

    ctx = MagicMock()
    ctx.request = SimpleNamespace(
        params={"team_name": "team_a", "mode": "team"},
        request_id="req-delete",
        channel_id="officeclaw",
        metadata=metadata,
    )
    ctx.sink.send_wire = AsyncMock()
    ctx.services.ensure_persistent_checkpointer_response = AsyncMock(return_value=None)

    with (
        patch.object(team_handlers, "_find_team_session_ids", new=AsyncMock(return_value=["sess_1"])),
        patch("jiuwenswarm.server.runtime.team_binding_store.get_team_binding_store"),
        patch("jiuwenswarm.server.runtime.team_entity_store.get_team_entity_store"),
        patch.object(team_handlers, "_sessions_dir_for_request", return_value=sessions_root),
        patch(
            "jiuwenswarm.agents.harness.team.kv_cache_hooks.stop_runtime_before_terminal_delete",
            new=AsyncMock(side_effect=resume_during_delete),
        ),
        patch(
            "openjiuwen.core.runner.Runner.delete_agent_team",
            new=AsyncMock(return_value=runtime_cleanup_succeeds),
        ),
        patch.object(team_handlers, "encode_agent_response_for_wire", side_effect=lambda resp, **_: resp),
    ):
        await team_handlers.handle_team_delete(ctx)

    response = ctx.sink.send_wire.await_args.args[0]
    assert response.ok is runtime_cleanup_succeeds
    assert history.exists() is not runtime_cleanup_succeeds
    if not runtime_cleanup_succeeds:
        assert response.payload["code"] == "DELETE_FAILED"
        assert response.payload["team_memory_deleted"] is True

    # The owner lock is released, but a remaining legacy file cannot seed gen-1.
    new_dir = Path(scope.apply_shared_team_memory_dir(_make_spec(), **arguments))
    assert new_dir.name == "gen-1"
    assert not (new_dir / scope.TEAM_MEMORY_FILENAME).exists()
