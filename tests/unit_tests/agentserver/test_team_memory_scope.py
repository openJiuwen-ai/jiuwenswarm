# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Cross-session team shared-memory scoping and extraction serialization."""

from __future__ import annotations

import asyncio
import json
import threading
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

    home = tmp_path / "jiuwen_home"
    token = paths.set_task_openjiuwen_home(home)
    try:
        yield home
    finally:
        paths.reset_task_openjiuwen_home(token)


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
@pytest.mark.parametrize(
    ("caller", "runtime_a", "runtime_b", "deleted_sessions"),
    [
        ("bob", "runtime_a", "runtime_b", ["session_b"]),
        ("carol", "runtime_a", "runtime_b", None),
        (None, "runtime_a", "runtime_b", None),
        ("bob", "legacy_runtime", "legacy_runtime", None),
        ("bob", "runtime_a", "team_a", None),
    ],
)
async def test_team_delete_isolates_sessions_and_shared_catalog(
    agent_home, tmp_path, monkeypatch, caller, runtime_a, runtime_b, deleted_sessions,
):
    from jiuwenswarm.server.handlers import team as team_handlers
    from jiuwenswarm.server.runtime.team_binding_store import TeamBindingStore
    from jiuwenswarm.server.runtime.team_entity_store import TeamEntityStore

    sessions_root = _sessions_root(tmp_path)
    binding_store = TeamBindingStore(tmp_path / "bindings.json")
    binding_store.create(team_name="team_a", template_id="preset")
    entity_store = TeamEntityStore(agent_home / ".agent_teams")
    entity_file = entity_store.entity_path("team_a")
    entity_file.parent.mkdir(parents=True)
    entity_file.write_text("shared catalog", encoding="utf-8")
    for session_id, user_id, runtime_name in (
        ("session_a", "alice", runtime_a),
        ("session_b", "bob", runtime_b),
        ("session_legacy", "", "runtime_legacy"),
    ):
        directory = sessions_root / session_id
        directory.mkdir()
        (directory / "metadata.json").write_text(json.dumps({
            "mode": "team", "team_name": "team_a", "user_id": user_id,
            "runtime_team_name": runtime_name,
        }), encoding="utf-8")
        (directory / "history.txt").write_text(user_id, encoding="utf-8")
        binding_store.bind_session(team_name="team_a", session_id=session_id)
    stop_runtime = AsyncMock()
    delete_runtime = AsyncMock(return_value=True)
    cleanup_memory = AsyncMock(return_value=scope.MEMORY_DELETE_ABSENT)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.team_binding_store.get_team_binding_store", lambda: binding_store,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.team_entity_store.get_team_entity_store", lambda: entity_store,
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.kv_cache_hooks.stop_runtime_before_terminal_delete", stop_runtime,
    )
    monkeypatch.setattr("openjiuwen.core.runner.Runner.delete_agent_team", delete_runtime)
    monkeypatch.setattr(team_handlers, "_sessions_dir_for_request", lambda _: sessions_root)
    monkeypatch.setattr(team_handlers, "delete_shared_team_memory_dir", cleanup_memory)
    monkeypatch.setattr(team_handlers, "encode_agent_response_for_wire", lambda response, **_: response)
    ctx = MagicMock()
    ctx.request = SimpleNamespace(
        params={"team_name": "team_a", "mode": "team"},
        metadata={"user_id": caller} if caller else {},
        request_id="delete-team",
        channel_id="officeclaw",
    )
    ctx.sink.send_wire = AsyncMock()
    ctx.services.ensure_persistent_checkpointer_response = AsyncMock(return_value=None)

    await team_handlers.handle_team_delete(ctx)

    response = ctx.sink.send_wire.await_args.args[0]
    if deleted_sessions is None:
        assert response.ok is False
        assert response.payload["code"] == "CONFLICT"
        cleanup_memory.assert_not_awaited()
    else:
        assert response.ok is True
        assert response.payload["session_ids"] == deleted_sessions
        cleanup_memory.assert_awaited_once()
    if deleted_sessions:
        stop_runtime.assert_awaited_once()
        assert stop_runtime.await_args.kwargs["session_id"] == "session_b"
        delete_runtime.assert_awaited_once_with(
            team_name=runtime_b, session_ids=["session_b"], force=True,
        )
    else:
        stop_runtime.assert_not_awaited()
        delete_runtime.assert_not_awaited()
    remaining = binding_store.get("team_a").session_ids
    assert set(remaining) == {"session_a", "session_b", "session_legacy"} - set(deleted_sessions or ())
    assert entity_file.read_text(encoding="utf-8") == "shared catalog"
    assert (sessions_root / "session_a" / "history.txt").read_text(encoding="utf-8") == "alice"
    assert (sessions_root / "session_b").exists() is (not deleted_sessions)
    assert (sessions_root / "session_legacy" / "history.txt").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_session_exists", [True, False])
