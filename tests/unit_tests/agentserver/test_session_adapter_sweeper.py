# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from jiuwenswarm.server.runtime.session_adapter_sweeper import (
    DEFAULT_SWEEP_BATCH_SIZE,
    DEFAULT_SWEEP_INTERVAL_SEC,
    SessionAdapterSweeper,
    resolve_sweep_batch_size,
    resolve_sweep_interval_sec,
)


class _FakeRootAdapter:
    def __init__(self, session_ids: list[str], *, locked: set[str] | None = None) -> None:
        self._is_session_scoped_adapter = False
        self._session_adapters = {sid: object() for sid in session_ids}
        self._locked = set(locked or ())
        self.evicted: list[str] = []

    async def evict_idle_session_adapters(self, *, batch_size: int | None = None) -> int:
        limit = 32 if batch_size is None else max(0, int(batch_size))
        removed = 0
        for sid in list(self._session_adapters):
            if removed >= limit:
                break
            if sid in self._locked:
                continue
            self._session_adapters.pop(sid, None)
            self.evicted.append(sid)
            removed += 1
        return removed


class _FakeManager:
    def __init__(self, agents: dict | None = None) -> None:
        self.agents = agents or {}


def _runtime_with_root(parent: object) -> SimpleNamespace:
    facade = SimpleNamespace(_adapter=parent)
    manager = _FakeManager({"web": {"agent::": facade}})
    tenant = SimpleNamespace(iter_managers_for_host_event=lambda: [manager])
    return SimpleNamespace(_tenant=tenant)


def test_sweep_env_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_SESSION_ADAPTER_SWEEP_INTERVAL_SEC", raising=False)
    monkeypatch.delenv("JIUWENSWARM_SESSION_ADAPTER_SWEEP_BATCH_SIZE", raising=False)
    assert resolve_sweep_interval_sec() == DEFAULT_SWEEP_INTERVAL_SEC
    assert resolve_sweep_batch_size() == DEFAULT_SWEEP_BATCH_SIZE


def test_sweep_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_SESSION_ADAPTER_SWEEP_INTERVAL_SEC", "30")
    monkeypatch.setenv("JIUWENSWARM_SESSION_ADAPTER_SWEEP_BATCH_SIZE", "8")
    assert resolve_sweep_interval_sec() == 30
    assert resolve_sweep_batch_size() == 8


def test_sweep_env_invalid_values_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_SESSION_ADAPTER_SWEEP_INTERVAL_SEC", "abc")
    monkeypatch.setenv("JIUWENSWARM_SESSION_ADAPTER_SWEEP_BATCH_SIZE", "0")
    assert resolve_sweep_interval_sec() == DEFAULT_SWEEP_INTERVAL_SEC
    assert resolve_sweep_batch_size() == DEFAULT_SWEEP_BATCH_SIZE


@pytest.mark.asyncio
async def test_sweep_once_evicts_idle_adapters_on_silent_root() -> None:
    parent = _FakeRootAdapter(["sess_a", "sess_b"])
    sweeper = SessionAdapterSweeper(_runtime_with_root(parent))

    stats = await sweeper.sweep_once(batch_size=32)

    assert stats["evicted"] == 2
    assert stats["remaining"] == 0
    assert parent.evicted == ["sess_a", "sess_b"]
    assert parent._session_adapters == {}


@pytest.mark.asyncio
async def test_sweep_once_respects_batch_size() -> None:
    parent = _FakeRootAdapter(["sess_a", "sess_b", "sess_c"])
    sweeper = SessionAdapterSweeper(_runtime_with_root(parent))

    stats = await sweeper.sweep_once(batch_size=2)

    assert stats["evicted"] == 2
    assert stats["remaining"] == 1
    assert parent.evicted == ["sess_a", "sess_b"]


@pytest.mark.asyncio
async def test_sweep_once_skips_locked_session() -> None:
    parent = _FakeRootAdapter(["sess_locked"], locked={"sess_locked"})
    sweeper = SessionAdapterSweeper(_runtime_with_root(parent))

    stats = await sweeper.sweep_once(batch_size=32)

    assert stats["evicted"] == 0
    assert stats["remaining"] == 1
    assert parent.evicted == []


@pytest.mark.asyncio
async def test_sweeper_disabled_when_interval_non_positive(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("JIUWENSWARM_SESSION_ADAPTER_SWEEP_INTERVAL_SEC", "0")
    sweeper = SessionAdapterSweeper(SimpleNamespace(_tenant=None))
    with caplog.at_level(logging.INFO):
        sweeper.start()
    assert sweeper.task is None
    assert "[session-adapter-sweeper] disabled" in caplog.text


@pytest.mark.asyncio
async def test_sweeper_logs_round_duration(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("JIUWENSWARM_SESSION_ADAPTER_SWEEP_INTERVAL_SEC", "1")
    monkeypatch.setenv("JIUWENSWARM_SESSION_ADAPTER_SWEEP_BATCH_SIZE", "32")
    parent = _FakeRootAdapter(["sess_log"])
    sweeper = SessionAdapterSweeper(_runtime_with_root(parent))
    with caplog.at_level(logging.INFO):
        sweeper.start()
        try:
            assert sweeper.task is not None
            deadline = asyncio.get_running_loop().time() + 5.0
            while "duration_ms=" not in caplog.text:
                if asyncio.get_running_loop().time() >= deadline:
                    break
                await asyncio.sleep(0.05)
        finally:
            await sweeper.stop()
    assert "[session-adapter-sweeper] enabled: interval=1s batch=32" in caplog.text
    assert "duration_ms=" in caplog.text
    assert "evicted=" in caplog.text
