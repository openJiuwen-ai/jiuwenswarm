# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from pathlib import Path

import pytest

from jiuwenswarm.common.native_picker import policy
from jiuwenswarm.dotenv_early import load_dotenv_runtime


@pytest.mark.parametrize(
    "env, platform, default_intent, expected",
    [
        ({"DISPLAY": ":0"}, "linux", True, True),
        ({}, "linux", True, False),
        ({"DISPLAY": ":0", "SSH_CONNECTION": "1"}, "linux", True, False),
        ({"JIUWENSWARM_HEADLESS": "1", "DISPLAY": ":0"}, "linux", True, True),
        ({}, "win32", True, True),
        ({"JIUWENSWARM_DESKTOP": "1"}, "win32", False, True),
        ({"JIUWENSWARM_DESKTOP": "1", "WAYLAND_DISPLAY": "wayland-1"}, "linux", False, True),
        ({"DISPLAY": ":0"}, "linux", False, False),
        ({policy.NATIVE_PICKER_ALLOWED_ENV: "1", "DISPLAY": ":0"}, "linux", False, True),
        ({policy.NATIVE_PICKER_ALLOWED_ENV: "1"}, "linux", False, False),
        ({policy.NATIVE_PICKER_ALLOWED_ENV: "0", "DISPLAY": ":0"}, "linux", True, False),
        (
            {"JIUWENSWARM_EDITION": "enterprise", policy.NATIVE_PICKER_ALLOWED_ENV: "1"},
            "win32",
            True,
            False,
        ),
        (
            {
                "JIUWENSWARM_RUNTIME_PROFILE": "agentos",
                policy.NATIVE_PICKER_ALLOWED_ENV: "1",
                "DISPLAY": ":0",
            },
            "linux",
            True,
            False,
        ),
    ],
)
def test_resolve_native_picker_allowed(
    env: dict, platform: str, default_intent: bool, expected: bool
):
    assert policy.resolve_native_picker_allowed(
        env, platform=platform, default_intent=default_intent
    ) is expected


def test_frozen_capability_ignores_runtime_env_mutations(monkeypatch):
    monkeypatch.setattr(policy, "_ALLOWED", None)
    monkeypatch.setenv(policy.NATIVE_PICKER_ALLOWED_ENV, "0")
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    assert policy.arm_native_picker(default_intent=True) is False

    monkeypatch.setenv(policy.NATIVE_PICKER_ALLOWED_ENV, "1")
    assert policy.native_picker_allowed() is False


def test_enterprise_denied_even_with_precomputed_allow(monkeypatch):
    monkeypatch.setattr(policy, "_ALLOWED", None)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv(policy.NATIVE_PICKER_ALLOWED_ENV, "1")
    monkeypatch.setenv("DISPLAY", ":0")
    assert policy.arm_native_picker(default_intent=True) is False


def test_dotenv_reload_preserves_launcher_picker_capability(tmp_path: Path, monkeypatch):
    dotenv = tmp_path / ".env"
    dotenv.write_text(f"{policy.NATIVE_PICKER_ALLOWED_ENV}=1\n", encoding="utf-8")
    monkeypatch.setenv(policy.NATIVE_PICKER_ALLOWED_ENV, "0")

    assert load_dotenv_runtime(dotenv, override=True) is True
    import os

    assert os.environ[policy.NATIVE_PICKER_ALLOWED_ENV] == "0"
