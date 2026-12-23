# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for triggering the resident TTSE pipeline from diagnosis signals."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.server.diagnosis import ttse_trigger
from jiuwenswarm.server.diagnosis.ttse_trigger import explicit_score, trigger_ttse_induction

_MESSAGES = [{"role": "user", "content": "fix the build"}, {"role": "assistant", "content": "done"}]


class _FakeRail:
    """Records the induction calls a real ``TTSERail`` would receive."""

    def __init__(self, *, evolve_enabled: bool = True, fail_on: str | None = None) -> None:
        self._ttse_config = SimpleNamespace(evolve_enabled=evolve_enabled, success_threshold=0.7)
        self._last_capabilities = "tools: read, write"
        self.snapshots: list[dict[str, Any]] = []
        self._fail_on = fail_on

    async def induce_from_external_snapshot(self, snapshot: dict[str, Any]) -> None:
        if self._fail_on is not None and snapshot["ttse_task_query"] == self._fail_on:
            raise RuntimeError("induction failed")
        self.snapshots.append(snapshot)


def _agent_manager(rail: Any) -> Any:
    agent = SimpleNamespace(_adapter=SimpleNamespace(_ttse_rail=rail)) if rail is not None else None
    return SimpleNamespace(get_agent_for_session_nowait=lambda **_kwargs: agent)


def _signal(signal_id: str = "tt-1", *, outcome: str = "fail", score: float = 0.0, query: str = "q") -> dict[str, Any]:
    return {"id": signal_id, "outcome": outcome, "score": score, "task_query": query, "messages": _MESSAGES}


async def _drain() -> None:
    while ttse_trigger._background_tasks:
        await asyncio.gather(*list(ttse_trigger._background_tasks))


def test_explicit_score_keeps_the_outcome_authoritative() -> None:
    assert explicit_score("fail", 0.6, 0.7) == 0.0
    assert explicit_score("partial", 0.5, 0.7) == 0.5
    # Out-of-band scores are pulled into the partial band, never into success or fail.
    assert explicit_score("partial", 0.0, 0.7) == pytest.approx(0.35)
    assert explicit_score("partial", 0.9, 0.7) == pytest.approx(0.35)
    # A success always lands at or above the threshold, whatever score came with it.
    assert explicit_score("success", 1.0, 0.999) == 1.0
    assert explicit_score("success", 0.5, 0.7) == pytest.approx(0.7)


@pytest.mark.asyncio
async def test_trigger_feeds_the_rail_induction_with_the_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ttse_trigger, "_is_agent_work_session", lambda _sid: True)
    rail = _FakeRail()

    response = await trigger_ttse_induction(
        agent_manager=_agent_manager(rail),
        channel_id="web",
        session_id="session-1",
        signals=[_signal("tt-1", query="fix the build"), _signal("tt-2", outcome="partial", score=0.4)],
    )
    await _drain()

    assert response == {
        "ok": True,
        "payload": {"results": {"tt-1": {"result": "triggered"}, "tt-2": {"result": "triggered"}}},
    }
    assert [item["ttse_score"] for item in rail.snapshots] == [0.0, 0.4]
    first = rail.snapshots[0]
    assert first["messages"] == _MESSAGES
    assert first["ttse_task_query"] == "fix the build"
    assert first["ttse_capabilities"] == "tools: read, write"


@pytest.mark.asyncio
async def test_trigger_survives_a_failing_induction(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ttse_trigger, "_is_agent_work_session", lambda _sid: True)
    rail = _FakeRail(fail_on="boom")

    response = await trigger_ttse_induction(
        agent_manager=_agent_manager(rail),
        channel_id="web",
        session_id="session-1",
        signals=[_signal("tt-1", query="boom"), _signal("tt-2", query="fine")],
    )
    await _drain()

    assert response["ok"] is True
    assert [item["ttse_task_query"] for item in rail.snapshots] == ["fine"]


