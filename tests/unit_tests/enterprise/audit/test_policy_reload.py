# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import asyncio
import sys
import types

import pytest

import jiuwenswarm.enterprise.capabilities.audit.policy_reload as policy_reload
from jiuwenswarm.enterprise.capabilities.audit import (
    reload_audit_log_config_from_gateway_db,
)

_DB_ROW = {
    "id": 1,
    "body": {"system_code": "PSBC", "node": "node-1"},
}


def _patch_db(monkeypatch: pytest.MonkeyPatch, rows_or_error) -> list[tuple]:
    calls: list[tuple] = []
    stub = types.ModuleType("jiuwenswarm.enterprise.config.effective.db_queries")

    if isinstance(rows_or_error, Exception):
        async def _list_records(table, **kwargs):
            _ = table, kwargs
            calls.append((table, kwargs))
            raise rows_or_error
    elif rows_or_error == "timeout":
        async def _list_records(table, **kwargs):
            _ = table, kwargs
            calls.append((table, kwargs))
            await asyncio.sleep(30)
            return []
    else:
        async def _list_records(table, **kwargs):
            _ = table, kwargs
            calls.append((table, kwargs))
            return rows_or_error

    stub.list_records = _list_records  # type: ignore[attr-defined]
    parent = types.ModuleType("jiuwenswarm.enterprise.config.effective")
    parent.db_queries = stub  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "jiuwenswarm.enterprise.config.effective", parent)
    monkeypatch.setitem(
        sys.modules, "jiuwenswarm.enterprise.config.effective.db_queries", stub
    )
    return calls


def _patch_apply(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    calls: list[tuple] = []
    access = types.ModuleType("agent_gateway.config.audit.access")

    def apply_audit_log_config_row(row, *, service="gateway"):
        calls.append(("row", row, service))
        source = "db" if isinstance(row, dict) else "disabled"
        return {"ok": True, "source": source, "service": service}

    def apply_audit_log_config_payload(payload, *, validate=True, service="gateway"):
        _ = validate
        calls.append(("payload", payload, service))
        return {"ok": True, "source": "disabled", "service": service}

    access.apply_audit_log_config_row = apply_audit_log_config_row  # type: ignore[attr-defined]
    access.apply_audit_log_config_payload = apply_audit_log_config_payload  # type: ignore[attr-defined]
    pkg = types.ModuleType("agent_gateway")
    config_pkg = types.ModuleType("agent_gateway.config")
    audit_pkg = types.ModuleType("agent_gateway.config.audit")
    audit_pkg.access = access  # type: ignore[attr-defined]
    config_pkg.audit = audit_pkg  # type: ignore[attr-defined]
    pkg.config = config_pkg  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "agent_gateway", pkg)
    monkeypatch.setitem(sys.modules, "agent_gateway.config", config_pkg)
    monkeypatch.setitem(sys.modules, "agent_gateway.config.audit", audit_pkg)
    monkeypatch.setitem(sys.modules, "agent_gateway.config.audit.access", access)
    return calls


@pytest.mark.asyncio
async def test_enterprise_row_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(policy_reload, "is_enterprise", lambda: True)
    db_calls = _patch_db(monkeypatch, [_DB_ROW])
    apply_calls = _patch_apply(monkeypatch)

    result = await reload_audit_log_config_from_gateway_db()

    assert db_calls == [("audit_log_config", {})]
    assert apply_calls == [("row", _DB_ROW, "agentserver")]
    assert result == {"ok": True, "source": "db", "service": "agentserver"}


@pytest.mark.asyncio
async def test_personal_edition_disables_without_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(policy_reload, "is_enterprise", lambda: False)
    db_calls = _patch_db(monkeypatch, [_DB_ROW])
    apply_calls = _patch_apply(monkeypatch)

    assert await reload_audit_log_config_from_gateway_db() is None
    assert db_calls == []
    assert apply_calls == [("payload", None, "agentserver")]


@pytest.mark.asyncio
async def test_no_row_disables_emit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(policy_reload, "is_enterprise", lambda: True)
    _patch_db(monkeypatch, [])
    apply_calls = _patch_apply(monkeypatch)

    result = await reload_audit_log_config_from_gateway_db()

    assert apply_calls == [("row", None, "agentserver")]
    assert result["source"] == "disabled"


@pytest.mark.asyncio
async def test_read_failure_disables_emit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(policy_reload, "is_enterprise", lambda: True)
    _patch_db(monkeypatch, RuntimeError("db down"))
    apply_calls = _patch_apply(monkeypatch)

    result = await reload_audit_log_config_from_gateway_db()

    assert apply_calls == [("payload", None, "agentserver")]
    assert result["source"] == "disabled"


@pytest.mark.asyncio
async def test_read_timeout_disables_emit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(policy_reload, "is_enterprise", lambda: True)
    monkeypatch.setattr(policy_reload, "_AUDIT_CONFIG_READ_TIMEOUT", 0.01)
    _patch_db(monkeypatch, "timeout")
    apply_calls = _patch_apply(monkeypatch)

    result = await reload_audit_log_config_from_gateway_db()

    assert apply_calls == [("payload", None, "agentserver")]
    assert result["source"] == "disabled"


@pytest.mark.asyncio
async def test_apply_failure_disables_and_does_not_raise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(policy_reload, "is_enterprise", lambda: True)
    _patch_db(monkeypatch, [_DB_ROW])
    apply_calls = _patch_apply(monkeypatch)
    access = sys.modules["agent_gateway.config.audit.access"]

    def _broken(row, *, service="gateway"):
        _ = row, service
        raise RuntimeError("bad body")

    access.apply_audit_log_config_row = _broken  # type: ignore[attr-defined]

    result = await reload_audit_log_config_from_gateway_db()

    assert ("payload", None, "agentserver") in apply_calls
    assert result["source"] == "disabled"
