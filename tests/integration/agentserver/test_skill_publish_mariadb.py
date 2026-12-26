# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Opt-in tests for a disposable, loopback-only MariaDB with database creation privileges."""

import asyncio
import hashlib
from itertools import chain, repeat
import os
from pathlib import Path
import re
import secrets
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from sqlalchemy.exc import TimeoutError as PoolTimeout

from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.server.runtime.marketplace.asset_publish_api import AssetPublishAPI, PublishAPIError
from jiuwenswarm.server.runtime.marketplace.asset_publish_models import PublishResult


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        not os.getenv("SKILL_TEST_MARIADB_PORT") or not os.getenv("SKILL_TEST_MARIADB_PASSWORD"),
        reason="Requires an isolated MariaDB. See docs/en/skill-publish-mariadb.md.",
    ),
]
_OWNER = "d3284f84-95c3-4388-a29e-d74ec86163b8"
_RESOURCE = {"kind": "skill", "local_id": "demo"}
_URL = "https://hub.example.com"
_AUTH = {"oauth_provider": "keycloak", "access_token": "synthetic-keycloak-token"}


@pytest.fixture
def database(monkeypatch, tmp_path):
    import pymysql
    from sqlalchemy.orm import declarative_base
    from openjiuwen_runtime.foundation.db import sqlalchemy_handler
    from jiuwenswarm.common import paths

    # A fresh DB represents a fresh deployment with its own ORM registry.
    monkeypatch.setattr(sqlalchemy_handler, "Base", declarative_base())
    name = "skill_test_" + secrets.token_hex(6)
    port = int(os.environ["SKILL_TEST_MARIADB_PORT"])
    password = os.environ["SKILL_TEST_MARIADB_PASSWORD"]
    admin = pymysql.connect(host="127.0.0.1", port=port, user="root", password=password, autocommit=True)
    with admin.cursor() as cursor:
        cursor.execute(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4")
        try:
            admin.select_db(name)
            monkeypatch.setenv("GATEWAY_DB_TYPE", "mariadb")
            monkeypatch.setenv("GATEWAY_DB_NAME", name)
            monkeypatch.setenv("GATEWAY_DB_HOST", "127.0.0.1")
            monkeypatch.setenv("GATEWAY_DB_PORT", str(port))
            monkeypatch.setenv("GATEWAY_DB_USER", "root")
            monkeypatch.setenv("GATEWAY_DB_PASSWORD", password)
            monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
            monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", "keycloak")
            monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", _URL)
            monkeypatch.setattr(paths, "get_profile_data_dir", lambda: tmp_path)
            with TenantContext.scoped("a" * 32, user_id=_OWNER):
                skill = paths.get_agent_skills_dir() / "demo"
                skill.mkdir(parents=True)
                (skill / "SKILL.md").write_text(
                    "---\nname: demo\ndescription: Demo skill\n---\nbody\n", encoding="utf-8",
                )
                yield cursor
        finally:
            cursor.execute(f"DROP DATABASE `{name}`")
    admin.close()


async def _publish(api, method, params, owner=_OWNER):
    return await api.call(method, params, iam_owner=owner, gateway_user=owner)


async def _rpc(api, method, params):
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.server.management.assets import AssetsManagement

    host = SimpleNamespace(_get_asset_publish_api=AsyncMock(return_value=api))
    request = AgentRequest(
        request_id="test-request", channel_id="web", user_id=_OWNER, req_method=method,
        params={**params, "_auth_mode": "keycloak", "_publish_owner": {"iam_user_id": _OWNER}},
    )
    return await AssetsManagement(host).publish(request, None, trusted_ipc=True)


async def _prepare(api, version="1.0.0"):
    return await _publish(api, "prepare", {
        **_RESOURCE,
        "metadata": {"asset_name": "demo", "version": version, "description": "Demo"},
    })


def _submission(draft, request_id="client-1"):
    return {"draft_id": draft["draft_id"], "request_id": request_id, "auth": _AUTH}


@pytest_asyncio.fixture
async def replicas(database, tmp_path):
    from jiuwenswarm.server.runtime.marketplace.asset_publish_tables import initialize_publish_tables

    await initialize_publish_tables()
    publisher = SimpleNamespace(publish=AsyncMock())
    servers = [
        AssetPublishAPI(tmp_path / f"old-{i}", publisher=publisher, hub_url=_URL, auth_mode="keycloak")
        for i in range(3)
    ]
    try:
        yield (*servers, publisher)
    finally:
        for server in servers:
            await server.close()


async def test_cross_instance_retry_isolation_and_recovery(replicas, database, tmp_path):
    from jiuwenswarm.common.paths import get_agent_workspace_dir
    from jiuwenswarm.enterprise.capabilities.workspace.service import WorkspaceService

    a, b, c, publisher = replicas
    workspace = get_agent_workspace_dir()
    session_upload = workspace.parent / "sessions" / "web_1" / "uploads" / "demo.zip"
    session_upload.parent.mkdir(parents=True)
    session_upload.write_bytes(b"original attachment, not an installation snapshot")
    entered = asyncio.Event()
    release = asyncio.Event()

    async def upload(request, *, auth):
        assert hashlib.sha256(request.artifact_path.read_bytes()).hexdigest() == draft["artifact_sha256"]
        entered.set()
        await release.wait()
        return PublishResult("asset-1", request.identity, "pending_moderation", "public", False)

    publisher.publish.side_effect = upload
    defaults = await _publish(a, "describe", _RESOURCE)
    assert defaults["defaults"]["asset_name"] == "demo"
    draft = await _prepare(a)
    assert draft["draft_id"].startswith("skill-db-")
    await a.close()
    archive, = tmp_path.rglob("artifact.zip")
    assert archive.is_file()
    assert archive.parts[-5:] == (
        "workspace", "uploads", "publishing", draft["draft_id"].removeprefix("skill-db-"), "artifact.zip",
    )
    assert session_upload.read_bytes() != archive.read_bytes()
    tenant = workspace.parent.parent
    deletions = WorkspaceService(tenant_root=tenant).delete_entries([
        "agent/sessions/web_1/uploads", "agent/workspace/uploads",
        "agent/workspace/uploads/publishing", archive.relative_to(tenant).as_posix(),
    ])
    assert [item["ok"] for item in deletions["results"]] == [True, False, False, False]
    assert not session_upload.exists() and archive.exists()
    (workspace / "skills" / "demo" / "SKILL.md").write_text("changed after prepare", encoding="utf-8")
    with TenantContext.scoped("b" * 32):
        with pytest.raises(PublishAPIError, match="not_found"):
            await _publish(b, "commit", _submission(draft))
    with pytest.raises(PublishAPIError, match="not_found"):
        await _publish(b, "commit", _submission(draft), owner="another-owner")
    op = await _publish(b, "commit", _submission(draft))
    await asyncio.wait_for(entered.wait(), 4)
    query = {"operation_id": op["operation_id"]}
    assert (await _publish(c, "status", query))["execution_status"] == "uploading"
    assert archive.exists()
    replay, alias = await asyncio.gather(
        _publish(c, "commit", _submission(draft)),
        _publish(b, "commit", _submission(draft, "second")),
    )
    assert replay["operation_id"] == alias["operation_id"] == op["operation_id"]
    (workspace / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Another snapshot\n---\nbody\n", encoding="utf-8",
    )
    other = await _prepare(c)
    with pytest.raises(PublishAPIError, match="request_conflict"):
        await _publish(c, "commit", _submission(other))
    with pytest.raises(PublishAPIError, match="target_conflict"):
        await _publish(c, "commit", _submission(other, "another"))
    release.set()
    await b._shared_service.wait_idle()
    status = await _publish(c, "status", query)
    assert status["execution_status"] == "completed"
    assert status["result"]["publish_result"] == "pending_moderation"
    assert (await _publish(c, "records", _RESOURCE))["records"] == [status]
    assert (await _publish(c, "local_status", _RESOURCE))["state"] == "pending"
    with TenantContext.scoped("b" * 32):
        with pytest.raises(PublishAPIError, match="not_found"):
            await _publish(c, "status", query)
        assert not (await _publish(c, "records", _RESOURCE))["records"]
    assert publisher.publish.await_count == 1
    assert not archive.exists()
    assert not list(tmp_path.rglob("*.sqlite"))
    assert not list(tmp_path.rglob("scope.key"))
    database.execute("SELECT request_json, artifact_path FROM skill_publish_drafts")
    for payload, path in database.fetchall():
        assert _AUTH["access_token"] not in payload and str(tmp_path) not in payload
        assert not Path(path).is_absolute()


async def test_concurrent_commit_and_tampered_artifact(replicas, tmp_path):
    a, b, c, publisher = replicas
    draft = await _prepare(a)
    archive, = tmp_path.rglob("artifact.zip")
    archive.write_bytes(b"tampered")
    results = await asyncio.gather(*[
        _publish(api, "commit", _submission(draft, "中文" * 2048)) for api in (b, c, b, c)
    ])
    assert len({item["operation_id"] for item in results}) == 1
    await asyncio.gather(b._shared_service.wait_idle(), c._shared_service.wait_idle())
    status = await _publish(a, "status", {"operation_id": results[0]["operation_id"]})
    assert status["execution_status"] == "failed"
    assert status["error"]["code"] == "artifact_changed"
    publisher.publish.assert_not_awaited()


async def test_lease_expiry_rejects_late_write(replicas, database, tmp_path):
    from jiuwenswarm.server.runtime.marketplace.asset_publish_mariadb_store import SkillScope

    a, b, _, publisher = replicas
    first = await _prepare(a)
    second = await _prepare(a, "2.0.0")
    owner = SkillScope("a" * 32, _OWNER, _URL)
    store = a._shared_service._store
    uploading, _ = await store.commit_draft(owner, first["draft_id"], "1")
    queued, _ = await store.commit_draft(owner, second["draft_id"], "2")
    assert await store.start(owner, uploading)
    database.execute("UPDATE skill_publish_operations SET lease_until=0")
    assert (await _publish(b, "status", {"operation_id": uploading}))["execution_status"] == "unknown"
    assert (await store.status(owner, queued))["execution_status"] == "failed"
    assert not await store.finish(owner, uploading, execution_status="failed", error={"code": "interrupted"})
    assert not await store.start(owner, queued)
    assert len(list(tmp_path.rglob("artifact.zip"))) == 1
    database.execute("SELECT execution_status, active_key, slot_no, lease_epoch FROM skill_publish_operations")
    for state, key, slot, epoch in database.fetchall():
        assert (key is not None) == (state == "unknown")
        assert slot is None and epoch == 2
    publisher.publish.assert_not_awaited()


def _manual_sql():
    guide = Path(__file__).resolve().parents[3] / "docs" / "zh" / "skill-publish-mariadb.md"
    return re.findall(r"^```sql\n(.*?)\n```", guide.read_text(encoding="utf-8"), re.M | re.S)


def _execute_block(cursor, block):
    for statement in block.split(";"):
        if statement.strip():
            cursor.execute(statement)
            if cursor.description:
                cursor.fetchall()


def _schema(cursor):
    cursor.execute("""
        SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, EXTRA, COLLATION_NAME
        FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE()
        ORDER BY TABLE_NAME, ORDINAL_POSITION
    """)
    columns = cursor.fetchall()
    cursor.execute("""
        SELECT TABLE_NAME, INDEX_NAME, COLUMN_NAME, NON_UNIQUE, SEQ_IN_INDEX
        FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE()
        ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX
    """)
    return columns, cursor.fetchall()


async def test_python_and_dba_sql_match_on_concurrent_start(database):
    from jiuwenswarm.server.runtime.marketplace.asset_publish_tables import (
        SKILL_PUBLISH_TABLES, initialize_publish_tables,
    )

    async def startup():
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c",
            "import asyncio; from jiuwenswarm.server.runtime.marketplace.asset_publish_tables "
            "import initialize_publish_tables; asyncio.run(initialize_publish_tables())",
        )
        return await process.wait()

    assert await asyncio.gather(*(startup() for _ in range(3))) == [0, 0, 0]
    expected = _schema(database)
    assert len(expected[0]) == 68
    assert len({(row[0], row[1]) for row in expected[1]}) == 13
    for table in SKILL_PUBLISH_TABLES:
        database.execute(f"DROP TABLE `{table.table_name}`")
    checks, ddl, verification, duplicates, *repairs, reads = _manual_sql()
    for block in (checks, ddl, ddl, verification, duplicates, reads):
        _execute_block(database, block)
    assert _schema(database) == expected
    assert len(repairs) == 10
    for repair in repairs:
        index, table = re.search(r"INDEX `(\w+)` ON `(\w+)`", repair).groups()
        database.execute(f"DROP INDEX `{index}` ON `{table}`")
        _execute_block(database, repair)
    assert _schema(database) == expected
    database.execute("ALTER TABLE skill_publish_drafts MODIFY reserve5 LONGTEXT COLLATE utf8mb4_bin")
    with pytest.raises(RuntimeError, match="reserve5"):
        await initialize_publish_tables()
    database.execute("ALTER TABLE skill_publish_drafts MODIFY reserve5 JSON")
    await initialize_publish_tables()
    database.execute("DROP INDEX uq_spo_draft ON skill_publish_operations")
    with pytest.raises(RuntimeError, match="uq_spo_draft"):
        await initialize_publish_tables()
    database.execute("CREATE INDEX uq_spo_draft ON skill_publish_operations(draft_id)")
    with pytest.raises(RuntimeError, match="uq_spo_draft"):
        await initialize_publish_tables()


