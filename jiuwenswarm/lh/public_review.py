# Copyright (c) 2026 Chrys. All rights reserved.

"""Typed progress for an all-or-nothing full public criterion review."""

from __future__ import annotations

import errno
import re
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any, Mapping

# Reserve time for the validated Goal Contract and Initial Plan after review.
PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS = 15.0

# Closed, structured vocabularies for the terminal diagnostic block. They are
# derived from native exception types and the branch that raised them, never
# from model prose or a message string.
PUBLIC_REVIEW_PHASES = frozenset({"generation", "review", "aggregate", "unknown"})
PUBLIC_REVIEW_STOP_CLASSES = frozenset({"evidence_unavailable", "artifact_invalid", "unknown"})
# Which deadline actually fired. The timer owner writes this; it is never
# inferred from a reason string or model prose.
PUBLIC_REVIEW_TIMER_OWNERS = frozenset(
    {
        "clarification_ratio_default",
        "clarification_ratio_explicit",
        "clarification_purpose",
        "phase_policy",
        "ceiling",
        "unknown",
    }
)
# A cause is strictly additive evidence about the same selected leaf. It never
# rewrites the legacy ``(phase, stop_class, criterion_index)`` tuple; in
# particular ``receipt_proven_invalid_output`` may accompany stop_class
# ``unknown`` when a native machine receipt itself proves the output invalid.
PUBLIC_REVIEW_CAUSES = frozenset(
    {
        "artifact_invalid",
        "evidence_unavailable",
        "receipt_proven_invalid_output",
        "transport_unavailable",
        "timeout",
        "cancelled",
        "unknown",
        # Genuine imported native WorkerError subtypes only. Bare base and
        # name/code look-alikes are never classified here.
        "worker_configuration",
        "worker_protocol",
        "worker_execution",
        "worker_timeout",
        "worker_budget",
    }
)
# One supplementary-evidence decision for the selected original criterion and
# phase. The vocabulary is closed: an opaque admission pair stop becomes
# ``unknown`` instead of being copied into the terminal diagnostic.
PUBLIC_SUPPLEMENT_DECISIONS = frozenset(
    {
        "consumed",
        "disabled",
        "synthesis_quota",
        "no_candidate",
        "ambiguous_candidate",
        "optional_admission_unsupported",
        "storage_capacity",
        "hardlink_unsupported",
        "consumption_receipt",
        "following_projection_unsupported",
        "role_budget_exhausted",
        "capacity",
        "timeout",
        "native_budget",
        "sibling_criterion_pending",
        "unavailable",
        "no_progress",
        "new_evidence",
        "failed",
        "not_evaluated",
        "unknown",
    }
)
PUBLIC_REVIEW_DIAGNOSTICS_SCHEMA = "jiuwenswarm/public-review-diagnostics/v1"
_PUBLIC_CRITERION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
# Every count that leaves through lh.finished is a bounded integer. Values
# outside this range are malformed metadata, not very large truthful counts.
_MAX_PUBLIC_COUNT = 1_000_000
# Both walkers stop after 64 distinct nodes. The additive walk additionally
# caps every reference it enqueues (children, cause and context) so a wide or
# duplicate-heavy group is declined before its unseen suffix is copied.
_FAILURE_WALK_NODE_LIMIT = 64
_ADDITIVE_FRONTIER_LIMIT = 128


def _safe_enum(value: Any, allowed: frozenset[str]) -> str:
    """Return a closed-vocabulary member without hashing non-string shapes.

    ``type(value) is str`` rejects lists, tuples, dicts and str subclasses
    before the hash-set membership test, so malformed alternative-plugin
    diagnostics downgrade to ``unknown`` instead of raising ``TypeError``.
    """
    return value if type(value) is str and value in allowed else "unknown"


def _optional_enum(value: Any, allowed: frozenset[str]) -> str | None:
    """Return an optional closed-vocabulary member, or omit malformed input."""
    return value if type(value) is str and value in allowed else None


def _valid_index(item: BaseException) -> int | None:
    value = getattr(item, "public_criterion_index", None)
    return value if type(value) is int and 1 <= value <= 100_000 else None


