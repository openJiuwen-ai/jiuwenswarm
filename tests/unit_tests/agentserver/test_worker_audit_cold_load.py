# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import logging

import pytest

from jiuwenswarm.server.worker.lifecycle import _cold_load_audit_log_config


@pytest.mark.asyncio
async def test_worker_calls_audit_cold_load(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []

    async def _fake_reload() -> None:
        calls.append(True)

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.audit."
        "reload_audit_log_config_from_gateway_db",
        _fake_reload,
    )

    await _cold_load_audit_log_config()
    assert calls == [True]


@pytest.mark.asyncio
async def test_worker_reload_failure_not_fatal(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    async def _broken_reload() -> None:
        raise RuntimeError("db down")

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.capabilities.audit."
        "reload_audit_log_config_from_gateway_db",
        _broken_reload,
    )

    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.server.worker.lifecycle"):
        await _cold_load_audit_log_config()

    assert "audit_log_config cold load skipped" in caplog.text
