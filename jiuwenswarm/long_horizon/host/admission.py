# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Side-call admission for the LH clarification model, bound to the run clock.

The LH clarification model asks an admission object for a ticket before every
native call (``admit`` / ``try_admit_optional``) and reports the outcome
(``finish``). On the LH research branch the admission wrote into a PACT trial
ledger. Here the authority is the Long Horizon run's own deadline for the
current phase: a call is admitted while time remains and gets the remaining
time as its timeout. There is no role-call cap (``role_call_limit=None``), so
the model's sibling-criterion gating stays open.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from jiuwenswarm.long_horizon.clarification.budget import (
    SideCallBudgetExhausted,
    SideCallStatus,
    SideCallTicket,
)

# A call admitted with less time than this would only waste the turn.
MIN_CALL_SECONDS = 5.0


@dataclass
class _Ledger:
    admitted: list[str] = field(default_factory=list)
    finished: list[tuple[str, str, str]] = field(default_factory=list)
    refused: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


def _hard_limit(stage: str, reason: str) -> SideCallBudgetExhausted:
    error = SideCallBudgetExhausted(f"clarification side call {stage} refused: {reason}")
    error.hard_deadline = True  # type: ignore[attr-defined]
    error.stop_reason = reason  # type: ignore[attr-defined]
    return error


class RunAdmission:
    """Admission view with one deadline; views from :meth:`with_deadline` share a ledger.

    Args:
        deadline: Wall-clock deadline (unix seconds) of this view.
        clock: Time source (tests).
    """

    supports_following_optional_projection = True

    def __init__(self, deadline: float, *, clock: Callable[[], float] = time.time,
                 _ledger: _Ledger | None = None) -> None:
        self._deadline = float(deadline)
        self._clock = clock
        self._ledger = _ledger if _ledger is not None else _Ledger()

    # -- accounting -------------------------------------------------------

    @property
    def admitted(self) -> list[str]:
        """Stages admitted so far (shared by every view)."""
        return self._ledger.admitted

    @property
    def refused(self) -> str | None:
        """The first refusal reason, if any."""
        return self._ledger.refused

    @refused.setter
    def refused(self, value: str | None) -> None:
        self._ledger.refused = value

    @property
    def deadline(self) -> float:
        """This view's deadline."""
        return self._deadline

    def with_deadline(self, deadline: float) -> "RunAdmission":
        """A view with another deadline sharing this admission's accounting."""
        return RunAdmission(deadline, clock=self._clock, _ledger=self._ledger)

    @property
    def role_call_limit_known(self) -> bool:
        """The run has no role-call cap, and that is known."""
        return True

    @property
    def role_call_limit(self) -> int | None:
        """``None``: calls are bounded by time only."""
        return None

    # -- admission ----------------------------------------------------------

    def _remaining(self) -> float:
        return self._deadline - self._clock()

    def admit(self, stage: str) -> SideCallTicket:
        """Admit a mandatory call or raise the typed exhaustion."""
        remaining = self._remaining()
        if remaining < MIN_CALL_SECONDS:
            with self._ledger.lock:
                if self._ledger.refused is None:
                    self._ledger.refused = "window_budget_exhausted"
            raise SideCallBudgetExhausted(
                f"clarification side call {stage} refused: the phase deadline has passed"
            )
        with self._ledger.lock:
            self._ledger.admitted.append(stage)
        return SideCallTicket(uuid.uuid4().hex, remaining)

    def try_admit_optional(self, stage: str) -> SideCallTicket | None:
        """Admit an optional call; the deadline is authoritative, so it raises when passed."""
        remaining = self._remaining()
        if remaining < MIN_CALL_SECONDS:
            raise _hard_limit(stage, "window_budget_exhausted")
        with self._ledger.lock:
            self._ledger.admitted.append(stage)
        return SideCallTicket(uuid.uuid4().hex, remaining)

    def optional_pair_stop(self, first_stage: str, second_stage: str, *,
                           following_stages: tuple[str, ...] = ()) -> str | None:
        """Project an optional pair: refuse only when the deadline is already near."""
        _ = first_stage, second_stage
        needed = MIN_CALL_SECONDS * (2 + len(following_stages))
        return None if self._remaining() >= needed else "window_budget_exhausted"

    def raise_if_optional_stopped(self, stage: str) -> None:
        """Surface the authoritative deadline before an optional skip."""
        if self._remaining() <= 0:
            raise _hard_limit(stage, "window_budget_exhausted")

    def finish(self, ticket: SideCallTicket, *, status: SideCallStatus, detail: str = "") -> None:
        """Record a call outcome."""
        with self._ledger.lock:
            self._ledger.finished.append((ticket.token, status, detail[:200]))


__all__ = ["MIN_CALL_SECONDS", "RunAdmission"]
