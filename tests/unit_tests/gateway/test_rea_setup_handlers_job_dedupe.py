"""Concurrent REA install requests must start exactly one runner per job."""

from __future__ import annotations

import asyncio
import importlib.util
import threading
from typing import Any

import pytest


if importlib.util.find_spec("jiuwenswarm.common.rea_setup") is None:
    pytest.skip(
        "rea_setup is delivered by the preceding backend PR",
        allow_module_level=True,
    )

from jiuwenswarm.gateway.channel_manager.web import rea_setup_handlers as mod


class _FakeChannel:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}
        self.responses: list[tuple[str, bool, Any]] = []

    def register_method(self, name: str, handler: Any, **_: Any) -> None:
        self.handlers[name] = handler

    async def send_response(
        self,
        ws: Any,
        req_id: str,
        ok: bool = True,
        payload: Any = None,
        error: Any = None,
        code: Any = None,
    ) -> None:
        del ws, error, code
        self.responses.append((req_id, ok, payload))


@pytest.fixture
def isolated_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "_JOBS", {})
    monkeypatch.setattr(mod, "_JOB_CANCEL_EVENTS", {})
    monkeypatch.setattr(mod, "_JOB_TASKS", set())
    monkeypatch.setattr(mod, "_JOB_RUNNER_IDS", set(), raising=False)


def _counting_install(calls: list[int]) -> Any:
    lock = threading.Lock()

    def fake_install_rea_base(*, progress_callback=None, cancel_check=None):
        del progress_callback, cancel_check
        with lock:
            calls.append(threading.get_ident())
        raise RuntimeError("stop after counting")

    return fake_install_rea_base


async def _drain_jobs() -> None:
    for _ in range(100):
        if not mod._JOB_TASKS:
            return
        await asyncio.gather(*list(mod._JOB_TASKS), return_exceptions=True)


def _register() -> _FakeChannel:
    channel = _FakeChannel()
    mod.register_rea_setup_handlers(channel)
    return channel


@pytest.mark.asyncio
async def test_runner_id_released_after_runner_finishes(
    isolated_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(mod, "install_rea_base", _counting_install(calls))
    channel = _register()

    await channel.handlers["rea.base.install"](None, "r1", {}, None)
    job_id = channel.responses[0][2]["job_id"]
    assert job_id in mod._JOB_RUNNER_IDS
    await _drain_jobs()

    assert job_id not in mod._JOB_RUNNER_IDS
    assert mod._JOBS[job_id]["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "methods",
    [
        ("rea.base.install", "rea.base.install"),
        ("rea.base.install", "rea.setup.install"),
    ],
)
async def test_concurrent_base_install_runs_install_once(
    isolated_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
    methods: tuple[str, str],
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(mod, "install_rea_base", _counting_install(calls))
    channel = _register()

    await asyncio.gather(
        asyncio.create_task(channel.handlers[methods[0]](None, "r1", {}, None)),
        asyncio.create_task(channel.handlers[methods[1]](None, "r2", {}, None)),
    )
    await _drain_jobs()

    job_ids = {payload["job_id"] for _, ok, payload in channel.responses if ok}
    assert len(channel.responses) == 2
    assert len(job_ids) == 1
    assert len(calls) == 1
    assert mod._JOBS[next(iter(job_ids))]["status"] == "failed"


@pytest.mark.asyncio
async def test_base_install_after_finished_job_starts_new_runner(
    isolated_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(mod, "install_rea_base", _counting_install(calls))
    channel = _register()

    await channel.handlers["rea.base.install"](None, "r1", {}, None)
    await _drain_jobs()
    await channel.handlers["rea.base.install"](None, "r2", {}, None)
    await _drain_jobs()

    job_ids = [payload["job_id"] for _, _, payload in channel.responses]
    assert len(set(job_ids)) == 2
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_concurrent_enhanced_install_runs_runner_once(
    isolated_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs: list[str] = []
    release = asyncio.Event()

    async def fake_run_enhanced_job(job_id, selected_ids, *, services=None, channel=None):
        del selected_ids, services, channel
        runs.append(job_id)
        mod._update_job(job_id, status="running")
        await release.wait()
        mod._update_job(job_id, status="succeeded")

    arrived: list[str] = []
    both_planned = asyncio.Event()

    async def fake_to_thread(func, *args, **kwargs):
        # Hold every plan lookup until both requests have one, so both reach
        # _start_job before the first runner gets a chance to run.
        arrived.append("x")
        if len(arrived) >= 2:
            both_planned.set()
        await both_planned.wait()
        return func(*args, **kwargs)

    monkeypatch.setattr(mod, "enhanced_component_plan", lambda selected_ids: [])
    monkeypatch.setattr(mod.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(mod, "_run_enhanced_job", fake_run_enhanced_job)
    channel = _register()
    handler = channel.handlers["rea.enhanced.install"]

    await asyncio.gather(
        asyncio.create_task(handler(None, "r1", {"components": ["java"]}, None)),
        asyncio.create_task(handler(None, "r2", {"components": ["java"]}, None)),
    )
    release.set()
    await _drain_jobs()

    job_ids = {payload["job_id"] for _, ok, payload in channel.responses if ok}
    assert len(channel.responses) == 2
    assert len(job_ids) == 1
    assert runs == [next(iter(job_ids))]