async def test_dml_only_upgrade_and_failure_isolation(database, monkeypatch, tmp_path, caplog, mocker):
    from sqlalchemy.exc import DBAPIError
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.app_agentserver import _start_skill_publish_before_traffic
    from jiuwenswarm.server.runtime.marketplace import asset_publish_tables as tables

    name = os.environ["GATEWAY_DB_NAME"]
    user = "skill_dml_" + secrets.token_hex(5)
    password = secrets.token_hex(16)
    database.execute(f"CREATE USER '{user}'@'localhost' IDENTIFIED BY %s", (password,))
    try:
        database.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON `{name}`.* TO '{user}'@'localhost'")
        monkeypatch.setenv("GATEWAY_DB_USER", user)
        monkeypatch.setenv("GATEWAY_DB_PASSWORD", password)
        # Observe the error and its diagnostic from the same startup, without registering ORM models twice.
        initialize = mocker.spy(tables, "initialize_publish_tables")
        await _start_skill_publish_before_traffic()
        assert isinstance(initialize.spy_exception, DBAPIError)
        assert f"errno={initialize.spy_exception.orig.args[0]}" in caplog.text
        assert "GATEWAY_DB_NAME" in caplog.text and "DDL permissions" in caplog.text
        assert password not in caplog.text
        assert not _schema(database)[0]
        old = tmp_path / "legacy"
        publisher = SimpleNamespace(publish=AsyncMock())
        server = AssetPublishAPI(old, publisher=publisher, auth_mode="keycloak", hub_url=_URL)
        try:
            failed = await _rpc(server, ReqMethod.ASSETS_PUBLISH_DESCRIBE, _RESOURCE)
            assert not failed.ok and failed.payload["code"] == "PUBLISH_UNAVAILABLE"
            assert not old.exists()
            _execute_block(database, _manual_sql()[1])
            await _start_skill_publish_before_traffic()
            assert initialize.spy_exception is None
            draft = await _prepare(server)
            assert draft["can_submit"]
            database.execute("UPDATE skill_publish_drafts SET expires_at=0")
            await server._shared_service._store.maintain()
            with pytest.raises(PublishAPIError, match="not_found"):
                await _publish(server, "commit", _submission(draft))
            assert not list(tmp_path.rglob("artifact.zip"))
            publisher.publish.side_effect = lambda req, **kw: PublishResult(
                "test-id", req.identity, "published", "public", False,
            )
            op = await _publish(server, "commit", _submission(await _prepare(server)))
            await server._shared_service.wait_idle()
            status = await _publish(server, "status", {"operation_id": op["operation_id"]})
            assert status["execution_status"] == "completed"
            assert not old.exists()
        finally:
            await server.close()
    finally:
        database.execute(f"DROP USER '{user}'@'localhost'")


