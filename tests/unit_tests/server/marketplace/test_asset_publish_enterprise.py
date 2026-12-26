# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Ordinary Skill backend selection, identity and shared package boundaries."""

import asyncio
from pathlib import Path
import sqlite3
import stat
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.enterprise.tenant.tenant_paths import build_tenant_key
from jiuwenswarm.server.runtime.marketplace import asset_publish_artifacts as artifacts
from jiuwenswarm.server.runtime.marketplace.asset_publish_api import AssetPublishAPI, PublishAPIError
from jiuwenswarm.server.runtime.marketplace.asset_publish_models import PublishIdentity
from jiuwenswarm.server.runtime.marketplace.asset_publish_service import AssetPublishService
from jiuwenswarm.server.runtime.marketplace.asset_publish_store import PublishStoreError


_TENANT = "c" * 32
_OWNER = "d3284f84-95c3-4388-a29e-d74ec86163b8"
_URL = "https://hub.example.com"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["keycloak", "gitcode"])
async def test_personal_keeps_local_storage(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    server = AssetPublishAPI(tmp_path, auth_mode=mode, hub_url=_URL)
    try:
        await server.start()
        assert (server.root / "publish.sqlite").is_file()
        assert (server.root / "scope.key").is_file()
        assert server._shared_service is None
    finally:
        await server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("failure", "code"), [
    (PublishStoreError("invalid_record"), "invalid_record"),
    (sqlite3.OperationalError("private detail"), "PUBLISH_UNAVAILABLE"),
    (OSError("private detail"), "PUBLISH_UNAVAILABLE"),
])
async def test_personal_startup_failure_is_translated_and_retryable(tmp_path, monkeypatch, caplog, failure, code):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    server = AssetPublishAPI(tmp_path, hub_url=_URL)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(server.store, "recover_interrupted", Mock(side_effect=failure))
            with pytest.raises(PublishAPIError, match=f"^{code}$"):
                await server.call("local_status", {"kind": "skill", "local_id": "demo"}, gateway_user=_OWNER)
            with pytest.raises(PublishAPIError, match=f"^{code}$"):
                await server.start()
        assert "private detail" not in caplog.text
        await server.start()
        assert server.service._started
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_enterprise_selection_rejects_default_tenant_and_parameters_before_storage(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    state = tmp_path / "legacy"
    server = AssetPublishAPI(state, auth_mode="keycloak", hub_url=_URL)
    params = {"kind": "skill", "local_id": "demo"}
    try:
        await server.start()
        for field in ("tenant_key", "iam_user_id", "owner_hash", "workspace_id", "auth_mode", "path"):
            with pytest.raises(PublishAPIError, match="INVALID_PARAMETERS"):
                await server.call("describe", {**params, field: "forged"}, iam_owner=_OWNER, gateway_user=_OWNER)
        with pytest.raises(PublishAPIError, match="AUTH_REQUIRED"):
            await server.call("describe", params, iam_owner=None, gateway_user=_OWNER)
        for key in (None, "", build_tenant_key(), "not-a-tenant"):
            monkeypatch.setattr(TenantContext, "current_tenant_key", lambda: key)
            with pytest.raises(PublishAPIError, match="AUTH_REQUIRED"):
                await server.call("describe", params, iam_owner=_OWNER, gateway_user=_OWNER)
        assert server._shared_service is None and not state.exists()
    finally:
        await server.close()


def test_enterprise_rejects_default_gitcode_mode_before_storage(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    state = tmp_path / "legacy"
    with pytest.raises(PublishAPIError, match="AUTH_MODE_UNSUPPORTED"):
        AssetPublishAPI(state, hub_url=_URL)
    assert not state.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["agent_template", "agent_group", "skillpack", "app", "plugin", "system_plugin", "mcp"])
async def test_enterprise_denies_unavailable_kinds_before_storage(tmp_path, monkeypatch, kind):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    state = tmp_path / "legacy"
    server = AssetPublishAPI(state, auth_mode="keycloak", hub_url=_URL)
    backend = AsyncMock(side_effect=AssertionError("unexpected database access"))
    monkeypatch.setattr(server, "_skill_backend", backend)
    try:
        await server.start()
        for method in ("describe", "prepare", "records", "local_status", "commit", "status"):
            params = {"kind": kind, "local_id": "demo"}
            if method in ("commit", "status"):
                params["draft_id" if method == "commit" else "operation_id"] = "skill-db-" + "a" * 32
            with pytest.raises(PublishAPIError, match="INVALID_KIND"):
                await server.call(method, params, iam_owner=_OWNER, gateway_user=_OWNER)
        backend.assert_not_awaited()
        assert not state.exists()
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_enterprise_rejects_legacy_ids_without_probing_existing_files(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    state = tmp_path / "legacy"
    old = state / "keycloak"
    old.mkdir(parents=True)
    for name in ("publish.sqlite", "scope.key"):
        (old / name).write_bytes(b"untouched")
    original_stat = Path.stat

    def forbid_legacy_stat(path: Path, *, follow_symlinks: bool = True):
        if path.is_relative_to(state):
            pytest.fail("enterprise publishing probed legacy storage")
        return original_stat(path, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", forbid_legacy_stat)
    server = AssetPublishAPI(state, auth_mode="keycloak", hub_url=_URL)
    try:
        with TenantContext.scoped(_TENANT, user_id=_OWNER):
            for method, key in (("commit", "draft_id"), ("status", "operation_id")):
                for identifier in ("a" * 32, "skill-db-bad", "skillpack-old"):
                    with pytest.raises(PublishAPIError, match="not_found"):
                        await server.call(method, {key: identifier}, iam_owner=_OWNER, gateway_user=_OWNER)
        assert server._shared_service is None
        assert all((old / name).read_bytes() == b"untouched" for name in ("publish.sqlite", "scope.key"))
    finally:
        await server.close()


@pytest.fixture
def publish_startup(monkeypatch):
    from jiuwenswarm.server.app_agentserver import _start_skill_publish_before_traffic
    from jiuwenswarm.server.runtime.marketplace import asset_publish_tables as tables

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", "keycloak")
    return _start_skill_publish_before_traffic, tables


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["gitcode", "invalid"])
async def test_publish_startup_reports_auth_mode_before_database_access(publish_startup, monkeypatch, caplog, mode):
    start, tables = publish_startup
    monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", mode)
    initialize = AsyncMock()
    monkeypatch.setattr(tables, "initialize_publish_tables", initialize)
    await start()
    initialize.assert_not_awaited()
    assert "TEAM_SKILLS_HUB_AUTH_MODE=keycloak" in caplog.text
    assert "GATEWAY_DB_NAME" not in caplog.text


@pytest.mark.asyncio
async def test_publish_startup_distinguishes_schema_and_connection_failures(publish_startup, monkeypatch, caplog):
    from sqlalchemy.exc import OperationalError

    start, tables = publish_startup
    initialize = AsyncMock(side_effect=[
        tables.PublishSchemaError("missing publish table"),
        OperationalError("private SQL", {}, Exception(1045, "private credentials")),
    ])
    monkeypatch.setattr(tables, "initialize_publish_tables", initialize)
    await start()
    assert "schema" in caplog.text and "MariaDB upgrade guide" in caplog.text
    caplog.clear()
    await start()
    assert "GATEWAY_DB_NAME" in caplog.text and "errno=1045" in caplog.text
    assert "schema unavailable" not in caplog.text
    assert "private" not in caplog.text


@pytest.mark.asyncio
async def test_publish_startup_logs_only_stack_locations_for_unexpected_errors(publish_startup, monkeypatch, caplog):
    start, tables = publish_startup
    handler = SimpleNamespace(
        database="test", connect=AsyncMock(), disconnect=AsyncMock(),
        init_table=AsyncMock(side_effect=TypeError("private exception detail")),
    )
    monkeypatch.setattr(tables, "publish_handler", lambda: handler)
    monkeypatch.setattr(tables, "fetch_all", AsyncMock(return_value=[]))
    monkeypatch.setattr(tables, "fetch_one", AsyncMock(return_value={"eng": "InnoDB", "charset_name": "utf8mb4"}))
    await start()
    handler.disconnect.assert_awaited_once()
    assert "TypeError" in caplog.text and "ensure_publish_tables" in caplog.text
    assert "private exception detail" not in caplog.text
    assert "GATEWAY_DB_NAME" not in caplog.text and "DDL failed" not in caplog.text


@pytest.mark.asyncio
async def test_enterprise_database_connection_failure_is_explicit(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.marketplace import asset_publish_mariadb_store as store

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    connection = SimpleNamespace(connect=AsyncMock(side_effect=OSError("private detail")), disconnect=AsyncMock())
    monkeypatch.setattr(store, "publish_handler", lambda: connection)
    state = tmp_path / "legacy"
    server = AssetPublishAPI(state, auth_mode="keycloak", hub_url=_URL)
    try:
        with TenantContext.scoped(_TENANT, user_id=_OWNER):
            with pytest.raises(PublishAPIError, match="^PUBLISH_UNAVAILABLE$"):
                await server.call("records", {"kind": "skill", "local_id": "demo"},
                                  iam_owner=_OWNER, gateway_user=_OWNER)
        connection.connect.assert_awaited_once()
        assert not state.exists()
    finally:
        await server.close()


@pytest.mark.parametrize("relative", [
    "../artifact.zip", "/etc/file", "publish-123/artifact.zip", "a" * 32 + "/artifact.zip",
])
def test_reject_other_paths_even_if_they_are_inside_the_tenant(relative):
    with pytest.raises(PublishStoreError, match="invalid_artifact"):
        artifacts.artifact_path(_TENANT, "b" * 32, relative)


def test_shared_cleanup_checks_tenant_and_defers_root_errors(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(artifacts, "get_agent_workspace_dir", lambda key: tmp_path / key)
    service = AssetPublishService(SimpleNamespace(shared=True), None, None, None)
    draft_id = "d" * 32
    path = artifacts.artifact_path(_TENANT, draft_id, f"{draft_id}/artifact.zip")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"archive")
    with TenantContext.scoped("e" * 32, user_id=_OWNER):
        service._remove_artifact(path)
    assert "root mismatch" in caplog.text
    with TenantContext.scoped(_TENANT, user_id=_OWNER):
        with monkeypatch.context() as patch:
            patch.setattr(artifacts, "package_root", Mock(side_effect=OSError(str(path))))
            service._remove_artifact(path)
        assert "cleanup deferred" in caplog.text
        assert str(path) not in caplog.text
        assert path.read_bytes() == b"archive"
        service._remove_artifact(path)
    assert not path.parent.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [False, PublishStoreError("not_found")])
async def test_renewal_stops_when_ownership_or_identifier_is_invalid(monkeypatch, result):
    from jiuwenswarm.server.runtime.marketplace import asset_publish_mariadb_store as shared

    monkeypatch.setattr(shared, "HEARTBEAT_SECONDS", 0.001)
    monkeypatch.setattr(shared, "publish_handler", lambda: None)
    store = shared.MariaDBPublishStore()
    update = AsyncMock(side_effect=[result])
    monkeypatch.setattr(store, "_owned_update", update)
    owner = shared.SkillScope(_TENANT, _OWNER, _URL)
    await asyncio.wait_for(store.renew(owner, "skill-db-" + "a" * 32, asyncio.Event()), timeout=1)
    update.assert_awaited_once()


def test_draft_symlink_cannot_redirect_upload_or_cleanup(tmp_path, monkeypatch):
    tenant = tmp_path / "workspace"
    root = tenant / "uploads" / "publishing"
    root.mkdir(parents=True)
    target = tmp_path / "another-tenant"
    target.mkdir()
    foreign = target / "artifact.zip"
    foreign.write_bytes(b"must survive")
    draft_id = "b" * 32
    link = root / draft_id
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Creating a directory symlink requires local privileges")
    monkeypatch.setattr(artifacts, "get_agent_workspace_dir", lambda key: tenant)
    with pytest.raises(PublishStoreError, match="artifact_changed"):
        artifacts.artifact_path(_TENANT, draft_id, f"{draft_id}/artifact.zip")
    with pytest.raises(PublishStoreError, match="artifact_changed"):
        artifacts.remove_skill_artifact(link / "artifact.zip")
    assert foreign.read_bytes() == b"must survive"


@pytest.fixture
def group_fs(tmp_path, monkeypatch):
    """Simulate POSIX descriptors on Windows, including an inherited supplemental GID."""
    root = tmp_path / "uploads" / "publishing"
    root.mkdir(parents=True)
    source = tmp_path / "demo"
    source.mkdir()
    (source / "SKILL.md").write_text("---\nname: demo\ndescription: Demo\n---\nbody\n", encoding="utf-8")
    modes, groups = {root: 0o770}, {root: 20000}
    real_stat = Path.lstat

    def inspect_mode(path):
        info = real_stat(path)
        return SimpleNamespace(
            st_mode=stat.S_IFMT(info.st_mode) | modes.get(path, 0o755), st_nlink=1,
            st_uid=10001, st_gid=groups.get(path, 10000),
        )

    posix = SimpleNamespace(
        name="posix", getegid=lambda: 10000, geteuid=lambda: 10001, getgroups=lambda: [20000],
        O_RDONLY=0, O_NOFOLLOW=1, O_NONBLOCK=2, O_DIRECTORY=4,
        open=lambda path, flags, mode: path, close=lambda fd: None, fstat=inspect_mode,
        fchmod=lambda fd, mode: modes.update({fd: mode}),
        fchown=lambda fd, uid, gid: groups.update({fd: gid}),
    )
    monkeypatch.setattr(artifacts, "os", posix)
    monkeypatch.setattr(Path, "lstat", lambda p: inspect_mode(p) if p in modes else real_stat(p))

    def build():
        return artifacts.build_skill_artifact(
            source, PublishIdentity("skill", "demo", "1.0.0"), {"description": "Demo"}, root,
        )

    return SimpleNamespace(root=root, modes=modes, groups=groups, posix=posix, build=build)


@pytest.mark.parametrize("mode", [0o700, 0o755, 0o775, 0o770, 0o2770])
def test_only_completed_package_is_exposed_to_configured_group(group_fs, mode):
    root, modes = group_fs.root, group_fs.modes
    modes[root] = mode
    group = mode in (0o770, 0o2770)
    package = group_fs.build()
    path = package.artifact_path
    assert len(path.parent.name) == 32 and list(path.parent.iterdir()) == [path]
    assert modes[path] == (0o640 if group else 0o600)
    assert modes[path.parent] == (0o2770 if group else 0o700)
    assert modes[root] == (0o2770 if group else mode) and root.parent not in modes
    if group:
        assert group_fs.groups[path] == group_fs.groups[path.parent] == 20000
    artifacts.remove_skill_artifact(path)
    assert not path.parent.exists() and root.is_dir()


def test_non_owner_can_prepare_under_existing_group_root(group_fs):
    group_fs.posix.geteuid = lambda: 10002
    path = group_fs.build().artifact_path
    assert group_fs.modes[group_fs.root] == 0o770
    assert group_fs.modes[path.parent] == 0o2770 and group_fs.modes[path] == 0o640


@pytest.mark.parametrize("existing_uploads", [True, False])
def test_inherit_supplementary_group_without_sgid(group_fs, existing_uploads):
    root = group_fs.root
    root.rmdir()
    if not existing_uploads:
        root.parent.rmdir()
    parent = root.parent if existing_uploads else root.parent.parent
    group_fs.modes[parent] = 0o770
    group_fs.groups[parent] = 20000
    path = group_fs.build().artifact_path
    assert group_fs.modes[parent] == 0o770
    for directory in (root, path.parent):
        assert group_fs.modes[directory] == 0o2770 and group_fs.groups[directory] == 20000
    assert group_fs.modes[path] == 0o640 and group_fs.groups[path] == 20000


@pytest.mark.parametrize("failure", ["not_member", "draft", "archive", "sgid"])
def test_untrusted_group_or_ignored_permissions_cannot_publish(group_fs, failure):
    if failure == "not_member":
        group_fs.posix.getgroups = lambda: []
    elif failure == "sgid":
        group_fs.posix.fchmod = lambda fd, mode: group_fs.modes.update({fd: mode & 0o777})
    else:
        def partial_chgrp(fd, uid, gid):
            if fd.is_dir() != (failure == "draft"):
                group_fs.groups[fd] = gid

        group_fs.posix.fchown = partial_chgrp
    with pytest.raises(PublishStoreError, match="artifact_unavailable"):
        group_fs.build()
    assert not list(group_fs.root.iterdir())
