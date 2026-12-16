# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression: the sync→async bridge must never park the event loop forever.

``run_awaitable`` may be reached from the event-loop thread by sync helpers that
async code calls directly.  Its historical implementation dispatched the
coroutine to a temporary thread and joined it without a bound; when that
coroutine waited on loop-bound resources the main loop stayed parked and the
process was only reclaimed by ``faulthandler`` much later.

Two properties are pinned here:

* a loop-thread call to a self-contained coroutine still returns its value
  (the compatibility path most existing callers rely on);
* a loop-thread call whose coroutine waits on the parked loop fails within a
  bound instead of blocking indefinitely.

The request-summary emit path is also pinned to perform no synchronous config
read, since that read is what reached the bridge in the first place.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from jiuwenswarm.gateway.storage import async_bridge
from jiuwenswarm.gateway.storage.async_bridge import run_awaitable
from jiuwenswarm.server import request_summary_log as rsl


async def _echo(value: int = 1) -> int:
    return value


async def _needs_foreign_loop() -> int:
    """Wait on an event set only by the *calling* loop -- unreachable elsewhere."""
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    loop.call_later(30, future.set_result, 1)
    return await future


def test_run_awaitable_works_without_running_loop() -> None:
    """Pure sync context keeps the original behaviour."""
    assert run_awaitable(_echo(7)) == 7


def test_run_awaitable_returns_value_inside_loop_for_self_contained_coroutine() -> None:
    """Compatibility path: a lambda-like coroutine must still resolve."""

    async def _call() -> int:
        return run_awaitable(_echo(1))

    assert asyncio.run(asyncio.wait_for(_call(), timeout=5.0)) == 1


def test_run_awaitable_bounded_when_coroutine_waits_on_parked_loop(monkeypatch) -> None:
    """A loop-bound coroutine must fail within the bound, not hang forever."""
    monkeypatch.setattr(async_bridge, "_BRIDGE_TIMEOUT_S", 0.5)

    async def _call() -> float:
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="timed out"):
            run_awaitable(_needs_foreign_loop())
        return time.monotonic() - started

    elapsed = asyncio.run(asyncio.wait_for(_call(), timeout=10.0))
    # Bound is 0.5s; allow scheduling slack but stay far below the 150s
    # unbounded behaviour this replaced.
    assert elapsed < 3.0, f"run_awaitable blocked for {elapsed:.2f}s"


def test_emit_request_summary_never_reads_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """The emit path must not touch the synchronous config reader."""
    from jiuwenswarm.gateway.config.logging import access as logging_access

    calls: list[int] = []

    def _fake_section() -> dict:
        calls.append(1)
        return {"request_summary": {"enabled": False}}

    monkeypatch.delenv(rsl._ENV_ENABLED, raising=False)
    monkeypatch.setattr(
        logging_access, "get_logging_config_section_sync", _fake_section, raising=True
    )
    rsl.reset_request_summary_cache()
    rsl.emit_request_summary({"rid": "req-noread", "total_ms": 1.0})
    assert calls == []


def test_emit_request_summary_is_non_blocking_inside_loop() -> None:
    """The real incident shape: emit during teardown on the loop thread."""

    async def _call() -> float:
        rsl.refresh_request_summary_snapshot({"request_summary": {"enabled": True}})
        started = time.monotonic()
        rsl.emit_request_summary({"rid": "req-loop", "total_ms": 2.0})
        return time.monotonic() - started

    elapsed = asyncio.run(asyncio.wait_for(_call(), timeout=3.0))
    assert elapsed < 0.5, f"emit blocked for {elapsed:.3f}s"


def test_snapshot_reflects_config_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(rsl._ENV_ENABLED, raising=False)
    rsl.refresh_request_summary_snapshot({"request_summary": {"enabled": False}})
    assert rsl._summary_enabled() is False

    rsl.refresh_request_summary_snapshot({"request_summary": {"enabled": True}})
    assert rsl._summary_enabled() is True

    # env still wins over config
    monkeypatch.setenv(rsl._ENV_ENABLED, "0")
    rsl.refresh_request_summary_snapshot({"request_summary": {"enabled": True}})
    assert rsl._summary_enabled() is False


def test_snapshot_lazily_initialises_from_config_without_explicit_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No write path runs in a personal-edition process.

    ``reload_logging_levels`` is gated on ``is_enterprise()`` and the hot-reload
    path needs a Repository, so neither necessarily runs.  The snapshot must
    still pick up ``config.yaml`` on first use instead of sitting on its module
    defaults forever.
    """
    from jiuwenswarm.gateway.config.logging import access as logging_access

    monkeypatch.delenv(rsl._ENV_ENABLED, raising=False)
    monkeypatch.delenv(rsl._ENV_LEVEL, raising=False)
    monkeypatch.setattr(
        logging_access,
        "get_logging_config_section_sync",
        lambda: {"request_summary": {"enabled": False, "level": "WARNING"}},
        raising=True,
    )
    # Simulate a freshly started process: no refresh has ever been called.
    rsl._snapshot_initialized = False
    rsl._enabled_snapshot = True
    rsl._level_snapshot = 20

    assert rsl._summary_enabled() is False
    assert rsl._summary_level() == 30


def test_env_overrides_apply_without_explicit_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """JIUWENSWARM_LOG_REQ_SUMMARY* documented as highest priority must win."""
    from jiuwenswarm.gateway.config.logging import access as logging_access

    monkeypatch.setattr(
        logging_access,
        "get_logging_config_section_sync",
        lambda: {"request_summary": {"enabled": True, "level": "INFO"}},
        raising=True,
    )
    monkeypatch.setenv(rsl._ENV_ENABLED, "0")
    rsl._snapshot_initialized = False

    assert rsl._summary_enabled() is False


def test_partial_body_keeps_previous_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enterprise DB rows only carry level fields; they must not re-enable.

    ``_logging_config_row_to_dict`` yields ``level/console_level/gateway/...``
    with no ``request_summary`` key.  Treating that as "absent -> default True"
    would silently re-enable a switch the operator turned off.
    """
    monkeypatch.delenv(rsl._ENV_ENABLED, raising=False)
    rsl.refresh_request_summary_snapshot({"request_summary": {"enabled": False}})
    assert rsl._summary_enabled() is False

    rsl.refresh_request_summary_snapshot(
        {"level": "INFO", "console_level": "INFO", "gateway": "DEBUG"},
        partial=True,
    )
    assert rsl._summary_enabled() is False, "partial body must not reset the switch"

