# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""L-WD: request-level hard deadline watchdog (issue #5018, design §3.2).

Wired at the AgentServer stream entry (``process_message_stream``).  Three
units per scheduled run:

1. **Soft timer** — ``loop.call_at(deadline_soft)`` sets
   ``ctx.soft_deadline_reached``; the CronBudgetRail consumes it on the next
   model call and requests a graceful force-finish.
2. **Hard deadline** — the producer coroutine is wrapped in
   ``asyncio.timeout_at(deadline_hard)``; the CancelledError/TimeoutError
   propagates into whatever await the agent is blocked on (model call,
   subprocess wait, MCP call) — the only real-time bound on an in-flight
   blocking tool batch.
3. **Reaper** — ``finally`` runs ``RunRegistry.reap(run_id)`` (process
   groups SIGTERM → grace → SIGKILL), writes the terminal ledger state, and
   unregisters the run.

All entry points are fail-open: any guard-internal error leaves the request
running as if the guard were absent.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from jiuwenswarm.common.utils import logger

from .identity import (
    CronRunContext,
    current_cron_run,
    get_run_registry,
    resolve_cron_run_context,
)
from .ledger import STATE_FAILED, STATE_FINISHED, STATE_TRIPPED, get_run_ledger

_orphans_marked = False
_orphans_lock = threading.Lock()


def _mark_leftover_orphans_once(ledger: Any) -> None:
    """Transition previous-process leftovers to ``orphaned`` exactly once.

    The flag flips inside the lock *before* the UPDATE runs: concurrent
    entrants (multiple threads or event loops sharing the module) then
    observe the flag and skip, so ``mark_orphans`` executes at most once
    per process even while it is still in flight. The lock is never held
    across the database call.
    """
    global _orphans_marked
    with _orphans_lock:
        if _orphans_marked:
            return
        _orphans_marked = True
    n = ledger.mark_orphans()
    if n:
        logger.warning(
            "[cron_guard] marked %d leftover run(s) as orphaned at startup", n
        )

# Trip reason recorded by the generic producer-exception branch of the stream
# path — distinguishable in the ledger from guard trips and from a clean run.
PRODUCER_ERROR_REASON = "producer_error"


def cron_terminal_state(trip_reason: str | None) -> str:
    """Map a trip reason to the ledger terminal state.

    ``deadline_exceeded`` / ``budget_exceeded`` are guard trips
    (``tripped``); a producer crash (``producer_error``) is a plain failure
    (``failed``) — the two are kept apart so the terminal state alone tells
    ops an abnormal exit happened instead of reading as a green finish.
    """
    if trip_reason == PRODUCER_ERROR_REASON:
        return STATE_FAILED
    return STATE_TRIPPED if trip_reason else STATE_FINISHED


class CronDeadlineExceeded(Exception):
    """Queued when the hard deadline fires for a scheduled run.

    The stream path queues this instance as the terminal error, and the
    consumer publishes ``type(exc).__name__`` as ``error_type`` on the
    ``chat.error`` chunk, so clients can single out a cron overrun without
    matching the message text.
    """


def cron_deadline_error(ctx: CronRunContext) -> CronDeadlineExceeded:
    """Build the error queued for a run that blew its hard deadline."""
    return CronDeadlineExceeded(
        f"cron run {ctx.run_id} exceeded its hard deadline "
        f"({ctx.base_timeout_seconds:g}s base)"
    )


def cron_guard_begin(
    request: Any,
    session_id: str | None,
) -> tuple[CronRunContext | None, Any, Any]:
    """Resolve identity, register the run, start the soft timer.

    Returns ``(ctx, contextvar_token, soft_timer)`` — all ``None`` when the
    request is not a scheduled run (interactive: zero impact).

    Raises :class:`CronCheckpointQuarantined` only for an explicit L2
    quarantine-and-fail decision; every other failure is swallowed
    (fail-open) and returns ``(None, None, None)``.
    """
    from .checkpoint_guard import CronCheckpointQuarantined

    try:
        ctx = resolve_cron_run_context(
            getattr(request, "metadata", None),
            getattr(request, "params", None),
            session_id,
        )
    except CronCheckpointQuarantined:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("[cron_guard] identity resolution failed (fail-open): %s", exc)
        return None, None, None
    if ctx is None:
        return None, None, None

    from .config import get_cron_guard_config

    cfg = get_cron_guard_config()
    registry = get_run_registry()
    registry.register(ctx)
    try:
        # Cross-restart contract (design §3.3.2/§3.6): leftover ``running``
        # rows from a previous process become ``orphaned`` exactly once per
        # process, before this run's own row is inserted.
        ledger = get_run_ledger()
        _mark_leftover_orphans_once(ledger)
        ledger.start_run(ctx.run_id, ctx.job_id, ctx.sid)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[cron_guard] ledger start failed (non-blocking): %s", exc)

    # L2 governance at entry (only with a trusted identity).
    if ctx.trusted and (cfg.get("checkpoint") or {}).get("enabled"):
        try:
            from .checkpoint_guard import govern_restore_at_entry

            govern_restore_at_entry(ctx)
        except CronCheckpointQuarantined:
            _finish(ctx, STATE_TRIPPED, "checkpoint_quarantined", reaped=False)
            # Roll the registration back: the request entry returns early on
            # this exception and never reaches its cron_guard_end cleanup, so
            # a leftover registry entry would pin the sid forever.
            registry.unregister(ctx.run_id)
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[cron_guard] checkpoint governance failed (fail-open): %s", exc)

    token = current_cron_run.set(ctx)

    soft_timer = None
    if (cfg.get("deadline") or {}).get("enabled", True):
        try:
            loop = asyncio.get_running_loop()

            def _soft_fire() -> None:
                ctx.soft_deadline_reached = True
                logger.info(
                    "[cron_guard] soft deadline reached run_id=%s (requesting graceful finish)",
                    ctx.run_id,
                )

            soft_timer = loop.call_at(ctx.deadline_soft, _soft_fire)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[cron_guard] soft timer setup failed (fail-open): %s", exc)

    logger.info(
        "[cron_guard] scheduled_run armed run_id=%s job_id=%s trusted=%s hard_in=%.0fs",
        ctx.run_id, ctx.job_id, ctx.trusted, ctx.deadline_hard - time.monotonic(),
    )
    return ctx, token, soft_timer


