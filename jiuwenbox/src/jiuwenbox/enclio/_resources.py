# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Per-run resources owned by the supervisor and its caller."""

from __future__ import annotations

import math
import os
import select
import time
from pathlib import Path

from jiuwenbox.supervisor import cgroup
from jiuwenbox.supervisor.cgroup import CgroupLimitsLike

from ._linux import kill_pidfd

_CGROUP_RETRY_SECONDS = 0.02


def possible_groups(run_id: str, limits: CgroupLimitsLike) -> list[Path]:
    return cgroup.possible_group_paths(run_id, limits)


def _verify_limits(handle: cgroup.CgroupHandle, policy: CgroupLimitsLike) -> None:
    def value(filename: str) -> str:
        for path in handle.paths:
            field = path / filename
            if field.is_file():
                return field.read_text().strip()
        raise OSError("missing_controller")

    v2 = handle.backend is cgroup.CgroupBackend.V2
    if policy.memory_max is not None:
        actual = int(value("memory.max" if v2 else "memory.limit_in_bytes"))
        if not 0 < actual or abs(actual - policy.memory_max) >= os.sysconf("SC_PAGESIZE"):
            raise ValueError("memory_limit_mismatch")
    if policy.cpu_max is not None:
        actual = (tuple(map(int, value("cpu.max").split())) if v2 else
                  (int(value("cpu.cfs_quota_us")), int(value("cpu.cfs_period_us"))))
        if actual != policy.cpu_max:
            raise ValueError("cpu_limit_mismatch")
    if policy.pids_max is not None and int(value("pids.max")) != policy.pids_max:
        raise ValueError("pid_limit_mismatch")


def _clean_cgroups(paths: list[Path]) -> bool:
    clean = True
    for path in paths:
        try:
            events = path / "cgroup.events"
            if events.is_file():
                if "populated 0" not in events.read_text().splitlines():
                    (path / "cgroup.kill").write_text("1")
                    clean = False
                    continue
            elif (path / "cgroup.procs").read_text().strip():
                # v1 PIDs are only inspected here. Numeric PID reuse is
                # avoided by killing registered trees via their pidfds.
                clean = False
                continue
            path.rmdir()
        except FileNotFoundError:
            clean &= not path.exists()
        except OSError:
            clean = False
    return clean


def cleanup(paths: list[Path], tracked: list[int], seconds: float, lifetime: int | None) -> bool:
    end = time.monotonic() + seconds
    unconfirmed = False
    for fd in reversed(tracked):
        try:
            kill_pidfd(fd)
        except OSError:
            unconfirmed = True

    pending_pidfds: set[int] = set(tracked)
    proxy_gone = lifetime is None
    poller: select.poll | None = None
    if pending_pidfds or not proxy_gone:
        try:
            poller = select.poll()
        except OSError:
            unconfirmed = True
            pending_pidfds.clear()
            proxy_gone = True
        else:
            for fd in list(pending_pidfds):
                try:
                    poller.register(fd, select.POLLIN)
                except OSError:
                    unconfirmed = True
                    pending_pidfds.discard(fd)
            if lifetime is not None:
                # Register POLLHUP only (not POLLIN): POLLIN alone only proves
                # data was written, whereas POLLHUP proves all write ends
                # (proxy + every worker) have closed.
                try:
                    poller.register(lifetime, select.POLLHUP)
                except OSError:
                    unconfirmed = True
                    proxy_gone = True

    def _unregister(fd: int) -> None:
        if poller is None:
            return
        try:
            poller.unregister(fd)
        except (KeyError, OSError):
            pass

    def _drain_events(timeout_ms: int) -> None:
        nonlocal proxy_gone, unconfirmed
        if poller is None or (not pending_pidfds and proxy_gone):
            return
        try:
            events = poller.poll(timeout_ms)
        except OSError:
            # Stop polling on fatal poll() errors (e.g. seccomp EPERM) while
            # letting the loop finish any remaining cgroup cleanup and return False.
            unconfirmed = True
            pending_pidfds.clear()
            proxy_gone = True
            return
        for fd, revents in events:
            if lifetime is not None and fd == lifetime:
                if revents & select.POLLHUP:
                    proxy_gone = True
                    _unregister(fd)
                elif revents & (select.POLLERR | select.POLLNVAL):
                    unconfirmed = True
                    proxy_gone = True
                    _unregister(fd)
            elif fd in pending_pidfds:
                if revents & (select.POLLERR | select.POLLNVAL):
                    unconfirmed = True
                    pending_pidfds.discard(fd)
                    _unregister(fd)
                elif revents & select.POLLIN:
                    pending_pidfds.discard(fd)
                    _unregister(fd)

    while True:
        _drain_events(0)
        cgroups_clean = _clean_cgroups(paths)
        if cgroups_clean and proxy_gone and not pending_pidfds:
            return not unconfirmed
        remaining = end - time.monotonic()
        if remaining <= 0:
            return False
        if pending_pidfds or not proxy_gone:
            wait_seconds = min(remaining, _CGROUP_RETRY_SECONDS) if not cgroups_clean else remaining
            _drain_events(max(1, math.ceil(wait_seconds * 1000)))
        else:
            time.sleep(min(remaining, _CGROUP_RETRY_SECONDS))


class RunResources:
    """Keep cleanup handles until both execution and cleanup have completed."""

    def __init__(self, run_id: str, limits: CgroupLimitsLike):
        self.candidates = possible_groups(run_id, limits) if not limits.is_empty() else []
        self.paths: list[Path] = []
        # tracked 登记了三个进程，分别是 bwrap/proxy/沙箱init，并没有登记 proxy worker
        self.tracked: list[int] = []
        self.lifetime: int | None = None

    def prepare_groups(self) -> bool:
        if any(path.exists() for path in self.candidates):
            return False
        self.paths = list(self.candidates)
        return True

    def cleanup(self, seconds: float) -> bool:
        return cleanup(self.paths, self.tracked, seconds, self.lifetime)

    def close(self) -> bool:
        """Close every owned FD individually without raising; return False if any close failed."""
        closed_ok = True
        tracked, self.tracked = self.tracked, []
        lifetime, self.lifetime = self.lifetime, None
        for fd in tracked:
            try:
                os.close(fd)
            except OSError:
                closed_ok = False
        if lifetime is not None:
            try:
                os.close(lifetime)
            except OSError:
                closed_ok = False
        return closed_ok
