# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Startup wiring tests for the trusted Web native-picker capability."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm import start_services
from jiuwenswarm.common.native_picker import policy
from jiuwenswarm.server.supervisor.worker_process import WorkerProcess


class _EnvCaptured(RuntimeError):
    def __init__(self, env: dict[str, str]) -> None:
        super().__init__("env captured")
        self.env = env


def test_start_services_passes_pre_dotenv_capability_to_children(tmp_path: Path, monkeypatch):
    seen: dict[str, dict[str, str]] = {}

    def fake_popen(_cmd, **kwargs):
        seen["env"] = kwargs["env"]
        return SimpleNamespace(pid=1234)

    monkeypatch.setattr(start_services.subprocess, "Popen", fake_popen)
    expected = "1" if start_services._STARTUP_PICKER_ALLOWED else "0"
    runtime_value = "0" if expected == "1" else "1"
    monkeypatch.setenv(policy.NATIVE_PICKER_ALLOWED_ENV, runtime_value)

    start_services._start_process("app", [sys.executable, "-c", "pass"], tmp_path)
    assert seen["env"][policy.NATIVE_PICKER_ALLOWED_ENV] == expected
    assert seen["env"][policy.NATIVE_PICKER_ALLOWED_ENV] != runtime_value


def test_debug_launcher_env_chain_resolves_native_on_gui_and_denies_headless():
    # debug launcher sets JIUWENSWARM_HEADLESS=1 to hide console windows only.
    assert policy.resolve_native_picker_allowed(
        {"JIUWENSWARM_HEADLESS": "1", "DISPLAY": ":0"},
        platform="linux",
        default_intent=True,
    ) is True
    assert policy.resolve_native_picker_allowed(
        {"JIUWENSWARM_HEADLESS": "1"}, platform="win32", default_intent=True
    ) is True

    assert policy.resolve_native_picker_allowed(
        {"JIUWENSWARM_HEADLESS": "1"}, platform="linux", default_intent=True
    ) is False
    assert policy.resolve_native_picker_allowed(
        {"DISPLAY": ":0", "SSH_CONNECTION": "host", "JIUWENSWARM_HEADLESS": "1"},
        platform="linux",
        default_intent=True,
    ) is False
    assert policy.resolve_native_picker_allowed(
        {"JIUWENSWARM_RUNTIME_PROFILE": "agentos", "DISPLAY": ":0"},
        platform="linux",
        default_intent=True,
    ) is False


async def test_worker_spawn_inherits_frozen_picker_capability(tmp_path: Path, monkeypatch):
    monkeypatch.setenv(policy.NATIVE_PICKER_ALLOWED_ENV, "1")
    worker = WorkerProcess(socket_path="", host="127.0.0.1", port=0)
    worker._stderr_path = tmp_path / "worker.stderr.log"
    worker._diagnostic_path = tmp_path / "worker.diag.log"
    monkeypatch.setattr(
        "subprocess.Popen",
        lambda *a, **kw: (_ for _ in ()).throw(_EnvCaptured(kw["env"])),
    )

    with pytest.raises(_EnvCaptured) as caught:
        await worker.spawn()
    assert caught.value.env[policy.NATIVE_PICKER_ALLOWED_ENV] == "1"
