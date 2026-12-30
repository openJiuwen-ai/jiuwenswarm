# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Background pool of sandboxes parked before the request filesystem is applied.

Network, cgroup, seccomp and the server default filesystem are applied when
a slot is parked. Checkout bind-mounts any additional request filesystem and
only then drops privileges and applies Landlock. ``JIUWENBOX_WARM_POOL`` is
the number of parked sandboxes. ``0`` turns the pool off. The default is 8.
The server accepts requests while those sandboxes are still being parked.
``JIUWENBOX_WARM_POOL_WORKERS`` is
how many threads park sandboxes at once. The default is 4. Checkout talks to
that same number of mount helpers. After a checkout the pool waits
``JIUWENBOX_WARM_POOL_REFILL_DELAY_MS`` (default 300) before parking a
replacement, unless fewer than a quarter of the slots are left.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING

from jiuwenbox.models.policy import NetworkPolicy, ProcessPolicy, SecurityPolicy
from jiuwenbox.supervisor.bwrap import BwrapConfig
from jiuwenbox.supervisor.landlock import encode_landlock_payload, extend_landlock_payload
from jiuwenbox.supervisor.network import uplink_subnets_compatible

if TYPE_CHECKING:
    from jiuwenbox.server.runtime.process import ProcessRuntime

logger = logging.getLogger(__name__)

ENV_WARM_POOL = "JIUWENBOX_WARM_POOL"
ENV_WARM_POOL_WORKERS = "JIUWENBOX_WARM_POOL_WORKERS"
ENV_WARM_POOL_REFILL_DELAY_MS = "JIUWENBOX_WARM_POOL_REFILL_DELAY_MS"
DEFAULT_WARM_POOL_SIZE = 8
DEFAULT_WARM_POOL_WORKERS = 4
DEFAULT_WARM_POOL_REFILL_DELAY_MS = 300
# How often a full pool looks again. Short, so the delay above is not rounded up.
_REFILL_POLL_SECONDS = 0.05
# Consecutive park failures wait 1s, 2s, 4s, ... capped here so a broken
# template cannot spin the filler threads and iptables restore path.
_PARK_FAIL_BACKOFF_INITIAL_SECONDS = 1.0
_PARK_FAIL_BACKOFF_MAX_SECONDS = 30.0


def warm_pool_size() -> int:
    """Return the configured pool depth. Unset means 8. ``0`` disables it."""
    raw = os.environ.get(ENV_WARM_POOL)
    if raw is None or not raw.strip():
        return DEFAULT_WARM_POOL_SIZE
    try:
        return max(0, int(raw.strip()))
    except ValueError:
        logger.warning("Ignoring invalid %s=%r", ENV_WARM_POOL, raw)
        return 0


def warm_pool_refill_delay_s() -> float:
    """How long to wait after a checkout before parking a replacement.

    Unset means 0.3s. ``0`` refills immediately. A bad value falls back to 0.3s.
    """
    raw = os.environ.get(ENV_WARM_POOL_REFILL_DELAY_MS)
    if raw is None or not raw.strip():
        return DEFAULT_WARM_POOL_REFILL_DELAY_MS / 1000.0
    try:
        return max(0.0, int(raw.strip()) / 1000.0)
    except ValueError:
        logger.warning("Ignoring invalid %s=%r", ENV_WARM_POOL_REFILL_DELAY_MS, raw)
        return DEFAULT_WARM_POOL_REFILL_DELAY_MS / 1000.0


def warm_pool_low_watermark(size: int) -> int:
    """Refill immediately once fewer than this many slots are parked.

    A quarter of the pool, rounded up. Below that the next burst would miss
    and fall through to a cold create.
    """
    if size <= 0:
        return 0
    return (size + 3) // 4


def warm_pool_park_fail_delay(streak: int) -> float:
    """Return how long to wait after ``streak`` consecutive park failures.

    ``streak`` is 1 for the first failure. The delay doubles each time and
    stops at :data:`_PARK_FAIL_BACKOFF_MAX_SECONDS`.
    """
    if streak <= 0:
        return 0.0
    delay = _PARK_FAIL_BACKOFF_INITIAL_SECONDS * (2 ** (streak - 1))
    return min(_PARK_FAIL_BACKOFF_MAX_SECONDS, delay)