def _stamped(item: BaseException) -> bool:
    return hasattr(item, "public_review_phase") or hasattr(item, "public_review_stop_class")


def _cause_of(item: BaseException) -> str | None:
    """Read only the additive cause; never inspect messages, notes or details."""
    return _optional_enum(getattr(item, "public_review_cause", None), PUBLIC_REVIEW_CAUSES)


def _metadata_of(item: BaseException) -> tuple[str, str, int | None]:
    phase = getattr(item, "public_review_phase", None)
    stop_class = getattr(item, "public_review_stop_class", None)
    return (
        _safe_enum(phase, PUBLIC_REVIEW_PHASES),
        _safe_enum(stop_class, PUBLIC_REVIEW_STOP_CLASSES),
        _valid_index(item),
    )


def mark_public_failure(
    exc: BaseException, *, phase: str, stop_class: str, criterion_index: int | None = None,
    clear_index: bool = False, cause: str | None = None,
) -> BaseException:
    """Attach typed attribution without mixing fields from sibling failures.

    The native model stamps the real generation/review branch. Upper layers use
    this helper to fill a missing value, not to replace it with a coarser
    aggregate/unknown classification. Only one leaf is ever stamped: the leaf
    that already owns the authoritative criterion ordinal, or the only stamped
    leaf. An ambiguous chain keeps unknown rather than borrowing fields from a
    sibling. ``clear_index`` is used by global timeout/cancel paths, where no
    single criterion can be blamed: it clears every per-lane field (phase,
    stop class, ordinal and additive cause) so an inherited sublane stamp cannot
    leak into the terminal diagnostic. Monotonic counters live on the progress
    object, not on the exception, and are left unchanged.

    ``cause`` is additive: it never rewrites ``phase``/``stop_class``. A fresh
    explicit cause may replace only its own leaf's absent/``unknown`` value; a
    known conflicting cause is preserved and an ambiguous chain is left alone.
    """
    leaves = _failure_leaves(exc)
    if clear_index:
        for item in leaves:
            for name in (
                "public_review_phase",
                "public_review_stop_class",
                "public_criterion_index",
                "public_review_cause",
            ):
                try:
                    delattr(item, name)
                except (AttributeError, TypeError):
                    pass
    indexed = [item for item in leaves if _valid_index(item) is not None]
    stamped = [item for item in leaves if _stamped(item)]
    target: BaseException | None = None
    if len(indexed) == 1:
        target = indexed[0]
    elif indexed:
        # More than one lane stamped an ordinal: no single authoritative leaf.
        return exc
    elif len(stamped) == 1:
        target = stamped[0]
    elif stamped:
        # Sibling failures disagree. Never combine one leaf's phase with
        # another's stop class; public_failure_metadata reports unknown.
        return exc
    else:
        target = exc
    if not hasattr(target, "public_review_phase"):
        try:
            setattr(target, "public_review_phase", _safe_enum(phase, PUBLIC_REVIEW_PHASES))
        except (AttributeError, TypeError):
            pass
    if not hasattr(target, "public_review_stop_class"):
        try:
            setattr(
                target, "public_review_stop_class",
                _safe_enum(stop_class, PUBLIC_REVIEW_STOP_CLASSES),
            )
        except (AttributeError, TypeError):
            pass
    if type(criterion_index) is int and 1 <= criterion_index <= 100_000 and not indexed:
        try:
            setattr(target, "public_criterion_index", criterion_index)
        except (AttributeError, TypeError):
            pass
    requested_cause = _optional_enum(cause, PUBLIC_REVIEW_CAUSES)
    if requested_cause is not None:
        current_cause = _cause_of(target)
        if current_cause is None or current_cause == "unknown" or requested_cause == current_cause:
            try:
                setattr(target, "public_review_cause", requested_cause)
            except (AttributeError, TypeError):
                pass
    return exc