async def test_team_delete_keeps_memory_when_session_ownership_cannot_be_verified(
    agent_home, tmp_path, monkeypatch, legacy_session_exists,
):
    from jiuwenswarm.server.handlers import team as team_handlers
    from jiuwenswarm.server.runtime.team_binding_store import TeamBindingStore
    from jiuwenswarm.server.runtime.team_entity_store import TeamEntityStore

    sessions_root = _sessions_root(tmp_path)
    binding_store = TeamBindingStore(tmp_path / "bindings.json")
    binding_store.create(team_name="team_a", template_id="preset")
    binding_store.bind_session(team_name="team_a", session_id="session_legacy")
    entity_store = TeamEntityStore(agent_home / ".agent_teams")
    entity_file = entity_store.entity_path("team_a")
    entity_file.parent.mkdir(parents=True)
    entity_file.write_text("shared catalog", encoding="utf-8")
    legacy_dir = sessions_root / "session_legacy"
    if legacy_session_exists:
        legacy_dir.mkdir()
        (legacy_dir / "metadata.json").write_text(json.dumps({
            "mode": "team", "team_name": "team_a", "user_id": "",
        }), encoding="utf-8")
        (legacy_dir / "history.txt").write_text("legacy history", encoding="utf-8")
    tenant_token = scope._tenant_token(sessions_root)
    user_token = scope._user_token("owner")
    memory_dir = scope.shared_team_memory_dir("team_a", tenant_token, user_token)
    assert memory_dir is not None
    memory_dir.mkdir(parents=True)
    memory_file = memory_dir / scope.TEAM_MEMORY_FILENAME
    memory_file.write_text("shared memory", encoding="utf-8")

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.team_binding_store.get_team_binding_store", lambda: binding_store,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.team_entity_store.get_team_entity_store", lambda: entity_store,
    )
    monkeypatch.setattr(team_handlers, "_sessions_dir_for_request", lambda _: sessions_root)
    monkeypatch.setattr(team_handlers, "encode_agent_response_for_wire", lambda response, **_: response)
    ctx = MagicMock()
    ctx.request = SimpleNamespace(
        params={"team_name": "team_a", "mode": "team"},
        metadata={"user_id": "owner"},
        request_id="delete-team",
        channel_id="officeclaw",
    )
    ctx.sink.send_wire = AsyncMock()

    await team_handlers.handle_team_delete(ctx)

    ctx.sink.send_wire.assert_awaited_once()
    response = ctx.sink.send_wire.await_args.args[0]
    assert response.ok is False
    assert response.payload["code"] == "CONFLICT"
    assert "ownership" in response.payload["error"]
    assert binding_store.get("team_a").session_ids == ("session_legacy",)
    assert entity_file.read_text(encoding="utf-8") == "shared catalog"
    assert scope.shared_team_memory_dir("team_a", tenant_token, user_token) == memory_dir
    assert memory_file.read_text(encoding="utf-8") == "shared memory"
    if legacy_session_exists:
        assert (legacy_dir / "history.txt").read_text(encoding="utf-8") == "legacy history"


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
    binding_store.get.return_value = SimpleNamespace(team_name="team_a", session_ids=())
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
    binding_store.get.return_value = SimpleNamespace(team_name="team_a", session_ids=())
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
        wrapper = extractor.run_team_memory_extraction
        assert wrapper is not fake
        assert scope.install_team_memory_extraction_lock() is True
        assert extractor.run_team_memory_extraction is wrapper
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
        scope._reset_extraction_patch_for_tests()
    assert extractor.run_team_memory_extraction is fake