@pytest.mark.asyncio
async def test_trigger_reports_signals_without_a_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ttse_trigger, "_is_agent_work_session", lambda _sid: True)
    rail = _FakeRail()
    empty = {"id": "tt-1", "outcome": "fail", "score": 0.0, "task_query": "q", "messages": []}

    response = await trigger_ttse_induction(
        agent_manager=_agent_manager(rail),
        channel_id="web",
        session_id="session-1",
        signals=[empty],
    )
    await _drain()

    assert response["payload"]["results"]["tt-1"]["result"] == "failed"
    assert rail.snapshots == []


def _channel_agent(child: Any) -> Any:
    """A channel agent whose TTSE rail lives on the per-session child."""
    parent = SimpleNamespace(
        _ttse_rail=None,
        _get_cached_session_adapter=lambda _sid: child,
    )
    return SimpleNamespace(_adapter=parent)


@pytest.mark.asyncio
async def test_trigger_uses_the_session_adapter_rail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ttse_trigger, "_is_agent_work_session", lambda _sid: True)
    rail = _FakeRail()
    child = SimpleNamespace(_ttse_rail=rail, _instance=object())

    response = await trigger_ttse_induction(
        agent_manager=SimpleNamespace(get_agent_for_session_nowait=lambda **_kwargs: _channel_agent(child)),
        channel_id="web",
        session_id="session-1",
        signals=[_signal()],
    )
    await _drain()

    assert response["ok"] is True
    assert rail.snapshots[0]["ttse_task_query"] == "q"


@pytest.mark.asyncio
async def test_trigger_mounts_a_missing_rail_when_config_enables_ttse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ttse_trigger, "_is_agent_work_session", lambda _sid: True)
    monkeypatch.setattr(ttse_trigger, "_ttse_enabled_in_config", lambda: True)
    rail = _FakeRail()

    class _Child:
        def __init__(self) -> None:
            self._instance = object()
            self._ttse_rail: Any = None

        async def _ensure_ttse_rail_registered(self) -> None:
            self._ttse_rail = rail

    response = await trigger_ttse_induction(
        agent_manager=SimpleNamespace(get_agent_for_session_nowait=lambda **_kwargs: _channel_agent(_Child())),
        channel_id="web",
        session_id="session-1",
        signals=[_signal()],
    )
    await _drain()

    assert response["ok"] is True
    assert rail.snapshots


@pytest.mark.asyncio
async def test_trigger_rejects_sessions_that_are_not_agent_work(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ttse_trigger, "_is_agent_work_session", lambda _sid: False)
    rail = _FakeRail()

    response = await trigger_ttse_induction(
        agent_manager=_agent_manager(rail),
        channel_id="web",
        session_id="session-1",
        signals=[_signal()],
    )

    assert response["ok"] is False
    assert response["code"] == "TTSE_NOT_SUPPORTED"
    assert rail.snapshots == []


