# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Removing a custom agent must not delete a concurrent reinstall (#7990)."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest

from jiuwenswarm.common import custom_agent_runtime as runtime


def test_install_directory_is_removed_while_the_registry_lock_is_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = {"demo": {"name": "demo"}}
    lock_depth = {"value": 0}
    removed_at_depth: list[int] = []
    (tmp_path / "demo").mkdir()

    @contextmanager
    def fake_lock():
        lock_depth["value"] += 1
        try:
            yield
        finally:
            lock_depth["value"] -= 1

    def fake_rmtree(target: object, ignore_errors: bool = False) -> None:
        removed_at_depth.append(lock_depth["value"])

    monkeypatch.setattr(runtime, "_REGISTRY_LOCK", fake_lock())
    monkeypatch.setattr(runtime, "_read_registry", lambda: dict(registry))
    monkeypatch.setattr(runtime, "_write_registry", lambda data: (registry.clear(), registry.update(data)))
    monkeypatch.setattr(runtime, "custom_agents_root", lambda: tmp_path)
    monkeypatch.setattr(runtime.shutil, "rmtree", fake_rmtree)

    runtime.remove_custom_agent("demo")

    assert removed_at_depth == [1]
    assert "demo" not in registry


def test_missing_agent_still_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "_read_registry", dict)
    monkeypatch.setattr(runtime, "_write_registry", lambda data: None)

    with pytest.raises(runtime.CustomAgentError):
        runtime.remove_custom_agent("ghost")