async def test_schema_failure_after_start_never_opens_local_storage(replicas, database, tmp_path):
    from jiuwenswarm.common.schema.message import ReqMethod

    server, _, _, publisher = replicas
    method = ReqMethod.ASSETS_PUBLISH_RECORDS
    initial = await _rpc(server, method, _RESOURCE)
    assert initial.ok and initial.payload["records"] == []
    database.execute("RENAME TABLE skill_publish_operations TO unavailable_operations")
    try:
        for action in ("records", "local_status"):
            with pytest.raises(PublishAPIError, match="^PUBLISH_UNAVAILABLE$"):
                await _publish(server, action, _RESOURCE)
        failed = await _rpc(server, method, _RESOURCE)
        assert not failed.ok and failed.payload["code"] == "PUBLISH_UNAVAILABLE"
        assert failed.payload["can_submit"] is False
    finally:
        database.execute("RENAME TABLE unavailable_operations TO skill_publish_operations")
    recovered = await _rpc(server, method, _RESOURCE)
    assert recovered.ok and recovered.payload["records"] == []
    assert not (tmp_path / "old-0").exists()
    publisher.publish.assert_not_awaited()


@pytest.mark.parametrize("kind", ["agent_template", "agent_group"])
async def test_enterprise_rpc_rejects_unsupported_kinds_before_storage(replicas, tmp_path, kind):
    from jiuwenswarm.common.schema.message import ReqMethod

    server, _, _, publisher = replicas
    response = await _rpc(server, ReqMethod.ASSETS_PUBLISH_PREPARE, {"kind": kind, "local_id": "demo"})
    assert not response.ok and response.payload["code"] == "INVALID_KIND"
    assert not response.payload["can_submit"]
    assert server._shared_service is None and not (tmp_path / "old-0").exists()
    publisher.publish.assert_not_awaited()


