# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for ClockBase and early mark replay."""

from __future__ import annotations

import time

from jiuwenswarm.runtime_trace.clock import ClockBase


def test_unix_conversion_is_linear() -> None:
    # The base samples wall time before monotonic time, so a converted "now" can
    # legitimately precede a wall sample taken just after construction. Assert
    # the conversion's defining property instead of a wall-clock window.
    clock = ClockBase()
    first = time.monotonic_ns()
    second = first + 1_000_000_000
    assert clock.to_unix_nano(second) - clock.to_unix_nano(first) == second - first


def test_marks_are_monotonic_and_named() -> None:
    clock = ClockBase()
    clock.mark("config")
    clock.mark("ipc_listening")
    names = [name for name, _ in clock.early_marks]
    assert names == ["main_entry", "config", "ipc_listening"]
    stamps = [stamp for _, stamp in clock.early_marks]
    assert stamps == sorted(stamps)


def test_replayed_defaults_to_false() -> None:
    assert ClockBase().replayed is False