def _end_common(ctx: CronRunContext, token: Any, soft_timer: Any) -> float:
    """Teardown shared by the sync and async end paths; returns the reap grace."""
    if soft_timer is not None:
        try:
            soft_timer.cancel()
        except Exception:  # noqa: BLE001
            pass
    if token is not None:
        try:
            current_cron_run.reset(token)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[cron_guard] contextvar reset failed: %s", exc)

    cfg = None
    try:
        from .config import get_cron_guard_config

        cfg = get_cron_guard_config()
    except Exception:  # noqa: BLE001
        cfg = {}
    return float(((cfg or {}).get("deadline") or {}).get("kill_grace_seconds", 3))


def cron_guard_end(
    ctx: CronRunContext | None,
    token: Any,
    soft_timer: Any,
    *,
    final_state: str = "finished",
    trip_reason: str | None = None,
) -> None:
    """Cleanup in the request ``finally``: timer, contextvar, reap, ledger, unregister.

    ``final_state``: ``finished`` for a clean run, ``tripped`` when the hard
    deadline or a budget guard terminated it, ``failed`` otherwise.
    """
    if ctx is None:
        return
    try:
        grace = _end_common(ctx, token, soft_timer)
        reaped = True
        try:
            reaped = get_run_registry().reap(ctx.run_id, kill_grace_seconds=grace)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[cron_guard] reap raised (non-blocking): %s", exc)
            reaped = False

        _finish(ctx, final_state, trip_reason, reaped=reaped)
    finally:
        try:
            get_run_registry().unregister(ctx.run_id)
        except Exception:  # noqa: BLE001
            pass


async def cron_guard_end_async(
    ctx: CronRunContext | None,
    token: Any,
    soft_timer: Any,
    *,
    final_state: str = "finished",
    trip_reason: str | None = None,
) -> None:
    """Async twin of :func:`cron_guard_end` for async cleanup paths.

    The reap poll (SIGTERM → wait up to ``kill_grace_seconds`` → SIGKILL)
    sleeps in 0.1s steps; on the stream ``finally`` path that poll runs on the
    event loop thread and would block every concurrent request for up to the
    whole grace window.  Offload it to a worker thread via
    ``asyncio.to_thread`` — the two-wave reap semantics and the never-raises
    contract are unchanged, only the thread they run on.  Cancellation while
    awaiting the reap (hard deadline / client disconnect) still lands the
    terminal ledger row before re-raising (review root 200900679).
    """
    if ctx is None:
        return
    try:
        grace = _end_common(ctx, token, soft_timer)
        reaped = True
        try:
            reaped = await asyncio.to_thread(
                get_run_registry().reap, ctx.run_id, kill_grace_seconds=grace
            )
        except asyncio.CancelledError:
            # review root 200900679: CancelledError is a BaseException the
            # ``except Exception`` below never catches; without this branch
            # the ledger row stays ``running`` with no trip_reason/reaped and
            # is later mislabelled orphaned/process_restart by mark_orphans.
            # Write the terminal state first, then preserve cancel semantics.
            logger.warning(
                "[cron_guard] reap cancelled run_id=%s — ledger still finalized",
                ctx.run_id,
            )
            _finish(ctx, final_state, trip_reason, reaped=False)
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[cron_guard] reap raised (non-blocking): %s", exc)
            reaped = False

        _finish(ctx, final_state, trip_reason, reaped=reaped)
    finally:
        try:
            get_run_registry().unregister(ctx.run_id)
        except Exception:  # noqa: BLE001
            pass


def _finish(ctx: CronRunContext, state: str, trip_reason: str | None, reaped: bool) -> None:
    try:
        get_run_ledger().finish_run(
            ctx.run_id, state, trip_reason=trip_reason, reaped=reaped,
            snapshot=ctx.budget.snapshot(),
            # The re-inserted branch needs real attribution (atomgit #10210).
            # getattr tolerance: legacy callers and test stubs may carry a ctx
            # without job_id/sid (e.g. SimpleNamespace stubs); a bare attribute
            # access raises AttributeError, which the never-raises contract
            # swallows, dropping the terminal row entirely.
            job_id=getattr(ctx, "job_id", None), sid=getattr(ctx, "sid", None),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[cron_guard] ledger finish failed (non-blocking): %s", exc)