async def test_heartbeat_and_no_access_to_another_owner(replicas, database, monkeypatch, caplog):
    from jiuwenswarm.server.runtime.marketplace import asset_publish_mariadb_store as shared

    a, b, _, publisher = replicas
    monkeypatch.setattr(shared, "HEARTBEAT_SECONDS", 0.03)
    entered = asyncio.Event()
    done = asyncio.Event()

    async def upload(request, *, auth):
        entered.set()
        await done.wait()
        return PublishResult("asset", request.identity, "published", "public", False)

    publisher.publish.side_effect = upload
    draft = await _prepare(a)
    operation = await _publish(a, "commit", _submission(draft))
    await asyncio.wait_for(entered.wait(), timeout=5)
    # Only the heartbeat uses this worker's pool while the upload is blocked.
    handler = a._shared_service._store.handler
    failures = [PoolTimeout("private detail"), OSError("private detail")]
    reconnect = Mock(side_effect=chain(failures, repeat(handler.get_engine())))
    monkeypatch.setattr(handler, "get_engine", reconnect)
    database.execute("SELECT lease_until FROM skill_publish_operations")
    initial_lease = database.fetchone()[0]
    for _ in range(80):
        # Observe a real heartbeat without a blocking UPDATE competing with its transaction.
        database.execute("SELECT lease_until FROM skill_publish_operations")
        if database.fetchone()[0] > initial_lease and reconnect.call_count > len(failures):
            break
        await asyncio.sleep(0.03)
    else:
        pytest.fail("The uploading instance did not renew its lease")
    assert "private detail" not in caplog.text
    query = {"operation_id": operation["operation_id"]}
    with pytest.raises(PublishAPIError, match="not_found"):
        await _publish(b, "status", query, owner="other")
    with pytest.raises(PublishAPIError, match="INVALID_KIND"):
        await _publish(b, "status", dict(query, kind="agent_template"))
    with pytest.raises(PublishAPIError, match="PUBLISH_CREDENTIAL_REQUIRED"):
        await _publish(b, "commit", {"draft_id": draft["draft_id"], "request_id": "1"})
    done.set()
    await a._shared_service.wait_idle()
    publisher.publish.assert_awaited_once()
    assert (await _publish(b, "status", query))["execution_status"] == "completed"
    assert (await _publish(b, "local_status", _RESOURCE))["state"] == "published"