def _walk_failure_leaves(
    exc: BaseException, *, require_complete: bool = False,
) -> tuple[list[BaseException], bool]:
    """Walk groups/causes up to the historical 64 distinct-node bound.

    The legacy caller keeps the historical collection exactly: every group's
    children are copied into the frontier before the walk advances. The
    additive caller sets ``require_complete`` and instead accounts for each
    child/cause/context reference with a constant-time ``len`` before extending
    the frontier. It declines before copying a group whose references cannot
    fit the remaining node or absolute reference allowance, so neither a wide
    group nor a duplicate-heavy alias set is drained arbitrarily.

    The flag is meaningful for the additive caller: it is ``True`` only when
    that walk left no pending work. Pending entries beyond the bound are never
    inspected; one made solely of previously visited cross-edges is still
    reported conservatively as incomplete so the walk cannot grow past its
    bound.
    """
    found: list[BaseException] = []
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    frontier = 1
    while pending and len(found) < _FAILURE_WALK_NODE_LIMIT:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        found.append(item)
        cause = item.__cause__
        context = item.__context__
        children = item.exceptions if isinstance(item, BaseExceptionGroup) else None
        if require_complete:
            edges = len(children) if children is not None else 0
            if isinstance(cause, BaseException):
                edges += 1
            if isinstance(context, BaseException):
                edges += 1
            if edges > _FAILURE_WALK_NODE_LIMIT - len(found):
                return found, False
            if frontier + edges > _ADDITIVE_FRONTIER_LIMIT:
                return found, False
            frontier += edges
        if children is not None:
            pending.extend(children)
        if isinstance(cause, BaseException):
            pending.append(cause)
        if isinstance(context, BaseException):
            pending.append(context)
    return found, not pending


def _failure_leaves(exc: BaseException) -> list[BaseException]:
    """Return the legacy bounded leaf view without reading message text."""
    return _walk_failure_leaves(exc)[0]


def _additive_failure_leaves(exc: BaseException) -> tuple[list[BaseException], bool]:
    """Return the bounded additive leaf view and whether it is complete."""
    return _walk_failure_leaves(exc, require_complete=True)


def _agreeing_stamped_leaves(leaves: list[BaseException]) -> list[BaseException] | None:
    """Return the stamped leaves only when they agree on phase and stop class.

    ``None`` means sibling stamps disagree; an empty list means no leaf was
    stamped. Keeping this one rule here prevents the legacy metadata selector
    and the additive cause from drifting apart on sibling arbitration.
    """
    stamped = [item for item in leaves if _stamped(item)]
    if not stamped:
        return []
    values = {(_metadata_of(item)[0], _metadata_of(item)[1]) for item in stamped}
    return stamped if len(values) == 1 else None


def _selected_failure_leaf(exc: BaseException) -> BaseException | None:
    """Return the one authoritative leaf, or ``None`` when attribution is ambiguous.

    The legacy metadata tuple keeps this arbitration exactly: one original
    ordinal wins; otherwise exactly one stamped leaf; several stamped leaves
    are accepted only when they agree on phase and stop class. The additive
    cause applies the same agreement helper, adds its own stricter
    unanimous-cause rule across those siblings, and additionally requires a
    complete bounded walk.
    """
    leaves = _failure_leaves(exc)
    indexed = [item for item in leaves if _valid_index(item) is not None]
    if len(indexed) == 1:
        return indexed[0]
    if indexed:
        return None
    stamped = _agreeing_stamped_leaves(leaves)
    if stamped is None:
        return None
    if not stamped:
        return exc
    return stamped[0]


def public_failure_selects_self(exc: BaseException) -> bool:
    """Return whether the legacy selector picks ``exc`` itself.

    ``mark_public_failure`` may stamp an inner leaf that already owns an
    original criterion ordinal. Additive classifiers use this read-only check
    before attaching evidence, so an outer wrapper never writes its cause onto
    an unrelated selected leaf. The historical selector is unchanged.
    """
    return _selected_failure_leaf(exc) is exc