def _memory_file_for(logical_team: str) -> Path:
    shared = scope.shared_team_memory_dir(logical_team, "tenant", "user")
    shared.mkdir(parents=True, exist_ok=True)
    path = shared / scope.TEAM_MEMORY_FILENAME
    path.write_text("shared memory", encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_session_reset_keeps_shared_team_memory(agent_home, tmp_path):
    from jiuwenswarm.server import agent_ws_server as mod
    from jiuwenswarm.server.handlers import team as team_handlers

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
    from jiuwenswarm.server.handlers import team as team_handlers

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
    sessions_root = _sessions_root(tmp_path)
    tenant = scope._tenant_token(sessions_root)
    user = scope._user_token("u1")
    old_dir = scope.shared_team_memory_dir("team_a", tenant, user)
    assert old_dir is not None
    old_dir.mkdir(parents=True)
    (old_dir / scope.TEAM_MEMORY_FILENAME).write_text("old", encoding="utf-8")

    original_bump = scope._bump_generation
    event_loop_thread = threading.get_ident()
    new_file = None

    def _bump_and_publish_new_generation(state_path):
        nonlocal new_file
        assert threading.get_ident() != event_loop_thread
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


@pytest.mark.asyncio
async def test_cancelled_memory_delete_keeps_lock_until_file_cleanup_finishes(
    agent_home, tmp_path, monkeypatch,
):
    sessions_root = _sessions_root(tmp_path)
    metadata = {"user_id": "owner"}
    owner = scope.resolve_team_memory_owner(request_metadata=metadata, sessions_root=sessions_root)
    assert owner is not None
    old_dir = scope.shared_team_memory_dir("team_a", *owner)
    assert old_dir is not None
    old_dir.mkdir(parents=True)
    file_lock = scope._async_lock_for(str(old_dir.resolve()))
    original_bump = scope._bump_generation
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    finish = threading.Event()

    def wait_before_bump(path):
        loop.call_soon_threadsafe(started.set)
        assert finish.wait(timeout=5)
        return original_bump(path)

    monkeypatch.setattr(scope, "_bump_generation", wait_before_bump)
    deletion = asyncio.create_task(scope.delete_shared_team_memory_dir(
        logical_team_name="team_a", request_metadata=metadata, sessions_root=sessions_root,
    ))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        deletion.cancel()
        await asyncio.sleep(0)
        assert file_lock.locked()
        assert not deletion.done()
    finally:
        finish.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(deletion, timeout=5)
    assert not file_lock.locked()
    assert not old_dir.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_state", ["{", "[]", '{"generation": -1}'])
async def test_invalid_generation_does_not_reuse_or_delete_gen_zero(
    agent_home, tmp_path, monkeypatch, invalid_state,
):
    sessions_root = _sessions_root(tmp_path)
    metadata = {"user_id": "owner"}
    owner = scope.resolve_team_memory_owner(request_metadata=metadata, sessions_root=sessions_root)
    assert owner is not None
    old_dir = scope.shared_team_memory_dir("team_a", *owner)
    assert old_dir is not None
    old_dir.mkdir(parents=True)
    old_file = old_dir / scope.TEAM_MEMORY_FILENAME
    old_file.write_text("stale", encoding="utf-8")
    guard = scope._generation_guard(old_dir)
    assert guard is not None
    state_path, _ = guard
    state_path.parent.mkdir(parents=True)
    state_path.write_text(invalid_state, encoding="utf-8")

    monkeypatch.setattr(scope, "_get_session_metadata", lambda *_: metadata)
    spec = _make_spec()
    assert scope.apply_shared_team_memory_dir(
        spec, session_id="s1", logical_team_name="team_a", runtime_team_name="team_a_s1",
        request_metadata=metadata, sessions_root=sessions_root,
    ) is None
    assert spec.memory.team_memory_dir is None

    extraction = AsyncMock()
    assert await scope.run_serialized_team_memory_operation(old_dir, extraction) is None
    extraction.assert_not_awaited()
    assert await scope.delete_shared_team_memory_dir(
        logical_team_name="team_a", request_metadata=metadata, sessions_root=sessions_root,
    ) == scope.MEMORY_DELETE_FAILED
    assert state_path.read_text(encoding="utf-8") == invalid_state
    assert old_file.read_text(encoding="utf-8") == "stale"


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
    binding_store.get.return_value = SimpleNamespace(team_name="team_a", session_ids=())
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
    binding_store.get.return_value = SimpleNamespace(session_ids=("sess_1",))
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
        return_value={"team_name": "team_a", "user_id": "u1"},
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
    ctx.services.ensure_persistent_checkpointer_response.assert_awaited_once_with(request)
    cleanup.assert_awaited_once()
    # The failure-prone step must run before stopping runtimes or deleting
    # conversation history.
    stop_runtime.assert_not_awaited()
    delete_agent_team.assert_not_awaited()
    assert session_dir.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("memory_tenant", "params_user_id", "should_delete"),
    [
        ("tenant_a", None, False),
        ("tenant_a", "owner", False),
        ("tenant_b", None, True),
        (None, None, True),
    ],
)
async def test_team_delete_without_routing_identity(
    agent_home, tmp_path, memory_tenant, params_user_id, should_delete,
):
    from jiuwenswarm.server.handlers import team as team_handlers

    sessions_root = _sessions_root(tmp_path)
    memory_file = None
    if memory_tenant:
        memory_root = _sessions_root(tmp_path, memory_tenant)
        target = scope.shared_team_memory_dir(
            "team_a", scope._tenant_token(memory_root), scope._user_token("owner")
        )
        assert target is not None
        target.mkdir(parents=True)
        memory_file = target / scope.TEAM_MEMORY_FILENAME
        memory_file.write_text("memory", encoding="utf-8")
    params = {"team_name": "team_a", "mode": "team"}
    if params_user_id:
        params["user_id"] = params_user_id
    request = SimpleNamespace(
        params=params,
        request_id="req-delete-params",
        channel_id="officeclaw",
        metadata={},
    )
    ctx = MagicMock()
    ctx.request = request
    ctx.sink.send_wire = AsyncMock()
    binding_store = MagicMock()
    binding_store.get.return_value = SimpleNamespace(team_name="team_a", session_ids=())
    entity_store = MagicMock()
    entity_store.exists.return_value = True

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
        team_handlers, "encode_agent_response_for_wire", side_effect=lambda resp, **_: resp,
    ):
        await team_handlers.handle_team_delete(ctx)

    response = ctx.sink.send_wire.await_args.args[0]
    assert response.ok is should_delete
    assert response.payload["deleted"] is should_delete
    if should_delete:
        entity_store.delete_team_directory.assert_called_once_with("team_a")
        binding_store.delete.assert_called_once_with("team_a")
    else:
        assert response.payload["reason"] == "TEAM_MEMORY_IDENTITY_REQUIRED"
        assert response.payload["team_memory_deleted"] is False
        entity_store.delete_team_directory.assert_not_called()
        binding_store.delete.assert_not_called()
    if memory_file is not None:
        assert memory_file.read_text(encoding="utf-8") == "memory"


