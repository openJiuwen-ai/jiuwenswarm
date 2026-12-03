# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import sys
import types

import pytest

import jiuwenswarm.enterprise.capabilities.cluster_identity as cluster_identity
from jiuwenswarm.enterprise.capabilities.cluster_identity import (
    load_cluster_identity,
)


def _patch_db(monkeypatch: pytest.MonkeyPatch, rows_or_error) -> None:
    stub = types.ModuleType("jiuwenswarm.enterprise.config.effective.db_queries")

    if isinstance(rows_or_error, Exception):
        async def _list_records(table, **kwargs):
            _ = table, kwargs
            raise rows_or_error
    else:
        async def _list_records(table, **kwargs):
            _ = table, kwargs
            return rows_or_error

    stub.list_records = _list_records  # type: ignore[attr-defined]
    parent = types.ModuleType("jiuwenswarm.enterprise.config.effective")
    parent.db_queries = stub  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "jiuwenswarm.enterprise.config.effective", parent)
    monkeypatch.setitem(
        sys.modules, "jiuwenswarm.enterprise.config.effective.db_queries", stub
    )


@pytest.mark.asyncio
async def test_enterprise_row_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cluster_identity, "is_enterprise", lambda: True)
    _patch_db(
        monkeypatch,
        [{
            "cluster_id": "e0890df1-8409-4cda-a605-25082987f157",
            "cluster_name": "gateway",
            "namespace": "mz",
            "data": {"region": "cn"},
        }],
    )

    loaded = await load_cluster_identity()

    assert loaded.loaded is True
    assert loaded.cluster_id == "e0890df1-8409-4cda-a605-25082987f157"
    assert loaded.cluster_name == "gateway"
    assert loaded.cluster_namespace == "mz"
    assert loaded.data == {"region": "cn"}


@pytest.mark.asyncio
async def test_missing_row_is_loaded_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cluster_identity, "is_enterprise", lambda: True)
    _patch_db(monkeypatch, [])

    loaded = await load_cluster_identity()

    assert loaded.loaded is True
    assert loaded.cluster_id == ""


@pytest.mark.asyncio
async def test_read_failure_is_not_a_loaded_empty_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cluster_identity, "is_enterprise", lambda: True)
    _patch_db(monkeypatch, RuntimeError("db down"))

    loaded = await load_cluster_identity()

    assert loaded.loaded is False
    assert loaded.cluster_id == ""


@pytest.mark.asyncio
async def test_personal_edition_does_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cluster_identity, "is_enterprise", lambda: False)

    async def _forbidden(*_args, **_kwargs):
        raise AssertionError("personal edition must not read cluster_identity")

    stub = types.ModuleType("jiuwenswarm.enterprise.config.effective.db_queries")
    stub.list_records = _forbidden  # type: ignore[attr-defined]
    parent = types.ModuleType("jiuwenswarm.enterprise.config.effective")
    parent.db_queries = stub  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "jiuwenswarm.enterprise.config.effective", parent)
    monkeypatch.setitem(
        sys.modules, "jiuwenswarm.enterprise.config.effective.db_queries", stub
    )

    loaded = await load_cluster_identity()

    assert loaded.loaded is False