def public_failure_metadata(exc: BaseException | None) -> tuple[str, str, int | None]:
    """Return ``(phase, stop_class, original_criterion_index)`` from one leaf.

    A selector-stamped ordinal is authoritative: once one leaf carries the
    original scheduling index, its phase/subtype are the only ones considered.
    Without an ordinal, exactly one stamped leaf is allowed; zero or sibling
    disagreement yields the all-unknown tuple instead of mixing fields.
    """
    if exc is None:
        return "unknown", "unknown", None
    target = _selected_failure_leaf(exc)
    if target is None:
        return "unknown", "unknown", None
    return _metadata_of(target)


def public_failure_cause(exc: BaseException | None) -> str | None:
    """Return the additive typed cause of the authoritative leaf, if any.

    A unique indexed leaf owns its cause alone: a missing or malformed value is
    never borrowed from an unindexed sibling. Without an index, one stamped leaf
    is the authority; several stamped leaves are eligible only when they agree
    on phase and stop class and each independently stamps the same allowed
    cause. The cause is omitted entirely when the additive walk cannot prove
    the view complete within its 64-node/128-reference allowance, because an
    unexamined sibling could still disagree or own an unseen ordinal. An
    ambiguous or malformed shape omits the additive cause while leaving the
    legacy tuple untouched.
    """
    if exc is None:
        return None
    leaves, complete = _additive_failure_leaves(exc)
    if not complete:
        return None
    indexed = [item for item in leaves if _valid_index(item) is not None]
    if len(indexed) == 1:
        return _cause_of(indexed[0])
    if indexed:
        return None
    stamped = _agreeing_stamped_leaves(leaves)
    if stamped is None:
        return None
    if not stamped:
        return _cause_of(exc)
    causes = {_cause_of(item) for item in stamped}
    return causes.pop() if len(causes) == 1 else None


def _bounded_count(value: Any) -> int:
    return value if type(value) is int and 0 <= value <= _MAX_PUBLIC_COUNT else 0


def _identifier_values(value: Any) -> tuple[Any, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple, set, frozenset)):
        return ()
    return tuple(value)


def _ordered_required_slots(value: Any) -> tuple[str | None, ...] | None:
    """Return original criterion positions, or ``None`` when order is unknown.

    Only ordered containers keep the original 1-based positions. An invalid id
    becomes ``None`` rather than shifting later ordinals, because the contract
    pins an ordinal to the original ordered required set.
    """
    if not isinstance(value, (list, tuple)):
        return None
    return tuple(
        item if type(item) is str and _PUBLIC_CRITERION_ID.fullmatch(item) else None
        for item in value
    )


def sanitize_review_diagnostics(value: Any) -> dict[str, Any] | None:
    """Validate an untrusted diagnostics mapping at the JSONL boundary.

    Alternate/fake outcomes may carry arbitrary keys or values. Only the fixed
    schema survives; enums are stable, counts are bounded, and completed never
    exceeds required. The untrusted block deliberately carries no
    ``criterion_id``: without an independently verifiable ordered required set
    any supplied id would be a forged claim, so the bounded original ordinal is
    the only criterion attribution projected. Malformed metadata is omitted or
    downgraded, never allowed to affect the grade or exit code.
    """
    if not isinstance(value, Mapping):
        return None
    schema = value.get("schema")
    if type(schema) is not str or schema != PUBLIC_REVIEW_DIAGNOSTICS_SCHEMA:
        return None
    if value.get("available") is not True:
        return None
    required_count = _bounded_count(value.get("required_count"))
    completed_count = _bounded_count(value.get("completed_count"))
    if completed_count > required_count:
        completed_count = required_count
    result: dict[str, Any] = {
        "schema": PUBLIC_REVIEW_DIAGNOSTICS_SCHEMA,
        "available": True,
        "phase": _safe_enum(value.get("phase"), PUBLIC_REVIEW_PHASES),
        "stop_class": _safe_enum(value.get("stop_class"), PUBLIC_REVIEW_STOP_CLASSES),
        "completed_count": completed_count,
        "required_count": required_count,
        "supplement_attempts": _bounded_count(value.get("supplement_attempts")),
        "supplement_new_files": _bounded_count(value.get("supplement_new_files")),
    }
    index = value.get("criterion_index")
    if type(index) is int and 1 <= index <= required_count:
        result["criterion_index"] = index
    cause = _optional_enum(value.get("cause"), PUBLIC_REVIEW_CAUSES)
    if cause is not None:
        result["cause"] = cause
    timer_owner = _optional_enum(value.get("timer_owner"), PUBLIC_REVIEW_TIMER_OWNERS)
    if timer_owner is not None:
        result["timer_owner"] = timer_owner
    decision = _optional_enum(value.get("supplement_decision"), PUBLIC_SUPPLEMENT_DECISIONS)
    if "criterion_index" in result and decision is not None:
        result["supplement_decision"] = decision
    return result