@pytest.mark.asyncio
async def test_first_shared_load_and_ownerless_delete_use_the_same_tenant_gate(
    agent_home, tmp_path, monkeypatch,
):
    sessions_root = _sessions_root(tmp_path)
    metadata = {"user_id": "owner"}
    monkeypatch.setattr(scope, "_get_session_metadata", lambda *_: metadata)
    monkeypatch.setattr(scope, "LIFECYCLE_LOAD_TIMEOUT_SECONDS", 0.05)
    arguments = {
        "session_id": "s1",
        "logical_team_name": "team_a",
        "runtime_team_name": "team_a_s1",
        "request_metadata": metadata,
        "sessions_root": sessions_root,
    }
    with scope.shared_team_memory_lifecycle(
        "team_a", None, deleting=True, sessions_root=sessions_root,
    ):
        assert await asyncio.to_thread(scope.apply_shared_team_memory_dir, _make_spec(), **arguments) is None

    shared = await asyncio.to_thread(scope.apply_shared_team_memory_dir, _make_spec(), **arguments)
    assert shared is not None
    assert not (Path(shared) / scope.TEAM_MEMORY_FILENAME).exists()
    with pytest.raises(scope.TeamMemoryLifecycleError, match="Retry with the owner's identity"):
        with scope.shared_team_memory_lifecycle(
            "team_a", None, deleting=True, sessions_root=sessions_root,
        ):
            pytest.fail("delete must not pass the tenant gate before the first extraction")


