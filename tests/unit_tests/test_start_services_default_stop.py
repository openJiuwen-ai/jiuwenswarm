# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Restarting the default instance without a PID file must not crash (#7461)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jiuwenswarm import start_services


def _default_command(pid: int | None) -> SimpleNamespace:
    return SimpleNamespace(
        name="default",
        is_default=True,
        config=SimpleNamespace(name="default"),
        status=SimpleNamespace(pid=pid),
    )


def test_default_stop_skips_tree_cleanup_when_pid_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    cmd = _default_command(None)
    monkeypatch.setattr(start_services, "read_pid_file", lambda config: None)
    monkeypatch.setattr(start_services, "_default_env_port_extras", lambda: None)
    tree = Mock(side_effect=AssertionError("terminate_service_tree must not get pid=None"))
    monkeypatch.setattr(start_services, "terminate_service_tree", tree)
    stop = Mock(return_value=True)
    monkeypatch.setattr(start_services, "stop_instance_process", stop)

    assert start_services.do_stop_instance(cmd) == 0
    tree.assert_not_called()
    stop.assert_called_once()


def test_default_stop_still_cleans_the_service_tree_when_pid_is_known(monkeypatch: pytest.MonkeyPatch) -> None:
    cmd = _default_command(4321)
    monkeypatch.setattr(start_services, "read_pid_file", lambda config: None)
    monkeypatch.setattr(start_services, "_default_env_port_extras", lambda: None)
    tree = Mock()
    monkeypatch.setattr(start_services, "terminate_service_tree", tree)
    monkeypatch.setattr(start_services, "stop_instance_process", Mock(return_value=True))

    assert start_services.do_stop_instance(cmd) == 0
    tree.assert_called_once_with(4321, timeout=10.0)
