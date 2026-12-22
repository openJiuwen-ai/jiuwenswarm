"""Enterprise A4P cron tokens persist in the Gateway database."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from jiuwenswarm.agents.harness.common.a4p.gateway_cron_token_store import (
    A4P_CRON_INTENT_TOKEN_TABLE,
    GatewayCronIntentTokenStore,
)
from jiuwenswarm.agents.harness.common.a4p.runtime import A4PRuntime


class _MemoryHandler:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.fail_writes = False

    async def get(self, table: str, filters: dict[str, Any]) -> dict[str, Any] | None:
        assert table == A4P_CRON_INTENT_TOKEN_TABLE
        row = self.rows.get(str(filters.get("job_id") or ""))
        return dict(row) if row is not None else None

    async def create(self, table: str, data: dict[str, Any]) -> dict[str, Any]:
        assert table == A4P_CRON_INTENT_TOKEN_TABLE
        if self.fail_writes:
            raise RuntimeError("gateway db write failed")
        job_id = str(data["job_id"])
        if job_id in self.rows:
            raise RuntimeError("duplicate job_id")
        self.rows[job_id] = dict(data)
        return dict(data)

    async def update(
        self,
        table: str,
        filters: dict[str, Any],
        data: dict[str, Any],
    ) -> dict[str, Any] | None:
        assert table == A4P_CRON_INTENT_TOKEN_TABLE
        if self.fail_writes:
            raise RuntimeError("gateway db write failed")
        job_id = str(filters.get("job_id") or "")
        row = self.rows.get(job_id)
        if row is None:
            return None
        row.update(data)
        return dict(row)

    async def delete(self, table: str, filters: dict[str, Any]) -> bool:
        assert table == A4P_CRON_INTENT_TOKEN_TABLE
        job_id = str(filters.get("job_id") or "")
        row = self.rows.get(job_id)
        if row is None:
            return False
        if "token_json" in filters and row.get("token_json") != filters["token_json"]:
            return False
        del self.rows[job_id]
        return True


def _token(token_id: str = "tok-1", expiry: str = "2099-01-01T00:00:00Z") -> dict[str, Any]:
    return {
        "tokenId": token_id,
        "expireAt": expiry,
        "intent": {"actions": [{"name": "write_file", "params": {"file_path": "/tmp/1.txt"}}]},
    }


@pytest.fixture
def memory_handler(monkeypatch: pytest.MonkeyPatch) -> _MemoryHandler:
    handler = _MemoryHandler()

    async def _handler(self: GatewayCronIntentTokenStore) -> _MemoryHandler:
        del self
        return handler

    monkeypatch.setattr(GatewayCronIntentTokenStore, "_handler", _handler)
    return handler


@pytest.mark.asyncio
async def test_gateway_store_round_trip_across_instances(memory_handler: _MemoryHandler) -> None:
    first = GatewayCronIntentTokenStore()
    second = GatewayCronIntentTokenStore()
    token = _token()

    await first.put("job-1", token)

    assert await second.get("job-1") == token
    row = memory_handler.rows["job-1"]
    assert row["token_json"] == token
    assert row["expire_at"] == datetime(2099, 1, 1, 0, 0, 0)
    assert isinstance(row["created_at"], datetime)
    assert isinstance(row["updated_at"], datetime)


@pytest.mark.asyncio
async def test_gateway_store_replaces_existing_job_token(memory_handler: _MemoryHandler) -> None:
    store = GatewayCronIntentTokenStore()
    await store.put("job-1", _token("old"))
    replacement = _token("new")
    await store.put("job-1", replacement)
    assert await store.get("job-1") == replacement
    assert len(memory_handler.rows) == 1


@pytest.mark.asyncio
async def test_gateway_store_drops_expired_token(memory_handler: _MemoryHandler) -> None:
    store = GatewayCronIntentTokenStore()
    memory_handler.rows["job-1"] = {
        "job_id": "job-1",
        "token_json": {"tokenId": "old", "expireAt": "2000-01-01T00:00:00Z"},
        "expire_at": datetime(2000, 1, 1, 0, 0, 0),
    }
    assert await store.get("job-1") is None
    assert "job-1" not in memory_handler.rows


@pytest.mark.asyncio
async def test_gateway_store_keeps_concurrent_replacement_when_pruning(
    memory_handler: _MemoryHandler,
) -> None:
    store = GatewayCronIntentTokenStore()
    expired = {"tokenId": "old", "expireAt": "2000-01-01T00:00:00Z"}
    replacement = _token("new")
    memory_handler.rows["job-1"] = {
        "job_id": "job-1",
        "token_json": expired,
        "expire_at": datetime(2000, 1, 1, 0, 0, 0),
    }
    original_get = memory_handler.get
    reads = {"count": 0}

    async def _get_then_replace(table: str, filters: dict[str, Any]) -> dict[str, Any] | None:
        row = await original_get(table, filters)
        reads["count"] += 1
        # After the prune re-read, a concurrent put() installs a fresh grant.
        if reads["count"] == 2 and row is not None:
            memory_handler.rows["job-1"] = {
                "job_id": "job-1",
                "token_json": replacement,
                "expire_at": datetime(2099, 1, 1, 0, 0, 0),
            }
        return row

    memory_handler.get = _get_then_replace  # type: ignore[method-assign]
    assert await store.get("job-1") is None
    assert memory_handler.rows["job-1"]["token_json"] == replacement


@pytest.mark.asyncio
async def test_enterprise_runtime_reads_token_written_by_another_runtime(
    monkeypatch: pytest.MonkeyPatch,
    memory_handler: _MemoryHandler,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    writer = A4PRuntime({"a4p": {"enabled": True}})
    reader = A4PRuntime({"a4p": {"enabled": True}})
    token = _token()

    await writer.store_cron_intent_token("job-shared", token)

    assert await reader.cron_tokens.get("job-shared") == token
    assert memory_handler.rows["job-shared"]["job_id"] == "job-shared"


@pytest.mark.asyncio
async def test_enterprise_runtime_rejects_authorization_when_persist_fails(
    monkeypatch: pytest.MonkeyPatch,
    memory_handler: _MemoryHandler,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    memory_handler.fail_writes = True
    with pytest.raises(RuntimeError, match="failed to create A4P cron intent token"):
        await runtime.store_cron_intent_token("job-1", _token())
