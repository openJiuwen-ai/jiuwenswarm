# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Worker-side keepalive for live team runs (B_20261219_1800, B_20261221_2120).

Under the enterprise ``GATEWAY_AGENT_CLIENT_MODE=runtime`` deployment the
agent-runtime Pod pool judges liveness purely by session lease touches. A
swarmflow run waiting on human approval is "active without traffic": no
round frames flow, the gateway deferred keepalive may have stopped and is
never restarted while the run stays suspended, so the lease expires and the
run dies either with the recycled Pod (form 1) or through reply route drift
(form 2).

The worker therefore renews the lease itself while a run is alive: one scan
loop touches every session the TeamManager reports as holding a live stream
task or active runtime, which spans the whole run lifetime including the
approval wait. Touch is idempotent and overlaps harmlessly with the gateway
round-level keepalive. Failures are logged and retried on the next tick —
the worker cannot re-route, so it never escalates beyond observation.

The same scan also refreshes the tenant-pool LRU slots of managers hosting
live runs (B_20261221_2120, defect B): background runs never pass through
``tenant_scope``, so their manager's sliding TTL ages out while the run
waits, and the next foreground request replaces the expired manager and the
eviction callback disposes every agent under it — killing the waiting run's
execution context in process even when the Pod and the lease are alive.
This half needs no runtime endpoint, so the loop starts and keeps working
even when the lease touch is unavailable.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid

logger = logging.getLogger(__name__)

_ENABLED_ENV = "JIUWENSWARM_RUN_KEEPALIVE_ENABLED"
_INTERVAL_ENV = "JIUWENSWARM_RUN_KEEPALIVE_TOUCH_INTERVAL_SEC"
_DEFAULT_INTERVAL_SECONDS = 20.0
# Touches are lightweight; a long timeout would stall the scan loop.
_TOUCH_TIMEOUT_SECONDS = 5.0
# Consecutive ticks with no active session before the loop stops itself;
# the next ensure_run_keepalive() call restarts it on demand.
_IDLE_TICKS_BEFORE_STOP = 60
# Consecutive misses for one session before the warning escalates to error.
_MISS_ERROR_THRESHOLD = 3

_task: asyncio.Task | None = None