async def test_races_on_target_request_and_slots(replicas, database, monkeypatch):
    from jiuwenswarm.server.runtime.marketplace import asset_publish_mariadb_store as shared

    a, b, _, publisher = replicas
    owner = shared.SkillScope("a" * 32, _OWNER, _URL)
    monkeypatch.setattr(shared, "_MAX_ACTIVE", 2)
    drafts = [await _prepare(a, version) for version in ("1.0.0", "1.0.0", "2.0.0", "3.0.0", "4.0.0")]
    await _publish(b, "records", _RESOURCE)
    first, second = a._shared_service._store, b._shared_service._store

    async def contend(i, request_a, request_b, expected):
        results = await asyncio.gather(
            first.commit_draft(owner, drafts[i]["draft_id"], request_a),
            second.commit_draft(owner, drafts[i + 1]["draft_id"], request_b),
            return_exceptions=True,
        )
        assert sum(isinstance(r, tuple) and r[1] for r in results) == 1, results
        assert [str(r) for r in results if isinstance(r, shared.PublishStoreError)] == [expected]

    await contend(0, "a", "b", "target_conflict")
    await contend(2, "c", "c", "request_conflict")
    with pytest.raises(shared.PublishStoreError, match="queue_full"):
        await first.commit_draft(owner, drafts[4]["draft_id"], "d")
    database.execute("SELECT COUNT(*), COUNT(DISTINCT slot_no) FROM skill_publish_operations")
    assert database.fetchone() == (2, 2)
    database.execute("SELECT COUNT(*) FROM skill_publish_requests")
    assert database.fetchone() == (2,)
    publisher.publish.assert_not_awaited()