def warm_pool_workers() -> int:
    """Return how many sandboxes the pool parks at the same time.

    Unset means 4. A bad value falls back to 4. ``1`` keeps the pool on a
    single filler thread.
    """
    raw = os.environ.get(ENV_WARM_POOL_WORKERS)
    if raw is None or not raw.strip():
        return DEFAULT_WARM_POOL_WORKERS
    try:
        return max(1, int(raw.strip()))
    except ValueError:
        logger.warning("Ignoring invalid %s=%r", ENV_WARM_POOL_WORKERS, raw)
        return DEFAULT_WARM_POOL_WORKERS


_COMPARED_POLICIES = ("network", "cgroup", "namespace", "syscall")
_MISMATCH_VALUE_LIMIT = 180


def warm_pool_mismatches(template: SecurityPolicy, request: SecurityPolicy) -> list[str]:
    """Return why ``request`` cannot take a slot parked from ``template``.

    An empty list means the request is compatible. Each entry names one
    differing field and both values. Filesystem, run-as and environment are
    applied at checkout and are not compared.
    """
    reasons: list[str] = []
    request_landlock = request.landlock.compatibility
    template_landlock = template.landlock.compatibility
    if request_landlock == "disabled" or request_landlock != template_landlock:
        note = ""
        if request_landlock == "disabled":
            note = " (warm pool cannot serve a sandbox with Landlock disabled)"
        reasons.append(
            f"landlock.compatibility request={request_landlock!r} "
            f"template={template_landlock!r}{note}"
        )
    template_network, request_network = _networks_for_compare(template, request)
    for name in _COMPARED_POLICIES:
        if name == "network":
            template_value, request_value = template_network, request_network
        else:
            template_value = getattr(template, name)
            request_value = getattr(request, name)
        reasons.extend(_policy_diffs(name, template_value, request_value))
    return reasons


def _networks_for_compare(
    template: SecurityPolicy,
    request: SecurityPolicy,
) -> tuple[NetworkPolicy, NetworkPolicy]:
    """Hide ``uplink.subnet`` when the parked pool can serve the request.

    ``nat`` and ``interface`` stay visible to the field comparison. A subnet
    that cannot serve the request keeps its original text, so the mismatch
    log still names both values.
    """
    template_network = template.network
    request_network = request.network
    if not uplink_subnets_compatible(
        template_network.uplink.subnet,
        request_network.uplink.subnet,
    ):
        return template_network, request_network
    return (
        template_network.model_copy(update={
            "uplink": template_network.uplink.model_copy(update={"subnet": ""}),
        }),
        request_network.model_copy(update={
            "uplink": request_network.uplink.model_copy(update={"subnet": ""}),
        }),
    )


def warm_pool_compatible(template: SecurityPolicy, request: SecurityPolicy) -> bool:
    """True when a parked slot can serve this request.

    Filesystem, run-as (a name or a number) and environment are applied at
    checkout. The slot's user namespace already identity-maps every id in
    ``0 .. 65535``, so ``setuid`` to the resolved user succeeds.
    Landlock must stay enabled: the parked process already mounted the
    server default filesystem, and without Landlock those paths would stay
    visible.
    """
    return not warm_pool_mismatches(template, request)


def _policy_diffs(path: str, template: object, request: object) -> list[str]:
    if template == request:
        return []
    fields = getattr(type(template), "model_fields", None)
    if fields and type(template) is type(request):
        found: list[str] = []
        for name in fields:
            found.extend(_policy_diffs(
                f"{path}.{name}",
                getattr(template, name),
                getattr(request, name),
            ))
        if found:
            return found
    return [
        f"{path} request={_brief(request)} template={_brief(template)}",
    ]


def _brief(value: object) -> str:
    rendered = getattr(value, "value", None)
    text = repr(rendered if isinstance(rendered, str) else value)
    if len(text) <= _MISMATCH_VALUE_LIMIT:
        return text
    return text[: _MISMATCH_VALUE_LIMIT - 3] + "..."


def boot_policy(template: SecurityPolicy) -> SecurityPolicy:
    """Policy used to start a parked process.

    The slot keeps the filesystem of the server default policy, so every
    bind mount loaded with jiuwenbox is present before checkout. The process
    stays uid 0 inside an identity user-id map until checkout setuid/setgid.
    """
    return template.model_copy(deep=True, update={
        "process": ProcessPolicy(run_as_user="0", run_as_group="0"),
    })


