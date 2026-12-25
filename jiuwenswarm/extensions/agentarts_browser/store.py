# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""In-memory session ownership, quota ledger and pending-notice store."""

from __future__ import annotations

import uuid
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from .config import UNKNOWN_CREATE_COOLDOWN_S


@dataclass
class CloudBindingRecord:
    """Active cloud browser bound to a single ``slot_key``."""

    owner_scope: str
    slot_key: str
    lease_id: str
    cdp_endpoint: str
    revision: int
    created_at: float
    idle_since: float | None = None
    delivered: bool = False
    current_use_id: str | None = None
    current_notice_id: str = ""


@dataclass(frozen=True)
class PrewarmRecord:
    """Unused blank cloud browser sitting in the prewarm pool."""

    lease_id: str
    cdp_endpoint: str
    created_at: float


@dataclass
class InflightCreateRecord:
    """In-flight ``sessions-start`` reservation counting against quota."""

    create_id: str
    source: str  # "realtime" | "prewarm"
    owner_scope: str
    slot_key: str
    started_at: float
    abort_on_complete: bool = False


@dataclass(frozen=True)
class UnknownInflightRecord:
    """Timed-out or cancelled create whose cloud outcome is unknown (960s cooldown)."""

    create_id: str
    source: str  # "realtime" | "prewarm"
    timed_out_at: float
    expires_at: float


@dataclass
class PendingReclaimRecord:
    """Cloud session awaiting confirmed ``sessions-stop``."""

    lease_id: str
    reason: str
    enqueued_at: float
    attempts: int = 0
    next_retry_at: float = 0.0
    held_by_caller: bool = False


@dataclass(frozen=True)
class PendingNoticeRecord:
    """User-visible expiry/recreation notice awaiting confirmed delivery."""

    owner_scope: str
    slot_key: str
    notice_id: str
    message: str


@dataclass(frozen=True)
class QuotaSnapshot:
    """Unified 5-category occupancy snapshot."""

    occupied: int
    inflight_prewarm: int
    unknown_prewarm: int
    prewarm_deficit: int
    remaining: int | None
    to_replenish: int


@runtime_checkable
class SessionStore(Protocol):
    """Storage protocol (in-memory in Phase 1; swappable in Phase 2)."""

    def quota_snapshot(self, prewarm_count: int, max_sessions: int) -> QuotaSnapshot:
        """Compute current occupancy and replenish target."""

    def peek_expired_flag(self, slot_key: str) -> PendingNoticeRecord | None:
        """Read pending notice for ``slot_key`` without clearing it."""

    def clear_expired_flag_if_matches(
        self, slot_key: str, expected_notice_id: str
    ) -> bool:
        """Clear pending notice only when ``notice_id`` matches."""


