# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""a2ui_config effective 读库：有行 / 无行 / 查询失败。"""

from __future__ import annotations

import pytest

from jiuwenswarm.enterprise.config.effective import db_queries
from jiuwenswarm.enterprise.config.effective.loader import (
    _fetch_a2ui_config_safe,
    invalidate_enterprise_config_caches,
    invalidate_template_entity_cache,
)


@pytest.mark.asyncio
async def test_fetch_a2ui_config_returns_row(monkeypatch) -> None:
    row = {
        "agent_template_id": "tpl-1",
        "enabled": True,
        "protocol_version": "0.8",
        "stream_validation_enabled": True,
        "dev_smoke_tools_enabled": False,
        "data": None,
    }

    async def _list_records(table, *, filters=None, order_by=""):
        assert table == "a2ui_config"
        assert filters == {"agent_template_id": "tpl-1"}
        return [row]

    monkeypatch.setattr(db_queries, "list_records", _list_records)
    got = await db_queries.fetch_a2ui_config("tpl-1")
    assert got == row
    assert got is not row


@pytest.mark.asyncio
async def test_fetch_a2ui_config_returns_none_when_missing(monkeypatch) -> None:
    async def _list_records(table, *, filters=None, order_by=""):
        return []

    monkeypatch.setattr(db_queries, "list_records", _list_records)
    assert await db_queries.fetch_a2ui_config("tpl-missing") is None
    assert await db_queries.fetch_a2ui_config("") is None
    assert await db_queries.fetch_a2ui_config("   ") is None


@pytest.mark.asyncio
async def test_fetch_a2ui_config_safe_fail_closed_on_error(monkeypatch) -> None:
    async def _boom(_agent_template_id: str):
        raise RuntimeError("db down")

    monkeypatch.setattr(db_queries, "fetch_a2ui_config", _boom)
    assert (
        await _fetch_a2ui_config_safe("tpl-1", resource_id="bot-1")
    ) is None


@pytest.mark.asyncio
async def test_fetch_a2ui_config_safe_passes_through_row(monkeypatch) -> None:
    row = {"agent_template_id": "tpl-1", "enabled": False}

    async def _ok(_agent_template_id: str):
        return row

    monkeypatch.setattr(db_queries, "fetch_a2ui_config", _ok)
    assert await _fetch_a2ui_config_safe("tpl-1", resource_id="bot-1") == row


@pytest.fixture
def enterprise_a2ui_cache(monkeypatch):
    """企业版才进模板缓存；测完清掉，避免串到别的用例。"""
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.loader.is_enterprise",
        lambda: True,
    )
    invalidate_template_entity_cache()
    yield
    invalidate_template_entity_cache()


@pytest.mark.asyncio
@pytest.mark.usefixtures("enterprise_a2ui_cache")
async def test_enterprise_a2ui_config_reuses_template_entity_cache(monkeypatch) -> None:
    calls: list[str] = []
    row = {"agent_template_id": "tpl-1", "enabled": True}

    async def _ok(agent_template_id: str):
        calls.append(agent_template_id)
        return dict(row)

    monkeypatch.setattr(db_queries, "fetch_a2ui_config", _ok)

    first = await _fetch_a2ui_config_safe("tpl-1", resource_id="bot-1")
    second = await _fetch_a2ui_config_safe("tpl-1", resource_id="bot-1")

    assert first == row
    assert second == row
    assert first is not second
    assert calls == ["tpl-1"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("enterprise_a2ui_cache")
async def test_enterprise_a2ui_cache_keeps_agents_apart(monkeypatch) -> None:
    calls: list[str] = []

    async def _ok(agent_template_id: str):
        calls.append(agent_template_id)
        return {"agent_template_id": agent_template_id, "enabled": True}

    monkeypatch.setattr(db_queries, "fetch_a2ui_config", _ok)

    await _fetch_a2ui_config_safe("tpl-a", resource_id="bot-1")
    await _fetch_a2ui_config_safe("tpl-b", resource_id="bot-1")
    await _fetch_a2ui_config_safe("tpl-a", resource_id="bot-1")
    await _fetch_a2ui_config_safe("tpl-b", resource_id="bot-1")

    assert calls == ["tpl-a", "tpl-b"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("enterprise_a2ui_cache")
async def test_enterprise_a2ui_cache_remembers_missing_row(monkeypatch) -> None:
    calls: list[str] = []

    async def _missing(agent_template_id: str):
        calls.append(agent_template_id)
        return None

    monkeypatch.setattr(db_queries, "fetch_a2ui_config", _missing)

    assert await _fetch_a2ui_config_safe("tpl-gone", resource_id="bot-1") is None
    assert await _fetch_a2ui_config_safe("tpl-gone", resource_id="bot-1") is None
    assert calls == ["tpl-gone"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("enterprise_a2ui_cache")
async def test_enterprise_a2ui_cache_cleared_on_template_refresh(monkeypatch) -> None:
    calls: list[str] = []

    async def _ok(agent_template_id: str):
        calls.append(agent_template_id)
        return {"agent_template_id": agent_template_id, "enabled": False}

    monkeypatch.setattr(db_queries, "fetch_a2ui_config", _ok)

    await _fetch_a2ui_config_safe("tpl-1", resource_id="bot-1")
    invalidate_template_entity_cache()
    await _fetch_a2ui_config_safe("tpl-1", resource_id="bot-1")
    invalidate_enterprise_config_caches()
    await _fetch_a2ui_config_safe("tpl-1", resource_id="bot-1")

    assert calls == ["tpl-1", "tpl-1", "tpl-1"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("enterprise_a2ui_cache")
async def test_enterprise_a2ui_cache_does_not_keep_query_errors(monkeypatch) -> None:
    calls = {"n": 0}

    async def _boom(_agent_template_id: str):
        calls["n"] += 1
        raise RuntimeError("db down")

    monkeypatch.setattr(db_queries, "fetch_a2ui_config", _boom)

    assert await _fetch_a2ui_config_safe("tpl-1", resource_id="bot-1") is None
    assert await _fetch_a2ui_config_safe("tpl-1", resource_id="bot-1") is None
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_personal_a2ui_config_skips_process_cache(monkeypatch) -> None:
    calls: list[str] = []

    async def _ok(agent_template_id: str):
        calls.append(agent_template_id)
        return {"agent_template_id": agent_template_id, "enabled": True}

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.loader.is_enterprise",
        lambda: False,
    )
    invalidate_template_entity_cache()
    monkeypatch.setattr(db_queries, "fetch_a2ui_config", _ok)

    await _fetch_a2ui_config_safe("tpl-1", resource_id="bot-1")
    await _fetch_a2ui_config_safe("tpl-1", resource_id="bot-1")

    assert calls == ["tpl-1", "tpl-1"]