def mount_specs(policy: SecurityPolicy, extra_binds: list[dict[str, str]]) -> list[dict]:
    """Host binds the checkout helper must attach, parents before children."""
    config = BwrapConfig.from_policy(policy, ["true"])
    specs: list[dict] = []
    for src, dst in config.ro_binds:
        specs.append({"src": src, "dst": dst, "ro": True})
    for src, dst in [*config.rw_binds, *config.device_binds]:
        specs.append({"src": src, "dst": dst, "ro": False})
    for entry in extra_binds:
        specs.append({
            "src": entry["host_path"],
            "dst": entry["sandbox_path"],
            "ro": False,
        })
    specs.sort(key=lambda item: item["dst"].count("/"))
    return specs


def added_mounts(template: list[dict], request: list[dict]) -> list[dict] | None:
    """Mounts in ``request`` that the parked template does not already have.

    ``None`` means checkout must replay every mount: a template mount was
    removed or replaced, or a new mount would cover an existing destination
    (including ``/``). A child of an existing mount is an addition.
    """
    template_by_dst = {item["dst"]: item for item in template}
    seen: dict[str, dict] = {}
    extra: list[dict] = []
    for item in request:
        dst = item["dst"]
        if dst in seen:
            previous = seen[dst]
            if (previous["src"], bool(previous["ro"])) != (item["src"], bool(item["ro"])):
                return None
            continue
        seen[dst] = item
        if _covers_existing(dst, template_by_dst):
            return None
        current = template_by_dst.get(dst)
        if current is None:
            extra.append(item)
            continue
        if (current["src"], bool(current["ro"])) != (item["src"], bool(item["ro"])):
            return None
    if any(dst not in seen for dst in template_by_dst):
        return None
    return extra


def _covers_existing(dst: str, existing: dict[str, dict]) -> bool:
    if dst == "/":
        return True
    prefix = dst.rstrip("/") + "/"
    return any(other.startswith(prefix) for other in existing)


