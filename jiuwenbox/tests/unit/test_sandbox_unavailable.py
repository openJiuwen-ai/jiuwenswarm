# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Create must fail explicitly when the host lacks ``bwrap`` (no 201).

Covers three layers:
1. ``ProcessRuntime.check_available`` probes ``bwrap`` via ``shutil.which``;
2. ``SandboxManager.create_sandbox`` raises ``SandboxUnavailableError`` before
   registering a sandbox when the runtime is unavailable;
3. ``POST /api/v1/sandboxes`` maps that to 503 ``sandbox_unavailable`` and
   ``/health`` exposes ``sandbox_supported=false``.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenbox.models.policy import SecurityPolicy
from jiuwenbox.models.sandbox import SandboxSpec
from jiuwenbox.server.runtime.errors import SandboxUnavailableError
from jiuwenbox.server.sandbox_manager import SandboxManager


def test_check_available_reports_missing_bwrap(monkeypatch) -> None:
    if sys.platform == "win32":
        pytest.skip("bwrap probe only applies to the Linux process runtime")

    from jiuwenbox.server.runtime import process as process_runtime

    monkeypatch.setattr(process_runtime.shutil, "which", lambda _name: None)
    reason = process_runtime.ProcessRuntime().check_available()

    assert reason is not None
    assert "bwrap" in reason


def test_check_available_when_bwrap_present(monkeypatch) -> None:
    if sys.platform == "win32":
        pytest.skip("bwrap probe only applies to the Linux process runtime")

    from jiuwenbox.server.runtime import process as process_runtime

    monkeypatch.setattr(
        process_runtime.shutil, "which", lambda _name: "/usr/bin/bwrap"
    )

    assert process_runtime.ProcessRuntime().check_available() is None


@pytest.mark.asyncio
async def test_create_sandbox_raises_without_registering(tmp_path) -> None:
    runtime = SimpleNamespace(
        check_available=lambda: "bwrap executable not found on PATH",
    )
    manager = SandboxManager(
        runtime=runtime,
        audit_logger=Mock(),
        state_dir=tmp_path,
        policy_reader=Mock(),
    )

    with pytest.raises(SandboxUnavailableError):
        # The probe runs after the runtime is resolved, so hand the manager a
        # valid policy instead of relying on the failure happening before
        # policy resolution.
        await manager.create_sandbox(SandboxSpec(env={}), policy_data=SecurityPolicy())

    # The failure must happen before registration/persist so no PROVISIONING
    # or ERROR orphan is left behind.
    assert await manager.list_sandboxes() == []


def test_create_endpoint_returns_503_when_unavailable(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from jiuwenbox.server import app as app_module

    class _FakeManager:
        async def create_sandbox(self, *args, **kwargs):
            raise SandboxUnavailableError(
                "bwrap executable not found on PATH"
            )

    monkeypatch.setattr(app_module, "get_manager", lambda: _FakeManager())
    client = TestClient(app_module.create_app())

    response = client.post("/api/v1/sandboxes", json={})

    assert response.status_code == 503
    body = response.json()
    assert body["error"] == "sandbox_unavailable"
    assert "bwrap" in body["detail"]


def test_health_reports_sandbox_unavailable(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from jiuwenbox.server import app as app_module

    fake_manager = SimpleNamespace(
        runtime=SimpleNamespace(
            check_available=lambda: "bwrap executable not found on PATH",
        ),
        list_sandboxes=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(app_module, "_sandbox_manager", fake_manager)
    client = TestClient(app_module.create_app())

    body = client.get("/health").json()

    assert body["sandbox_supported"] is False
