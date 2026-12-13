# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Owned subprocesses are reaped only when their start identity still matches."""

import os
import signal
from types import SimpleNamespace

import pytest

from jiuwenswarm.common import owned_subprocess as owned


@pytest.fixture(autouse=True)
def _clear_owned_registry():
    with owned._LOCK:
        previous = dict(owned._OWNED)
        owned._OWNED.clear()
    try:
        yield
    finally:
        with owned._LOCK:
            owned._OWNED.clear()
            owned._OWNED.update(previous)


def test_patched_popen_factory_does_not_raise(monkeypatch):
    import subprocess

    monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_kwargs: None)
    owned.register_popen(SimpleNamespace(pid=9), process_group=False, label="dingtalk")
    assert owned.stop_owned_process(9) is False


def test_non_popen_registration_is_ignored():
    owned.register_popen(SimpleNamespace(pid=5), process_group=False, label="mail")
    assert owned.stop_owned_process(5) is False


def test_unknown_pid_is_not_signalled():
    assert owned.stop_owned_process(999999) is False


def test_identity_mismatch_does_not_signal(monkeypatch):
    calls = []
    monkeypatch.setattr(owned, "read_process_identity", lambda pid: 1.0)
    monkeypatch.setattr(owned, "_same_process", lambda pid, identity: False)
    monkeypatch.setattr(owned.os, "kill", lambda pid, sig: calls.append((pid, sig)))

    owned.register_spawned_pid(43210, process_group=False, label="mcp")
    assert owned.stop_owned_process(43210) is False
    assert calls == []


def test_children_are_terminated_before_the_parent(monkeypatch):
    order = []

    class Child:
        def terminate(self):
            order.append("child-term")

        def is_running(self):
            return True

        def kill(self):
            order.append("child-kill")

    class Parent:
        def children(self, recursive=True):
            return [Child()]

    monkeypatch.setattr(owned, "read_process_identity", lambda pid: 1.0)
    monkeypatch.setattr(owned, "_same_process", lambda pid, identity: True)
    monkeypatch.setattr(owned.psutil, "Process", lambda pid: Parent())
    monkeypatch.setattr(owned.os, "kill", lambda pid, sig: order.append(("parent", sig)))
    monkeypatch.setattr(owned, "_wait_briefly", lambda pid, identity: None)

    owned.register_spawned_pid(43211, process_group=False, label="mcp")
    assert owned.stop_owned_process(43211) is True
    force = getattr(signal, "SIGKILL", signal.SIGTERM)
    assert order.index("child-term") < order.index(("parent", signal.SIGTERM))
    assert ("parent", force) in order
    assert "child-kill" in order


def test_registered_killer_does_not_signal_the_host_pid(monkeypatch):
    calls = []
    monkeypatch.setattr(owned.os, "kill", lambda pid, sig: calls.append((pid, sig)))

    owned.register_owned_killer(77, lambda: calls.append("killer"), label="sandbox")
    assert owned.stop_owned_process(77) is True
    assert calls == ["killer"]


def test_terminate_children_ignores_objects_without_a_process_tree():
    process = SimpleNamespace(pid=123, terminate=lambda: None, kill=lambda: None)
    owned.terminate_children(process)