def review_diagnostics(progress: PublicReviewProgress) -> dict[str, Any]:
    """Project only bounded, free-text-free metadata for ``lh.finished``.

    Model reasons, paths, commands, file contents, notes and step reasoning are
    deliberately absent. Completed criteria are counted as the DISTINCT
    members of the verified required set, so duplicate or unrelated entries
    never inflate the count. A criterion ordinal is projected only when it lies
    in the original ordered required set; no criterion id is emitted because
    the closed diagnostics contract needs the ordinal only and an id cannot be
    independently verified at the untrusted JSONL boundary. Malformed fields
    from an older plugin downgrade to unknown/zero rather than raising.
    """
    required_slots = _ordered_required_slots(progress.required_criteria)
    if required_slots:
        # Ordinals refer to the original ordered set, including invalid slots;
        # filtering them would silently renumber later criteria.
        required_count = min(len(required_slots), _MAX_PUBLIC_COUNT)
        verified_required = {slot for slot in required_slots if slot is not None}
        completed_count = min(
            len(
                {
                    value
                    for value in _identifier_values(progress.completed_criteria)
                    if type(value) is str
                    and _PUBLIC_CRITERION_ID.fullmatch(value) is not None
                    and value in verified_required
                }
            ),
            required_count,
        )
    else:
        required_count = _bounded_count(progress.required_count)
        completed_count = min(_bounded_count(progress.completed_count), required_count)
    result: dict[str, Any] = {
        "schema": PUBLIC_REVIEW_DIAGNOSTICS_SCHEMA,
        "available": True,
        "phase": _safe_enum(progress.phase, PUBLIC_REVIEW_PHASES),
        "stop_class": _safe_enum(progress.stop_class, PUBLIC_REVIEW_STOP_CLASSES),
        "completed_count": completed_count,
        "required_count": required_count,
        "supplement_attempts": _bounded_count(progress.supplement_attempts),
        "supplement_new_files": _bounded_count(progress.supplement_new_files),
    }
    index = progress.criterion_index
    if type(index) is int and 1 <= index <= required_count:
        result["criterion_index"] = index
    cause = _optional_enum(progress.cause, PUBLIC_REVIEW_CAUSES)
    if cause is not None:
        result["cause"] = cause
    timer_owner = _optional_enum(progress.timer_owner, PUBLIC_REVIEW_TIMER_OWNERS)
    if timer_owner is not None:
        result["timer_owner"] = timer_owner
    decision = _optional_enum(progress.supplement_decision, PUBLIC_SUPPLEMENT_DECISIONS)
    if "criterion_index" in result and decision is not None:
        result["supplement_decision"] = decision
    return result


def _receipt_counts(progress: Any) -> tuple[int, int]:
    """Return recovery counts from lists when available, else explicit counts.

    A list is authoritative only for the original required set: completed
    members outside that set (or duplicates) do not inflate the count. When a
    list is unavailable, its explicitly supplied bounded count is preserved
    instead of collapsing to zero; the two directions are independent.
    """
    required_values = _identifier_values(getattr(progress, "required_criteria", ()))
    completed_values = _identifier_values(getattr(progress, "completed_criteria", ()))
    if required_values:
        required = tuple(
            value for value in required_values
            if type(value) is str and _PUBLIC_CRITERION_ID.fullmatch(value) is not None
        )
        # Count the original slots, including an invalid one, so a later valid
        # ordinal is not silently renumbered in the recovery receipt.
        required_count = min(len(required_values), _MAX_PUBLIC_COUNT)
    else:
        explicit_required = getattr(progress, "required_count", None)
        required_count = (
            _bounded_count(explicit_required) if explicit_required is not None else 0
        )
        required = None
    if completed_values:
        completed = {
            value for value in completed_values
            if type(value) is str and _PUBLIC_CRITERION_ID.fullmatch(value) is not None
            and (required is None or value in required)
        }
        completed_count = min(len(completed), required_count)
    else:
        explicit_completed = getattr(progress, "completed_count", None)
        completed_count = (
            min(_bounded_count(explicit_completed), required_count)
            if explicit_completed is not None else 0
        )
    return completed_count, required_count