@pytest.mark.asyncio
async def test_team_spec_retries_lifecycle_lock_without_blocking_loop(
    agent_home, tmp_path, monkeypatch,
):
    import portalocker

    sessions_root = _sessions_root(tmp_path)
    metadata = {"user_id": "u1"}
    owner = scope.resolve_team_memory_owner(
        request_metadata=metadata, sessions_root=sessions_root,
    )
    _install_spec_loader(monkeypatch, {"sess_1": ("team_a", "team_a_sess_1")})
    monkeypatch.setattr(scope, "_get_session_metadata", lambda *_: metadata)
    monkeypatch.setattr("jiuwenswarm.agents.swarm.enrich_team_spec_for_swarm", lambda *_, **__: None)
    manager = TeamManager()
    monkeypatch.setattr(manager, "_ensure_postgresql_for_leader", AsyncMock())
    monkeypatch.setattr(manager, "apply_team_plan_mode", lambda *_, **__: None)
    loop = asyncio.get_running_loop()
    contended = asyncio.Event()
    lock = portalocker.Lock._get_lock

    def signal_contention(self, file_handle):
        try:
            return lock(self, file_handle)
        except portalocker.exceptions.LockException:
            loop.call_soon_threadsafe(contended.set)
            raise

    monkeypatch.setattr(portalocker.Lock, "_get_lock", signal_contention)
    with scope.shared_team_memory_lifecycle("team_a", owner, deleting=True):
        load = asyncio.create_task(manager.get_swarm_enriched_team_spec(
            "sess_1", mode="team", request_metadata=metadata,
            config_base={}, sessions_root=sessions_root,
        ))
        await asyncio.wait_for(contended.wait(), timeout=5)
        pending_while_locked = not load.done()

    spec = await asyncio.wait_for(load, timeout=5)
    assert pending_while_locked
    assert spec.team_name == "team_a_sess_1"
    assert spec.memory.team_memory_dir


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime_cleanup_succeeds", [True, False])
async def test_team_delete_fences_memory_load_and_reports_partial_cleanup(
    agent_home, tmp_path, monkeypatch, runtime_cleanup_succeeds
):
    from openjiuwen.agent_teams import paths

    from jiuwenswarm.server.handlers import team as team_handlers

    sessions_root = _sessions_root(tmp_path)
    session_dir = sessions_root / "sess_1"
    session_dir.mkdir()
    history = session_dir / "history.txt"
    history.write_text("history", encoding="utf-8")
    metadata = {"user_id": "u1"}
    (session_dir / "metadata.json").write_text(json.dumps({
        **metadata, "team_name": "team_a", "mode": "team", "runtime_team_name": "team_a_sess_1",
    }), encoding="utf-8")
    monkeypatch.setattr(scope, "LIFECYCLE_LOAD_TIMEOUT_SECONDS", 0.05)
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
        spec = _make_spec()
        assert await asyncio.to_thread(scope.apply_shared_team_memory_dir, spec, **arguments) is None
        assert not spec.memory.team_memory_dir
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
