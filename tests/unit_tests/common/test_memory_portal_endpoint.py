# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A Portal registration whose publisher died is stale, not current (#8400)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.common import memory_portal_endpoint as endpoint_module


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(endpoint_module.paths, "get_user_workspace_dir", lambda: tmp_path)
    return tmp_path


def _record_path(workspace: Path) -> Path:
    return workspace / "run" / "memory-portal.json"


def _rewrite(workspace: Path, **changes: object) -> None:
    path = _record_path(workspace)
    record = json.loads(path.read_text(encoding="utf-8"))
    record.update(changes)
    path.write_text(json.dumps(record), encoding="utf-8")


def test_live_registration_is_current(workspace: Path) -> None:
    published = endpoint_module.publish_portal_endpoint(18765)

    assert published.is_current()
    assert endpoint_module.read_portal_port() == 18765


def test_registration_left_by_a_dead_publisher_is_not_current(workspace: Path) -> None:
    published = endpoint_module.publish_portal_endpoint(18765)
    _rewrite(workspace, pid=999999)

    assert not published.is_current()
    assert endpoint_module.read_portal_port() is None


def test_reused_pid_with_a_different_start_time_is_not_current(workspace: Path) -> None:
    published = endpoint_module.publish_portal_endpoint(18765)
    _rewrite(workspace, started="0.0")

    assert not published.is_current()
    assert endpoint_module.read_portal_port() is None


def test_removal_only_withdraws_its_own_generation(workspace: Path) -> None:
    published = endpoint_module.publish_portal_endpoint(18765)
    replacement = endpoint_module.publish_portal_endpoint(18766)

    published.remove()

    assert replacement.is_current()
    assert endpoint_module.read_portal_port() == 18766