async def test_rpc_handles_rejection_and_uncertain_upload(replicas, database, tmp_path, caplog):
    import httpx
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.runtime.marketplace.hub_publish_client import HubPublishClient

    a, b, _, _ = replicas
    calls = []

    def upload(request):
        calls.append(request.url.path)
        assert request.headers["X-OAuth-Provider"] == "keycloak"
        if len(calls) == 1:
            return httpx.Response(403, json={"detail": {"message": _AUTH["access_token"]}})
        raise httpx.ReadTimeout("no response")

    a._publisher = HubPublishClient(base_url=_URL, transport=httpx.MockTransport(upload))
    draft = await _prepare(a)
    denied = await _rpc(a, ReqMethod.ASSETS_PUBLISH_COMMIT, _submission(draft))
    assert denied.ok
    await a._shared_service.wait_idle()
    outcome = await _publish(b, "status", {"operation_id": denied.payload["operation_id"]})
    assert outcome["execution_status"] == "failed"
    assert outcome["error"]["code"] == "publish_forbidden"

    retry = await _prepare(a)
    submitted = await _rpc(a, ReqMethod.ASSETS_PUBLISH_COMMIT, _submission(retry, "2"))
    assert submitted.ok
    await a._shared_service.wait_idle()
    operation_id = submitted.payload["operation_id"]
    outcome = await _publish(b, "status", {"operation_id": operation_id})
    assert outcome["execution_status"] == "unknown"
    assert (await _publish(b, "commit", _submission(retry, "2")))["operation_id"] == operation_id
    with pytest.raises(PublishAPIError, match="target_conflict"):
        await _publish(b, "commit", _submission(await _prepare(b), "3"))
    assert len(calls) == 2
    await b._shared_service._store.maintain()
    assert len(list(tmp_path.rglob("artifact.zip"))) == 2  # unknown + unsubmitted
    database.execute("SELECT result_json, error_json FROM skill_publish_operations")
    assert _AUTH["access_token"] not in repr(database.fetchall()) + caplog.text


