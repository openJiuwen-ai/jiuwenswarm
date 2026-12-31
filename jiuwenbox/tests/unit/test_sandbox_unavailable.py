# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Sandbox runtime availability probe: 503 on create and /health signal.

Covers:
- ``sandbox_unavailable_reason`` helper (str/None/non-str/raising probes)
- ``ProcessRuntime.check_available`` (missing/present bwrap, Windows skip)
- ``SandboxManager.create_sandbox`` rejects before persisting anything and
  treats a raising probe as available
- API maps ``SandboxUnavailableError`` to HTTP 503 ``sandbox_unavailable`` and
  ``/health`` exposes ``sandbox_supported`` from the same predicate
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenbox.models.policy import SecurityPolicy
from jiuwenbox.models.sandbox import SandboxPhase, SandboxSpec
from jiuwenbox.server.policy_engine import PolicyEngine
from jiuwenbox.server.sandbox_manager import (
    SandboxManager,
    SandboxUnavailableError,
    sandbox_unavailable_reason,
)


def _minimal_policy() -> SecurityPolicy:
    return SecurityPolicy(name="test-policy")


def _manager(tmp_path, runtime) -> SandboxManager:
    return SandboxManager(
        runtime=runtime,
        policy_engine=PolicyEngine(policies_dir=tmp_path / "policies"),
        audit_logger=Mock(),
        state_dir=tmp_path / "sandboxes",
        policy_reader=Mock(),
    )


def test_sandbox_unavailable_reason_helper() -> None:
    assert sandbox_unavailable_reason(object()) is None
    assert sandbox_unavailable_reason(SimpleNamespace(check_available=lambda: None)) is None
    assert sandbox_unavailable_reason(SimpleNamespace(check_available=lambda: "")) is None
    assert sandbox_unavailable_reason(SimpleNamespace(check_available=lambda: False)) is None
    assert (
        sandbox_unavailable_reason(SimpleNamespace(check_available=lambda: "bwrap missing"))
        == "bwrap missing"
    )

    def _boom() -> str | None:
        raise RuntimeError("probe exploded")

    assert sandbox_unavailable_reason(SimpleNamespace(check_available=_boom)) is None


def test_process_runtime_check_available(monkeypatch) -> None:
    from jiuwenbox.server.runtime import process as process_module

    runtime = process_module.ProcessRuntime()
    monkeypatch.setattr(process_module.sys, "platform", "linux")

    monkeypatch.setattr(process_module.shutil, "which", lambda _name: None)
    reason = runtime.check_available()
    assert isinstance(reason, str) and "bwrap" in reason

    monkeypatch.setattr(process_module.shutil, "which", lambda _name: "/usr/bin/bwrap")
    assert runtime.check_available() is None

    monkeypatch.setattr(process_module.sys, "platform", "win32")
    monkeypatch.setattr(process_module.shutil, "which", lambda _name: None)
    assert runtime.check_available() is None


@pytest.mark.asyncio
async def test_create_sandbox_rejects_before_persisting(tmp_path) -> None:
    runtime = SimpleNamespace(
        check_available=lambda: "bwrap executable not found on PATH",
        create=AsyncMock(return_value=123),
        cleanup=AsyncMock(),
    )
    manager = _manager(tmp_path, runtime)
    manager.policy = _minimal_policy()

    with pytest.raises(SandboxUnavailableError, match="bwrap"):
        await manager.create_sandbox(SandboxSpec(env={}))

    assert getattr(manager, "_sandboxes") == {}
    assert getattr(manager, "_policies") == {}
    assert list((tmp_path / "policies").glob("*_sandbox_policy.yaml")) == []
    runtime.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_sandbox_proceeds_when_probe_raises(tmp_path) -> None:
    def _boom() -> str | None:
        raise RuntimeError("probe exploded")

    runtime = SimpleNamespace(
        check_available=_boom,
        create=AsyncMock(return_value=123),
        cleanup=AsyncMock(),
    )
    manager = _manager(tmp_path, runtime)
    manager.policy = _minimal_policy()

    ref = await manager.create_sandbox(SandboxSpec(env={}))

    assert ref.phase == SandboxPhase.READY
    assert getattr(manager, "_sandboxes")[ref.id] is ref
    runtime.create.assert_awaited_once()


def test_api_returns_503_and_health_reports_unsupported(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from jiuwenbox.server import app as app_module

    class _UnavailableManager:
        runtime = SimpleNamespace(check_available=lambda: "bwrap executable not found on PATH")

        async def list_sandboxes(self):
            return []

        async def create_sandbox(self, *args, **kwargs):
            raise SandboxUnavailableError("bwrap executable not found on PATH")

    fake = _UnavailableManager()
    monkeypatch.setattr(app_module, "_sandbox_manager", fake)
    monkeypatch.setattr(app_module, "get_manager", lambda: fake)

    client = TestClient(app_module.app, raise_server_exceptions=False)

    resp = client.post("/api/v1/sandboxes", json={})
    assert resp.status_code == 503
    body = resp.json()
    assert body["error"] == "sandbox_unavailable"
    assert "bwrap" in body["detail"]

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["sandbox_supported"] is False


def test_api_health_reports_supported_when_probe_passes(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from jiuwenbox.server import app as app_module

    class _AvailableManager:
        runtime = SimpleNamespace(check_available=lambda: None)

        async def list_sandboxes(self):
            return []

    fake = _AvailableManager()
    monkeypatch.setattr(app_module, "_sandbox_manager", fake)

    client = TestClient(app_module.app, raise_server_exceptions=False)
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["sandbox_supported"] is True
