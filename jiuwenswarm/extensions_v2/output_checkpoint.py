"""Server-side policy and subscription index for the optional Core output hook."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from uuid import uuid4

EVENT = "model.output.checkpoint"


@dataclass(frozen=True)
class Limits:
    scan: float = 0.25
    background: float = 30.0
    finish: float = 3.0
    buffer_bytes: int = 262144


def _limit(key, default, minimum, maximum):
    value = int(os.environ.get("JIUWEN_OUTPUT_CHECKPOINT_" + key, str(default)))
    if not minimum <= value <= maximum:
        raise ValueError(key)
    return value


def _number(pattern, name, minimum, maximum):
    value = pattern.get(name)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"invalid {name}")
    return value


def subscription(pattern):
    from openjiuwen.core.single_agent.model_output.checkpoint import Subscription

    if set(pattern) - {
        "channels",
        "start_chars",
        "interval_chars",
        "history_chars",
        "final",
        "max_continues",
    }:
        raise ValueError("unsupported output matcher")
    channels = pattern.get("channels")
    if (
        not isinstance(channels, (list, tuple))
        or not channels
        or len(set(channels)) != len(channels)
        or set(channels) - {"reasoning", "content"}
        or type(pattern.get("final", False)) is not bool
    ):
        raise ValueError("invalid output channels or final flag")
    return Subscription(
        uuid4().hex,
        tuple(channels),
        _number(pattern, "start_chars", 1, 10000000),
        _number(pattern, "interval_chars", 1, 1000000),
        _number(pattern, "history_chars", 1, 65536),
        pattern.get("final", False),
        _number({"max_continues": 0, **pattern}, "max_continues", 0, 2),
        asyncio.Event(),
    )


class OutputBindings:
    """Registration never grants access. Only explicitly enabled packages may read a session."""

    def __init__(self):
        self.entries = {}
        self.manager = None
        self.limits = Limits()
        try:
            self.limits = Limits(
                scan=_limit("SCAN_MS", 250, 1, 2000) / 1000,
                background=_limit("TASK_MS", 30000, 1, 120000) / 1000,
                finish=_limit("FINISH_MS", 3000, 1, 10000) / 1000,
                buffer_bytes=_limit("BUFFER_BYTES", 262144, 1024, 4194304),
            )
            parallel = _limit("CONCURRENCY", 2, 1, 16)
        except ValueError:
            # Do not break server startup or silently remove resource bounds.
            parallel = 0
        self.packages = set(
            filter(None, os.getenv("JIUWEN_OUTPUT_CHECKPOINT_PACKAGES", "").split(","))
        )
        self.sessions = set(
            filter(None, os.getenv("JIUWEN_OUTPUT_CHECKPOINT_SESSIONS", "").split(","))
        )
        if not parallel:
            self.packages.clear()
        self.slots = asyncio.Semaphore(parallel)

    def allowed(self, package, session_id):
        return bool(
            self.manager
            and package in self.packages
            and session_id
            and ("*" in self.sessions or session_id in self.sessions)
        )

    def snapshot(self, session):
        if not self.entries or not self.packages:
            return (), self.limits
        sid = session.get_session_id()
        return tuple(
            sub
            for package, sub in self.entries.values()
            if self.allowed(package, sid) and not sub.revoked.is_set()
        ), self.limits

    def remove(self, key):
        entry = self.entries.pop(key, None)
        if entry:
            entry[1].revoked.set()

    def clear(self):
        for key in list(self.entries):
            self.remove(key)

    def wrap(self, handler, sub):
        from openjiuwen.core.events.builtins.event_types.output_checkpoint import (
            CURRENT,
        )

        async def run(event, ops, next_handler):
            inv = CURRENT.get()
            metadata = ops.package_metadata
            ctx = ops.session_context
            if (
                not inv
                or inv.data is not event.event_input
                or inv.data.subscription_id != sub.key
                or not metadata
                or not ctx
                or not self.allowed(metadata.package_id, ctx.session_id)
            ):
                return await next_handler(event)
            runtime = self.manager.registry.runtime
            active = runtime.get_active(metadata.package_id)
            if (
                not active
                or active.root != metadata.root
                or active.version != metadata.package_version
            ):
                return await next_handler(event)
            generation = active.generation

            def live():
                record = runtime.get_active(metadata.package_id)
                return bool(
                    not sub.revoked.is_set()
                    and record
                    and record.generation == generation
                    and self.allowed(metadata.package_id, ctx.session_id)
                )

            def guard(current):
                return (
                    self.manager.is_active_invocation(current)
                    and runtime.invocation_generation(current) == generation
                )

            inv.invocation_guard = guard
            inv.authorized = live
            inv.ops = ops
            result = await handler(event, ops, next_handler)
            inv.returned = result is None
            return result

        return run