@dataclass(frozen=True)
class PublicTransportStop:
    """Correlated native failures carried on the original worker exception."""

    reason: str
    criterion_id: str
    parent: dict[str, Any]
    retry_failure: dict[str, Any] | None = None


@dataclass(frozen=True)
class PublicModelOutputStop:
    criterion_id: str
    failure: dict[str, Any]


@dataclass(frozen=True)
class PublicReviewProgress:
    """One invocation's view of a full public review.

    ``started`` is set only after the public-review stage is entered, so an
    unrelated planning/optional timeout cannot be mistaken for a public-review
    timeout. ``reason`` is set only when the stage stopped on a recoverable
    limit. The value is carried by a ContextVar and by the raised budget
    exception; it is never stored in a plugin-wide or cross-trial flag.
    """

    started: bool
    reason: str | None = None
    detail: str = ""
    deadline_unix: float | None = None
    total_seconds: float | None = None
    completed_criteria: tuple[str, ...] = ()
    required_criteria: tuple[str, ...] = ()
    refused: bool = False
    degradation: Mapping[str, Any] | None = None
    # Terminal attribution for the mandatory review only. ``criterion_index`` is
    # the outer 1-based scheduling index, not the singleton's synthetic ``ac1``.
    criterion_index: int | None = None
    criterion_id: str | None = None
    phase: str = "unknown"
    stop_class: str = "unknown"
    # Additive, optional evidence about the same owning failure. Absent values
    # preserve the legacy payload byte-for-byte.
    cause: str | None = None
    supplement_decision: str | None = None
    supplement_attempts: int = 0
    supplement_new_files: int = 0
    completed_count: int | None = None
    required_count: int | None = None
    # Set only by the timer that actually fired. Eligibility for the narrow
    # hosted continuation reads this typed value, never the reason text.
    timer_owner: str | None = None
    # Reviewed checks of the criteria whose checkpoints still prove themselves
    # when the review closes, under the ids a completed review would publish.
    # In-process carriage for the controller only: never part of the receipt
    # or of the terminal diagnostics.
    reviewed_checks: tuple[Mapping[str, Any], ...] = ()

    def message(self) -> str:
        return (
            "full public criterion review is incomplete ("
            + (self.reason or "incomplete")
            + "); validated per-criterion checkpoints are retained and P1 did not start"
        )

    def receipt(self) -> dict[str, Any]:
        completed_count, required_count = _receipt_counts(self)
        result: dict[str, Any] = {
            "schema": "long-horizon/public-review-recovery/v1",
            "reason": self.reason or "incomplete",
            "detail": self.detail[:1000],
            "stage": "public-verification",
            "review_started": self.started,
            "deadline_unix": self.deadline_unix,
            "total_seconds": self.total_seconds,
            "completed_criteria": list(_identifier_values(self.completed_criteria)),
            "required_criteria": list(_identifier_values(self.required_criteria)),
            "completed_count": completed_count,
            "required_count": required_count,
            "refused": self.refused,
            "degradation": dict(self.degradation) if isinstance(self.degradation, Mapping) else {},
            "criterion_index": self.criterion_index,
            "criterion_id": self.criterion_id,
            "phase": _safe_enum(self.phase, PUBLIC_REVIEW_PHASES),
            "stop_class": _safe_enum(self.stop_class, PUBLIC_REVIEW_STOP_CLASSES),
            "supplement_attempts": (
                self.supplement_attempts
                if type(self.supplement_attempts) is int and self.supplement_attempts >= 0 else 0
            ),
            "supplement_new_files": (
                self.supplement_new_files
                if type(self.supplement_new_files) is int and self.supplement_new_files >= 0 else 0
            ),
        }
        cause = _optional_enum(self.cause, PUBLIC_REVIEW_CAUSES)
        if cause is not None:
            result["cause"] = cause
        timer_owner = _optional_enum(self.timer_owner, PUBLIC_REVIEW_TIMER_OWNERS)
        if timer_owner is not None:
            result["timer_owner"] = timer_owner
        decision = _optional_enum(self.supplement_decision, PUBLIC_SUPPLEMENT_DECISIONS)
        if (
            type(self.criterion_index) is int
            and 1 <= self.criterion_index <= 100_000
            and decision is not None
        ):
            result["supplement_decision"] = decision
        return result