class InMemorySessionStore:
    """Single-process ledger guarded externally by ``AgentArtsSessionManager``."""

    def __init__(self) -> None:
        self.bindings: dict[str, CloudBindingRecord] = {}
        self.prewarm_pool: deque[PrewarmRecord] = deque()
        self.inflight_creating: dict[str, InflightCreateRecord] = {}
        self.unknown_inflight: dict[str, UnknownInflightRecord] = {}
        self.pending_reclaim: dict[str, PendingReclaimRecord] = {}
        self.pending_notices: dict[str, PendingNoticeRecord] = {}

        self.slot_revisions: dict[str, int] = {}
        self.owner_to_slots: dict[str, set[str]] = {}
        self.owner_to_notice_slots: dict[str, set[str]] = {}
        self.closing_owners: set[str] = set()
        self.use_temp_files: dict[str, Path] = {}

    def next_revision(self, slot_key: str) -> int:
        rev = self.slot_revisions.get(slot_key, 0) + 1
        self.slot_revisions[slot_key] = rev
        return rev

    def bind_slot(
        self,
        *,
        owner_scope: str,
        slot_key: str,
        lease_id: str,
        cdp_endpoint: str,
        created_at: float,
    ) -> CloudBindingRecord:
        rev = self.next_revision(slot_key)
        record = CloudBindingRecord(
            owner_scope=owner_scope,
            slot_key=slot_key,
            lease_id=lease_id,
            cdp_endpoint=cdp_endpoint,
            revision=rev,
            created_at=created_at,
        )
        self.bindings[slot_key] = record
        self.owner_to_slots.setdefault(owner_scope, set()).add(slot_key)
        return record

    def unbind_slot(self, slot_key: str) -> CloudBindingRecord | None:
        record = self.bindings.pop(slot_key, None)
        if record is None:
            return None
        slots = self.owner_to_slots.get(record.owner_scope)
        if slots is not None:
            slots.discard(slot_key)
            if not slots:
                self.owner_to_slots.pop(record.owner_scope, None)
        return record

    def enqueue_reclaim(
        self,
        lease_id: str,
        *,
        reason: str,
        now: float,
        held_by_caller: bool = False,
    ) -> PendingReclaimRecord:
        existing = self.pending_reclaim.get(lease_id)
        if existing is not None:
            if held_by_caller:
                existing.held_by_caller = True
            return existing
        rec = PendingReclaimRecord(
            lease_id=lease_id,
            reason=reason,
            enqueued_at=now,
            attempts=0,
            next_retry_at=now,
            held_by_caller=held_by_caller,
        )
        self.pending_reclaim[lease_id] = rec
        return rec

    def mark_unknown_inflight(
        self,
        create_id: str,
        *,
        now: float,
        cooldown_s: float = UNKNOWN_CREATE_COOLDOWN_S,
    ) -> UnknownInflightRecord | None:
        inflight = self.inflight_creating.pop(create_id, None)
        if inflight is None:
            return None
        rec = UnknownInflightRecord(
            create_id=create_id,
            source=inflight.source,
            timed_out_at=now,
            expires_at=now + cooldown_s,
        )
        self.unknown_inflight[create_id] = rec
        return rec

    def prune_expired_unknown_inflight(self, now: float) -> int:
        expired_ids = [
            cid for cid, rec in self.unknown_inflight.items() if now >= rec.expires_at
        ]
        for cid in expired_ids:
            self.unknown_inflight.pop(cid, None)
        return len(expired_ids)

    def quota_snapshot(self, prewarm_count: int, max_sessions: int) -> QuotaSnapshot:
        occupied = (
            len(self.bindings)
            + len(self.prewarm_pool)
            + len(self.inflight_creating)
            + len(self.unknown_inflight)
            + len(self.pending_reclaim)
        )
        inflight_prewarm = sum(
            1 for r in self.inflight_creating.values() if r.source == "prewarm"
        )
        unknown_prewarm = sum(
            1 for r in self.unknown_inflight.values() if r.source == "prewarm"
        )
        prewarm_deficit = max(
            0,
            prewarm_count - len(self.prewarm_pool) - inflight_prewarm - unknown_prewarm,
        )
        remaining = None if max_sessions < 0 else max(0, max_sessions - occupied)
        to_replenish = (
            prewarm_deficit if remaining is None else min(prewarm_deficit, remaining)
        )
        return QuotaSnapshot(
            occupied=occupied,
            inflight_prewarm=inflight_prewarm,
            unknown_prewarm=unknown_prewarm,
            prewarm_deficit=prewarm_deficit,
            remaining=remaining,
            to_replenish=to_replenish,
        )

    def record_expired_binding(
        self,
        slot_key: str,
        expected_lease_id: str,
        *,
        notice_message: str,
        expected_use_id: str | None = None,
    ) -> bool:
        """Unbind a confirmed-expired session and record notice if delivered."""
        binding = self.bindings.get(slot_key)
        if binding is None or binding.lease_id != expected_lease_id:
            return False
        if expected_use_id is None:
            if binding.current_use_id is not None:
                return False
        elif binding.current_use_id != expected_use_id:
            return False

        self.unbind_slot(slot_key)
        if binding.delivered and slot_key not in self.pending_notices:
            notice = PendingNoticeRecord(
                owner_scope=binding.owner_scope,
                slot_key=slot_key,
                notice_id=f"n-{uuid.uuid4().hex}",
                message=notice_message,
            )
            self.pending_notices[slot_key] = notice
            self.owner_to_notice_slots.setdefault(binding.owner_scope, set()).add(
                slot_key
            )
        return True

    def record_notice_if_delivered(
        self, binding: CloudBindingRecord, *, notice_message: str
    ) -> None:
        """Record notice for a delivered binding without overwriting existing."""
        if not binding.delivered or binding.slot_key in self.pending_notices:
            return
        notice = PendingNoticeRecord(
            owner_scope=binding.owner_scope,
            slot_key=binding.slot_key,
            notice_id=f"n-{uuid.uuid4().hex}",
            message=notice_message,
        )
        self.pending_notices[binding.slot_key] = notice
        self.owner_to_notice_slots.setdefault(binding.owner_scope, set()).add(
            binding.slot_key
        )

    def peek_expired_flag(self, slot_key: str) -> PendingNoticeRecord | None:
        """Read-only peek; never clears the pending notice."""
        return self.pending_notices.get(slot_key)

    def clear_expired_flag_if_matches(
        self, slot_key: str, expected_notice_id: str
    ) -> bool:
        """Clear pending notice only when ``notice_id`` matches."""
        if not expected_notice_id:
            return False
        pending = self.pending_notices.get(slot_key)
        if pending is None or pending.notice_id != expected_notice_id:
            return False
        self.pending_notices.pop(slot_key, None)
        slots = self.owner_to_notice_slots.get(pending.owner_scope)
        if slots is not None:
            slots.discard(slot_key)
            if not slots:
                self.owner_to_notice_slots.pop(pending.owner_scope, None)
        return True

    def clear_notices_for_owner(self, owner_scope: str) -> None:
        slots = self.owner_to_notice_slots.pop(owner_scope, set())
        for slot_key in slots:
            self.pending_notices.pop(slot_key, None)


__all__ = [
    "CloudBindingRecord",
    "InMemorySessionStore",
    "InflightCreateRecord",
    "PendingNoticeRecord",
    "PendingReclaimRecord",
    "PrewarmRecord",
    "QuotaSnapshot",
    "SessionStore",
    "UnknownInflightRecord",
]
