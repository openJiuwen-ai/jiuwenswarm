# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""In-memory attestations supplied by the host of a Long Horizon run."""

from __future__ import annotations

from dataclasses import InitVar, dataclass, field
from typing import TYPE_CHECKING
from weakref import ReferenceType, ref

if TYPE_CHECKING:
    from jiuwenswarm.long_horizon.host.context import LHRunContext


@dataclass(frozen=True, slots=True)
class OfflinePolicy:
    """Network isolation and its enforcement interval on the host's monotonic clock."""

    source: str
    target: str
    started_monotonic: float
    enforced_until_monotonic: float


@dataclass(frozen=True, slots=True, kw_only=True, eq=False)
class HostObservation:
    """Host evidence for one registration, never populated from workflow arguments or checkpoints.

    The host may attach this to the context only when it can attest to the
    entire task's start and enforced timeout. A resumed registration needs a
    fresh attestation even if its session and run identifiers are unchanged.
    """

    context: InitVar[LHRunContext]
    started_monotonic: float
    timeout_seconds: float | None
    offline_policy: OfflinePolicy | None = None
    run_id: str = field(init=False)
    epoch: int = field(init=False)
    _owner: ReferenceType[LHRunContext] = field(init=False, repr=False)

    def __post_init__(self, context: LHRunContext) -> None:
        object.__setattr__(self, "_owner", ref(context))
        object.__setattr__(self, "run_id", context.run_id)
        object.__setattr__(self, "epoch", context.epoch)

    def matches(self, context: LHRunContext) -> bool:
        """Check the context identity and both identifiers captured at issuance."""
        return self._owner() is context and self.run_id == context.run_id and self.epoch == context.epoch