async def test_owner_fields_and_artifact_path_are_rechecked(replicas, database, tmp_path):
    from jiuwenswarm.server.runtime.marketplace.asset_publish_mariadb_store import SkillScope
    from jiuwenswarm.server.runtime.marketplace.asset_publish_store import PublishStoreError

    a, b, _, publisher = replicas
    draft = await _prepare(a)
    archive, = tmp_path.rglob("artifact.zip")
    store = a._shared_service._store
    for owner in (
        SkillScope("a" * 32, _OWNER, _URL, workspace_id="other"),
        SkillScope("a" * 32, _OWNER, "https://another.example.com"),
    ):
        with pytest.raises(PublishStoreError, match="not_found"):
            await store.commit_draft(owner, draft["draft_id"], "one")
    # A digest hit alone must not authorize a collation-equivalent user.
    database.execute("UPDATE skill_publish_drafts SET iam_user_id=UPPER(iam_user_id)")
    with pytest.raises(PublishAPIError, match="not_found"):
        await _publish(b, "commit", _submission(draft))
    database.execute("UPDATE skill_publish_drafts SET iam_user_id=%s, artifact_path='../artifact.zip'", (_OWNER,))
    op = await _publish(b, "commit", _submission(draft))
    await b._shared_service.wait_idle()
    assert (await _publish(a, "status", {"operation_id": op["operation_id"]}))["execution_status"] == "failed"
    await a._shared_service._store.maintain()
    assert archive.exists()
    publisher.publish.assert_not_awaited()


async def test_thirty_two_active_slots_across_replicas_and_release(replicas, database):
    from jiuwenswarm.server.runtime.marketplace.asset_publish_mariadb_store import SkillScope
    from jiuwenswarm.server.runtime.marketplace.asset_publish_store import PublishStoreError

    a, b, c, publisher = replicas
    servers = (a, b, c)
    owner = SkillScope("a" * 32, _OWNER, _URL)
    drafts = await asyncio.gather(*(
        _prepare(servers[i % 3], f"2.0.{i}") for i in range(33)
    ))

    async def submit(i):
        store = servers[i % 3]._shared_service._store
        return await store.commit_draft(owner, drafts[i]["draft_id"], f"request-{i}")

    results = await asyncio.gather(*(submit(i) for i in range(33)), return_exceptions=True)
    blocked = [i for i, result in enumerate(results) if isinstance(result, BaseException)]
    assert len(blocked) == 1, [type(results[i]).__name__ for i in blocked]
    rejected = results[blocked[0]]
    assert isinstance(rejected, PublishStoreError) and rejected.code == "queue_full"
    database.execute("SELECT slot_no FROM skill_publish_operations ORDER BY slot_no")
    assert [row[0] for row in database.fetchall()] == list(range(1, 33))
    settled = next(i for i in range(33) if i != blocked[0])
    store = servers[settled % 3]._shared_service._store
    assert await store.finish(
        owner, results[settled][0], execution_status="failed", error={"code": "interrupted"},
    )
    assert (await submit(blocked[0]))[1]
    publisher.publish.assert_not_awaited()