# Call-local progress shared by the plugin stage and the suite wrapper. A
# ContextVar follows the current async invocation, so a resumed trial or a
# concurrent preparation cannot inherit another trial's marker.
_PROGRESS: ContextVar[PublicReviewProgress | None] = ContextVar("long_horizon_public_review", default=None)


_CAPACITY_ERRNOS = frozenset(
    value
    for value in (errno.ENOSPC, getattr(errno, "EDQUOT", None), getattr(errno, "EFBIG", None))
    if value is not None
)


def capacity_os_error(value: Any) -> OSError | None:
    """Return a real volume-capacity failure, never a permission/path error."""
    if isinstance(value, OSError) and value.errno in _CAPACITY_ERRNOS:
        return value
    if isinstance(value, BaseExceptionGroup):
        for item in value.exceptions:
            found = capacity_os_error(item)
            if found is not None:
                return found
    return None


def storage_capacity_progress(
    exc: OSError,
    *,
    started: bool = False,
    deadline_unix: float | None = None,
    total_seconds: float | None = None,
) -> PublicReviewProgress:
    return PublicReviewProgress(
        started=started,
        reason="storage_capacity",
        detail=f"{type(exc).__name__}: {exc}"[:1000],
        deadline_unix=deadline_unix,
        total_seconds=total_seconds,
    )


class PlanningWindowElapsed(TimeoutError):
    """The implicit planning slice expired without a strictly new criterion.

    The owner is carried as a typed attribute so a caller never has to infer it
    from the exception message or a model-generated reason.
    """

    def __init__(self, owner: str) -> None:
        super().__init__("implicit planning window elapsed without strict review progress")
        self.public_review_timer_owner = _safe_enum(owner, PUBLIC_REVIEW_TIMER_OWNERS)


def recoverable_public_review_error(exhausted: type[BaseException], progress: PublicReviewProgress):
    """Keep the controller's existing ``artifacts.exhausted -> p0_saved`` path."""
    error = exhausted(progress.message())
    error.public_review = progress
    error.reason = progress.reason or "incomplete"
    error.recoverable_public_review = True
    return error


def clear_public_review() -> None:
    _PROGRESS.set(None)


def set_public_review(progress: PublicReviewProgress) -> None:
    _PROGRESS.set(progress)


def current_public_review() -> PublicReviewProgress | None:
    progress = _PROGRESS.get()
    return progress if isinstance(progress, PublicReviewProgress) else None


def public_review_failure(value: Any) -> PublicReviewProgress | None:
    """Return the typed recoverable reason carried by a planning failure."""
    progress = getattr(value, "public_review", None)
    if isinstance(progress, PublicReviewProgress) and progress.reason is not None:
        return progress
    return None


def started_public_review() -> PublicReviewProgress | None:
    """Return call-local review progress only after the review stage was entered."""
    progress = current_public_review()
    if isinstance(progress, PublicReviewProgress) and progress.started:
        return progress
    return None


def with_reason(progress: PublicReviewProgress, reason: str, detail: str = "") -> PublicReviewProgress:
    return replace(progress, reason=reason, detail=detail or progress.detail)