class _MountClient:
    """Talks to the long-lived single-threaded mount helper."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._next_id = 0
        self._private_bind_noted = False

    def start(self) -> None:
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "jiuwenbox.supervisor.mount_helper"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.stdin is not None:
            proc.stdin.close()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()

    def apply(self, pid: int, user_ns: bool, mounts: list[dict]) -> None:
        proc = self._proc
        if not self._helper_ready(proc):
            raise RuntimeError("mount helper is not running")
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            proc.stdin.write(json.dumps({
                "id": request_id,
                "pid": pid,
                "user_ns": user_ns,
                "mounts": mounts,
            }))
            proc.stdin.write("\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
        if not line:
            raise RuntimeError("mount helper closed its stdout")
        reply = json.loads(line)
        if not reply.get("ok"):
            raise RuntimeError(str(reply.get("error") or "mount helper failed"))
        if reply.get("propagation") == "private-bind" and not self._private_bind_noted:
            self._private_bind_noted = True
            logger.info(
                "mount_setattr is not available; warm checkout privatizes "
                "binds in a private mount namespace",
            )

    @staticmethod
    def _helper_ready(proc: subprocess.Popen[str] | None) -> bool:
        if proc is None or proc.poll() is not None:
            return False
        return proc.stdin is not None and proc.stdout is not None


class _MountPool:
    """Several single-threaded mount helpers.

    Each helper owns one stdin/stdout pipe, so each one still serves a single
    checkout at a time. Different helpers run at the same time.
    """

    def __init__(self, count: int) -> None:
        self._helpers = [_MountClient() for _ in range(max(1, count))]
        self._free: queue.Queue[_MountClient] = queue.Queue()
        for helper in self._helpers:
            self._free.put(helper)

    def start(self) -> None:
        for helper in self._helpers:
            helper.start()

    def close(self) -> None:
        for helper in self._helpers:
            helper.close()

    def apply(self, pid: int, user_ns: bool, mounts: list[dict]) -> None:
        helper = self._free.get()
        try:
            helper.apply(pid, user_ns, mounts)
        finally:
            self._free.put(helper)


class WarmPool:
    """Keeps ``size`` parked sandboxes and refills after each checkout.

    ``replace_template`` installs a new default policy. Parked sandboxes are
    kept when network, cgroup, namespace, syscall and Landlock still match;
    otherwise they are destroyed and the filler parks new ones from the new
    template.
    """

    def __init__(self, runtime: ProcessRuntime, template: SecurityPolicy, size: int) -> None:
        self._runtime = runtime
        self._template = template
        self._size = size
        self._epoch = 0
        self._slots: queue.Queue[str] = queue.Queue()
        self._state_lock = threading.Lock()
        self._stop = threading.Event()
        self._inflight = 0
        self._last_checkout = 0.0
        self._refill_delay = warm_pool_refill_delay_s()
        self._park_fail_streak = 0
        self._ready_logged = False
        self._helper = _MountPool(warm_pool_workers())
        self._template_mounts: list[dict] | None = None
        self._template_landlock: str | None = None
        self._full_checkout = False
        self._threads = [
            threading.Thread(
                target=self._fill_loop,
                name=f"jiuwenbox-warm-pool-{index}",
                daemon=True,
            )
            for index in range(warm_pool_workers())
        ]

    def start(self) -> None:
        self._helper.start()
        self._runtime.attach_mount_client(self._helper)
        for thread in self._threads:
            thread.start()
        logger.info(
            "Warm pool started with depth %d and %d workers",
            self._size,
            len(self._threads),
        )

    def ready_count(self) -> int:
        with self._state_lock:
            return self._slots.qsize()

    def wait_until_full(self, timeout: float) -> bool:
        """Block until ``size`` slots are queued, or until ``timeout`` seconds."""
        deadline = time.monotonic() + timeout
        while True:
            with self._state_lock:
                if self._slots.qsize() >= self._size:
                    return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            if self._stop.wait(min(0.05, remaining)):
                return False

    def stop(self) -> None:
        self._stop.set()
        with self._state_lock:
            self._epoch += 1
        for thread in self._threads:
            thread.join(timeout=8)
        for slot_id in self._drain_slots():
            self._runtime.destroy_warm_slot(slot_id)
        self._helper.close()

    def replace_template(self, template: SecurityPolicy) -> None:
        """Point the pool at ``template`` and drop parked sandboxes that cannot serve it."""
        old_specs, _old_payload = self._template_mount_cache()
        new_specs = mount_specs(template, [])
        filesystem_changed = added_mounts(old_specs, new_specs) != []
        with self._state_lock:
            reusable = warm_pool_compatible(self._template, template)
            self._template = template
            self._template_mounts = None
            self._template_landlock = None
            if not reusable:
                self._full_checkout = False
            elif filesystem_changed:
                # Parked slots still have the previous filesystem. A delta
                # against the new template would skip mounts they lack.
                self._full_checkout = True
            if reusable:
                logger.info("Warm pool template updated; parked sandboxes still match")
                return
            self._epoch += 1
            self._ready_logged = False
            stale = self._drain_slots_unlocked()
        logger.info(
            "Warm pool template changed; discarding %d parked sandbox(es)",
            len(stale),
        )
        for slot_id in stale:
            try:
                self._runtime.destroy_warm_slot(slot_id)
            except Exception:
                logger.exception("Failed to discard warm slot %s", slot_id)

    def checkout_mounts(
        self,
        policy: SecurityPolicy,
        extra_binds: list[dict[str, str]],
        policy_mode: str | None,
    ) -> tuple[list[dict], str] | None:
        """Return ``(new mounts, landlock payload)`` for an append checkout.

        ``None`` asks the caller to mount and encode the whole policy. That
        happens for override, a root-covering mount, or a template whose
        filesystem no longer matches the parked slots.
        """
        if policy_mode != "append" or self._full_checkout:
            return None
        template_specs, template_payload = self._template_mount_cache()
        delta = added_mounts(template_specs, mount_specs(policy, extra_binds))
        if delta is None:
            return None
        return delta, extend_landlock_payload(template_payload, delta)

    def _template_mount_cache(self) -> tuple[list[dict], str]:
        if self._template_mounts is None or self._template_landlock is None:
            self._template_mounts = mount_specs(self._template, [])
            self._template_landlock = encode_landlock_payload(self._template)
        return self._template_mounts, self._template_landlock

    def stage_slot(self, slot_id: str) -> None:
        """Queue a slot id. Tests use this instead of the internal queue."""
        with self._state_lock:
            self._slots.put(slot_id)

    @property
    def depth(self) -> int:
        return self._size

    def mismatch_reasons(self, request: SecurityPolicy) -> list[str]:
        """Name the template fields that keep ``request`` off this pool."""
        with self._state_lock:
            template = self._template
        return warm_pool_mismatches(template, request)

    def acquire(self, policy: SecurityPolicy) -> tuple[bool, str | None]:
        """Claim a parked sandbox when ``policy`` matches the current template.

        The first value is false when the pool must not serve this policy.
        It is true with a null slot when the template matches but the queue is empty.
        """
        with self._state_lock:
            if not warm_pool_compatible(self._template, policy):
                return False, None
            try:
                slot_id = self._slots.get_nowait()
            except queue.Empty:
                return True, None
            self._last_checkout = time.monotonic()
            return True, slot_id

    def _drain_slots(self) -> list[str]:
        with self._state_lock:
            return self._drain_slots_unlocked()

    def _drain_slots_unlocked(self) -> list[str]:
        stale: list[str] = []
        while True:
            try:
                stale.append(self._slots.get_nowait())
            except queue.Empty:
                return stale

    def _reserve_launch(self) -> tuple[SecurityPolicy, int] | None:
        """Claim one not-yet-parked seat, or return None when the pool is full."""
        with self._state_lock:
            if self._stop.is_set():
                return None
            queued = self._slots.qsize()
            if queued + self._inflight >= self._size:
                return None
            if self._refill_paused(queued):
                return None
            self._inflight += 1
            return self._template, self._epoch

    def _note_park_failure(self) -> float:
        """Increase the consecutive-failure streak and return the wait."""
        with self._state_lock:
            self._park_fail_streak += 1
            streak = self._park_fail_streak
        delay = warm_pool_park_fail_delay(streak)
        logger.warning(
            "Warm pool park failed %d time(s) in a row; retrying in %.1fs",
            streak,
            delay,
        )
        return delay

    def _note_park_success(self) -> None:
        with self._state_lock:
            self._park_fail_streak = 0

    def _refill_paused(self, queued: int) -> bool:
        """True when a recent checkout should wait and the queue is still healthy.

        Caller holds ``_state_lock``. No checkout yet (``_last_checkout`` is 0)
        means the pool is still filling at startup and must not wait.
        """
        if self._refill_delay <= 0 or self._last_checkout <= 0:
            return False
        if queued < warm_pool_low_watermark(self._size):
            return False
        return (time.monotonic() - self._last_checkout) < self._refill_delay

    def _release_inflight(self) -> None:
        with self._state_lock:
            self._inflight -= 1

    def _finish_and_queue(self, slot_id: str, epoch: int) -> None:
        """Wait for firewall setup, then publish the slot or drop it."""
        try:
            self._runtime.reap_warm_firewall(slot_id)
        except Exception:
            logger.exception("Warm pool failed to finish firewall for %s", slot_id)
            self._release_inflight()
            return
        discard = False
        announce = False
        with self._state_lock:
            self._inflight -= 1
            if self._stop.is_set() or epoch != self._epoch:
                discard = True
            else:
                self._slots.put(slot_id)
                if not self._ready_logged and self._slots.qsize() >= self._size:
                    self._ready_logged = True
                    announce = True
        if discard:
            self._runtime.destroy_warm_slot(slot_id)
            return
        if announce:
            logger.info("Warm pool reached depth %d", self._size)

    def _fill_loop(self) -> None:
        """Park sandboxes. Firewall of the previous slot overlaps the next veth.

        ``spawn_warm_slot`` returns once the process is parked. Host and netns
        iptables keep running. This thread starts the next slot before joining
        that firewall, and only then queues the slot whose rules have landed.
        """
        parked: tuple[str, int] | None = None
        try:
            while not self._stop.is_set():
                launch = self._reserve_launch()
                if launch is None:
                    if parked is not None:
                        self._finish_and_queue(*parked)
                        parked = None
                        continue
                    self._stop.wait(_REFILL_POLL_SECONDS)
                    continue
                template, epoch = launch
                try:
                    slot_id = self._runtime.spawn_warm_slot(template)
                except Exception:
                    logger.exception("Warm pool failed to park a sandbox")
                    self._release_inflight()
                    delay = self._note_park_failure()
                    self._stop.wait(delay)
                    continue
                self._note_park_success()
                previous = parked
                parked = (slot_id, epoch)
                if previous is not None:
                    self._finish_and_queue(*previous)
        finally:
            if parked is not None:
                slot_id, _epoch = parked
                try:
                    self._runtime.destroy_warm_slot(slot_id)
                except Exception:
                    logger.exception("Failed to drop in-flight warm slot %s", slot_id)
                self._release_inflight()