@pytest.mark.asyncio
@pytest.mark.parametrize("signals", [None, [], "text", {"id": "tt-1"}])
async def test_trigger_validates_the_signal_payload(signals: Any) -> None:
    response = await trigger_ttse_induction(
        agent_manager=None,
        channel_id="web",
        session_id="session-1",
        signals=signals,
    )

    assert response["ok"] is False
    assert response["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_trigger_prefers_unified_evolution_manager_ttse_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ttse_trigger, "_is_agent_work_session", lambda _sid: True)
    ttse_module = _FakeRail()
    manager = SimpleNamespace(get_module=lambda mid: ttse_module if mid == "ttse" else None)
    child = SimpleNamespace(_ttse_rail=None, _evolution_manager=manager, _instance=object())

    response = await trigger_ttse_induction(
        agent_manager=SimpleNamespace(get_agent_for_session_nowait=lambda **_kwargs: _channel_agent(child)),
        channel_id="web",
        session_id="session-unified",
        signals=[_signal("tt-u1", outcome="fail", score=0.0, query="unified diagnosis")],
    )
    await _drain()

    assert response == {
        "ok": True,
        "payload": {"results": {"tt-u1": {"result": "triggered"}}},
    }
    assert len(ttse_module.snapshots) == 1
    assert ttse_module.snapshots[0]["ttse_task_query"] == "unified diagnosis"


@pytest.mark.asyncio
@pytest.mark.parametrize("rail", [None, _FakeRail(evolve_enabled=False)])
async def test_trigger_requires_a_resident_enabled_rail(
    monkeypatch: pytest.MonkeyPatch,
    rail: Any,
) -> None:
    monkeypatch.setattr(ttse_trigger, "_is_agent_work_session", lambda _sid: True)

    response = await trigger_ttse_induction(
        agent_manager=_agent_manager(rail),
        channel_id="web",
        session_id="session-1",
        signals=[_signal()],
    )

    assert response["ok"] is False
    assert response["code"] == "TTSE_UNAVAILABLE"


@pytest.mark.asyncio
async def test_trigger_dispatches_through_evolution_manager_silent_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-5 regression: diagnosis trigger routes via EvolutionManager.dispatch_silent (not module _background_tasks)."""
    monkeypatch.setattr(ttse_trigger, "_is_agent_work_session", lambda _sid: True)
    ttse_module = _FakeRail()
    dispatched: list[tuple[str, str, str]] = []
    scheduled_tasks: list[asyncio.Task[Any]] = []

    def _dispatch_silent(module_id: str, coro_factory: Any, *, session_id: str | None = None, task_label: str = ""):
        dispatched.append((module_id, session_id, task_label))
        scheduled_tasks.append(asyncio.create_task(coro_factory()))
        return SimpleNamespace(accepted=True, status="accepted", reason="")

    manager = SimpleNamespace(
        get_module=lambda mid: ttse_module if mid == "ttse" else None,
        dispatch_silent=_dispatch_silent,
    )
    child = SimpleNamespace(_ttse_rail=None, _evolution_manager=manager, _instance=object())

    ttse_trigger._background_tasks.clear()
    response = await trigger_ttse_induction(
        agent_manager=SimpleNamespace(get_agent_for_session_nowait=lambda **_kwargs: _channel_agent(child)),
        channel_id="web",
        session_id="session-managed",
        signals=[
            _signal("tt-m1", outcome="fail", score=0.0, query="managed diagnosis 1"),
            _signal("tt-m2", outcome="success", score=1.0, query="managed diagnosis 2"),
        ],
    )
    assert ttse_trigger._background_tasks == set()
    # Each signal dispatches independently with session_id=None so active user turns are not marked dispatched.
    assert dispatched == [
        ("ttse", None, "diagnosis"),
        ("ttse", None, "diagnosis"),
    ]
    assert response == {
        "ok": True,
        "payload": {
            "results": {
                "tt-m1": {"result": "triggered"},
                "tt-m2": {"result": "triggered"},
            }
        },
    }

    await asyncio.gather(*scheduled_tasks)
    assert len(ttse_module.snapshots) == 2
    assert [s["ttse_task_query"] for s in ttse_module.snapshots] == [
        "managed diagnosis 1",
        "managed diagnosis 2",
    ]


@pytest.mark.asyncio
async def test_trigger_rejects_disabled_unified_ttse_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unified TTSEEvolutionModule with evolve_enabled=False must return TTSE_UNAVAILABLE."""
    ttse_module = _FakeRail(evolve_enabled=False)
    ttse_module.ttse_config = ttse_module._ttse_config
    dispatched: list[str] = []

    def _dispatch_silent(
        module_id: str,
        coro_factory: Any,
        *,
        session_id: str | None = None,
        task_label: str = "",
    ):
        dispatched.append(module_id)
        return SimpleNamespace(accepted=True, reason="accepted")

    manager = SimpleNamespace(
        get_module=lambda mid: ttse_module if mid == "ttse" else None,
        dispatch_silent=_dispatch_silent,
    )
    child = SimpleNamespace(_evolution_manager=manager, _ttse_rail=None, _instance=object())
    monkeypatch.setattr(ttse_trigger, "_is_agent_work_session", lambda _sid: True)

    response = await trigger_ttse_induction(
        agent_manager=SimpleNamespace(
            get_agent_for_session_nowait=lambda **_kwargs: _channel_agent(child)
        ),
        channel_id="web",
        session_id="sess-unified-disabled",
        signals=[_signal("tt-disabled")],
    )

    assert response["ok"] is False
    assert response["code"] == "TTSE_UNAVAILABLE"
    assert dispatched == []
    assert ttse_module.snapshots == []