def _enabled() -> bool:
    value = (os.getenv(_ENABLED_ENV) or "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def _interval_seconds() -> float:
    try:
        value = float(os.getenv(_INTERVAL_ENV) or _DEFAULT_INTERVAL_SECONDS)
    except (TypeError, ValueError):
        return _DEFAULT_INTERVAL_SECONDS
    return value if value > 0 else _DEFAULT_INTERVAL_SECONDS


def _build_touch_client():
    """Return a runtime touch client, or ``None`` when no runtime is reachable.

    The worker holds the agentserver link identity, so a managed mTLS
    deployment resolves the runtime endpoint from its own profile; without a
    profile (off mode) an explicit ``GATEWAY_RUNTIME_MANAGER_URL`` is required.
    """
    from jiuwenswarm.common.security.link_mtls import LinkMTLSConfig
    from jiuwenswarm.extensions.runtime_management_extension.session_route_client import (
        RuntimeSessionRouteClient,
    )

    config = LinkMTLSConfig.from_env(role="agentserver")
    if config.profile is None and not os.getenv("GATEWAY_RUNTIME_MANAGER_URL", "").strip():
        return None
    return RuntimeSessionRouteClient(
        link_mtls_config=config,
        timeout_seconds=_TOUCH_TIMEOUT_SECONDS,
    )


def _workflow_touch_targets() -> set[str]:
    """Sessions that still need keepalive protection: live workflow runs.

    The workflow controller's handle registries are the precise run-level
    liveness signal (B_20261221_2120 follow-up, ghost-session pod pinning):
    handles live in ``_active`` while a swarmflow run executes and in
    ``_paused`` while it parks (human approval of any duration), and leave
    both registries when the run unwinds for good — so a finished workflow
    stops being protected immediately and its pod can idle-recycle. The
    stream task / runtime registries are deliberately NOT consulted: the
    persistent stream parks released rounds between messages by design, so
    its task outlives the workflow and would pin the pod forever.
    """
    import jiuwenswarm.agents.harness.team.team_manager as tm_module

    return tm_module.workflow_session_ids()


async def _touch_tenant_pool_managers(live_sessions: set[str]) -> None:
    """Refresh tenant-pool LRU slots hosting sessions in ``live_sessions``.

    Never escalates: a missing pool (personal edition layout, test fakes)
    and per-call failures are logged and retried on the next tick.
    """
    if not live_sessions:
        return
    try:
        from jiuwenswarm.enterprise.tenant.tenant_agent_pool import TenantAgentPool

        pool = TenantAgentPool.peek_instance()
    except Exception:  # noqa: BLE001 - keepalive never escalates
        logger.warning(
            "[RunKeepalive] tenant pool probe failed", exc_info=True
        )
        return
    if pool is None:
        return
    touch = getattr(pool, "touch_managers_hosting_team_runs", None)
    if not callable(touch):
        return
    try:
        await touch(live_sessions)
    except Exception:  # noqa: BLE001 - keepalive never escalates
        logger.warning(
            "[RunKeepalive] tenant pool manager touch failed", exc_info=True
        )


async def _run_keepalive_loop(client, interval: float) -> None:
    """Keep run-hosting state alive until runs drain out.

    Two independent keepalives per tick while runs are alive: the local
    tenant-pool manager slots (always) and, when ``client`` is reachable,
    the agent-runtime session leases. ``client`` may be ``None`` — the
    manager touch does not need the endpoint.
    """
    misses: dict[str, int] = {}
    idle_ticks = 0
    while True:
        targets = _workflow_touch_targets()
        if not targets:
            idle_ticks += 1
            if idle_ticks >= _IDLE_TICKS_BEFORE_STOP:
                logger.info("[RunKeepalive] no active team runs; loop stops")
                return
        else:
            idle_ticks = 0
            await _touch_tenant_pool_managers(targets)
        if client is not None:
            for session_id in sorted(targets):
                try:
                    touched = await client.touch(
                        session_id=session_id,
                        request_id=uuid.uuid4().hex,
                    )
                except Exception as exc:  # noqa: BLE001 - keepalive never escalates
                    logger.warning(
                        "[RunKeepalive] touch failed: session_id=%s error=%s",
                        session_id,
                        exc,
                    )
                    continue
                if touched:
                    misses.pop(session_id, None)
                    logger.debug("[RunKeepalive] touched: session_id=%s", session_id)
                else:
                    count = misses.get(session_id, 0) + 1
                    misses[session_id] = count
                    # A miss means the lease already expired; keep reporting until
                    # the run ends — the runtime cannot be repaired from here.
                    message = (
                        "[RunKeepalive] touch miss (lease expired): "
                        "session_id=%s consecutive=%s"
                    )
                    if count >= _MISS_ERROR_THRESHOLD:
                        logger.error(message, session_id, count)
                    else:
                        logger.warning(message, session_id, count)
            for session_id in list(misses):
                if session_id not in targets:
                    misses.pop(session_id, None)
        await asyncio.sleep(interval)


def ensure_run_keepalive() -> None:
    """Start the keepalive loop once; safe to call on every stream registration.

    Starts even when the runtime endpoint is unresolvable: the manager touch
    does not need the endpoint and only the lease touch is skipped. Disabled
    for the process lifetime by the env kill-switch. Personal edition never
    reaches this path (no team stream registrations), so the loop starts
    nowhere there.
    """
    global _task
    if not _enabled():
        return
    task = _task
    if task is not None and not task.done():
        return
    client = None
    try:
        client = _build_touch_client()
    except Exception as exc:  # noqa: BLE001 - misconfiguration must not break runs
        logger.warning(
            "[RunKeepalive] runtime touch client unavailable: %s; "
            "only the manager touch will run",
            exc,
        )
    if client is None:
        logger.info(
            "[RunKeepalive] no runtime endpoint; lease touch disabled, "
            "manager touch stays active"
        )
    interval = _interval_seconds()
    try:
        _task = asyncio.create_task(
            _run_keepalive_loop(client, interval),
            name="team-run-keepalive",
        )
    except RuntimeError:
        # No running loop (unexpected for the registration path); retry next call.
        return
    logger.info(
        "[RunKeepalive] started: interval=%.1fs lease_touch=%s",
        interval,
        client is not None,
    )


def reset_run_keepalive_state_for_tests() -> None:
    """Reset module singletons between tests (test-only helper)."""
    global _task
    task = _task
    _task = None
    if task is not None and not task.done():
        task.cancel()
