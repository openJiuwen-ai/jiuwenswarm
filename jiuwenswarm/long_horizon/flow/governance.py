# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Adapted from the LH research branch (lh/review_governance.py, lh/review_admissions.py,
# lh/progress.py, pact_core/gate.py, pact_core/review_decision.py at c7a6938): the
# rules keep the LH constants; persistence, ledgers and file locks are dropped.

"""Review governance: gaps, decisions, admission fuses, progress and time.

Pure, in-memory helpers the review loop consults before spending a model
call. They never grant acceptance: acceptance needs passing checks plus a
complete verdict from an independent Reviewer (see :mod:`.loop`).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Mapping

if TYPE_CHECKING:
    from jiuwenswarm.long_horizon.flow.run import LHRun

# LH review governance constants.
DIAGNOSIS_LIMIT = 64
ACCEPTANCE_LIMIT = 32
SAME_INPUT_LIMIT = 2
PROGRESSION_STOP_ROUNDS = 3
DIAGNOSIS_PAUSE_ROUNDS = 2
MIN_TURN_SECONDS = 60.0
DEFAULT_WORKER_SECONDS = 300.0
DEFAULT_CHECK_SECONDS = 120.0
RECENT_SAMPLES = 3

_GAP_BLOCK = re.compile(r"<pact-gaps\b[^>]*>\s*(.*?)\s*</pact-gaps\s*>", re.DOTALL | re.IGNORECASE)
_LIST_PREFIX = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)")
_FALLBACK_GAP_LINE = re.compile(r"(?m)^\s*(?:#{1,6}\s+|[-*+]\s+|\d+[.)]\s+)(.+?)\s*$")
_WHITESPACE = re.compile(r"\s+")
_TRAILING_PUNCTUATION = re.compile(r"[\s.;:,!?，。；：！？]+$")
_DECISIONS_BLOCK = re.compile(r"<pact-check-decisions>\s*(.*?)\s*</pact-check-decisions>", re.DOTALL | re.IGNORECASE)
_VERDICTS = frozenset({"complete", "continue", "failed"})


# ----------------------------------------------------------------------
# gaps
# ----------------------------------------------------------------------

def normalize_gap_id(text: str) -> str:
    """A stable fingerprint for one semantic gap description."""
    normalized = _LIST_PREFIX.sub("", str(text).strip())
    normalized = _WHITESPACE.sub(" ", normalized).strip()
    normalized = _TRAILING_PUNCTUATION.sub("", normalized).lower()
    if not normalized:
        return ""
    return "gap:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _gap_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        for key in ("text", "gap", "description", "signature", "reason", "id"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                return [item]
        return []
    if isinstance(value, list):
        result: list[str] = []
        for item in value:
            result.extend(_gap_values(item))
        return result
    return []


def extract_gap_ids(text: str) -> list[str] | None:
    """Gap ids from the ``<pact-gaps>`` block; ``None`` when the block is absent."""
    blocks = list(_GAP_BLOCK.finditer(text or ""))
    if not blocks:
        return None
    ids: list[str] = []
    for match in blocks:
        try:
            payload = json.loads(match.group(1))
        except (TypeError, ValueError):
            continue
        for description in _gap_values(payload):
            gap_id = normalize_gap_id(description)
            if gap_id and gap_id not in ids:
                ids.append(gap_id)
    return ids


def extract_text_gap_ids(text: str) -> list[str]:
    """Presentation-level fallback ids: list items and headings."""
    ids: list[str] = []
    for match in _FALLBACK_GAP_LINE.finditer(text or ""):
        gap_id = normalize_gap_id(match.group(1))
        if gap_id and gap_id not in ids:
            ids.append(gap_id)
    return ids


def review_gap_ids(text: str) -> list[str]:
    """Structured gaps when supplied, else the conservative text fingerprint."""
    structured = extract_gap_ids(text)
    return structured if structured is not None else extract_text_gap_ids(text)


# ----------------------------------------------------------------------
# decisions
# ----------------------------------------------------------------------

_MARKERS = {"PACT_COMPLETE": "complete", "PACT_FAILED": "failed"}
_MAX_JSON_STARTS = 512


def _ending_json(text: str) -> dict | None:
    """The JSON object that ends ``text``: bare, or the whole content of a final ``json`` fenced block."""
    body = (text or "").rstrip()
    if body.endswith("```"):
        inner_end = len(body) - 3
        opening = body.rfind("```", 0, inner_end)
        if opening < 0:
            return None
        block = body[opening + 3:inner_end]
        newline = block.find("\n")
        if newline < 0 or block[:newline].strip().lower() not in ("", "json"):
            return None
        try:
            value = json.loads(block[newline + 1:])
        except ValueError:
            return None
        return value if isinstance(value, dict) else None
    if not body.endswith("}"):
        return None
    decoder = json.JSONDecoder()
    start = len(body)
    for _ in range(_MAX_JSON_STARTS):
        start = body.rfind("{", 0, start)
        if start < 0:
            return None
        try:
            value, end = decoder.raw_decode(body, start)
        except ValueError:
            continue
        if end == len(body):
            return value if isinstance(value, dict) else None
    return None


def parse_review_marker(text: str) -> str:
    """``complete`` / ``failed`` from an exact last-line marker, else ``continue``."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return "continue"
    return _MARKERS.get(lines[-1], "continue")


@dataclass(frozen=True)
class ReviewDecision:
    """An acceptance review's verdict.

    Attributes:
        verdict: ``complete`` / ``continue`` / ``failed``.
        source: ``json`` / ``marker`` / ``missing`` (no usable decision).
        reason: Optional reason from the structured decision.
    """

    verdict: str
    source: str
    reason: str = ""


def parse_review_decision(text: str) -> ReviewDecision:
    """Read the final acceptance verdict; only the end of the reply counts.

    The decision is a JSON object that ends the reply (bare or as a final
    fenced block), optionally followed by a ``PACT_COMPLETE`` /
    ``PACT_FAILED`` marker line. JSON earlier in the reply is ignored. A
    marker that contradicts the JSON right before it, an unknown verdict, or
    no final decision is ``missing``, so the caller asks for one format repair.
    """
    body = (text or "").rstrip()
    lines = body.splitlines()
    marker = _MARKERS.get(lines[-1].strip()) if lines else None
    if marker is not None:
        body = "\n".join(lines[:-1]).rstrip()
    structured = _ending_json(body)
    if structured is not None and "verdict" in structured:
        verdict = str(structured.get("verdict", "")).strip().lower()
        if verdict not in _VERDICTS:
            return ReviewDecision("continue", "missing", "unknown verdict")
        if marker is not None and marker != verdict:
            return ReviewDecision("continue", "missing", "verdict conflicts with the marker line")
        reason = structured.get("reason")
        return ReviewDecision(verdict, "json", reason if isinstance(reason, str) else "")
    if marker is not None:
        return ReviewDecision(marker, "marker")
    return ReviewDecision("continue", "missing")


def parse_check_decisions(text: str) -> tuple[list[dict], list[str]]:
    """``<pact-check-decisions>`` rows (name, version, action, reason) and diagnostics."""
    rows: list[dict] = []
    diagnostics: list[str] = []
    for block in _DECISIONS_BLOCK.findall(text or ""):
        try:
            payload = json.loads(block)
        except ValueError as exc:
            diagnostics.append(f"Ignored malformed check decisions: {exc}")
            continue
        if not isinstance(payload, list):
            diagnostics.append("Ignored check decisions: expected an array")
            continue
        for item in payload:
            if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                    or type(item.get("version")) is not int or item["version"] <= 0
                    or item.get("action") not in ("admit", "suspend")
                    or not isinstance(item.get("reason"), str) or not item["reason"].strip()):
                diagnostics.append("Ignored check decision: name, version, action (admit|suspend) and reason required")
                continue
            rows.append({"name": item["name"], "version": item["version"], "action": item["action"],
                         "reason": item["reason"].strip()})
    return rows, diagnostics


# ----------------------------------------------------------------------
# admission fuses
# ----------------------------------------------------------------------

@dataclass
class ReviewAdmissions:
    """LH review admission: consecutive fuses since progress and a same-input limit."""

    epoch: int = 0
    consecutive: dict[str, int] = field(default_factory=lambda: {"diagnosis": 0, "acceptance": 0})
    per_input: dict[tuple[str, str, int], int] = field(default_factory=dict)

    @staticmethod
    def category(purpose: str) -> str:
        """``acceptance`` is its own category; every other purpose is ``diagnosis``."""
        return "acceptance" if purpose == "acceptance" else "diagnosis"

    def admit(self, purpose: str, key: str) -> str | None:
        """Count a review or return the refusal stop reason."""
        category = self.category(purpose)
        limit = ACCEPTANCE_LIMIT if category == "acceptance" else DIAGNOSIS_LIMIT
        if self.consecutive[category] >= limit:
            return "review_fuse_reached"
        input_key = (key, category, self.epoch)
        if self.per_input.get(input_key, 0) >= SAME_INPUT_LIMIT:
            return "review_limit_reached"
        self.consecutive[category] += 1
        self.per_input[input_key] = self.per_input.get(input_key, 0) + 1
        return None

    def progressed(self) -> None:
        """Measured progress opens a new epoch and resets the fuses."""
        self.epoch += 1
        self.consecutive = {"diagnosis": 0, "acceptance": 0}

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form (resume state)."""
        return {"epoch": self.epoch, "consecutive": dict(self.consecutive),
                "per_input": [[key, category, epoch, count]
                              for (key, category, epoch), count in self.per_input.items()]}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ReviewAdmissions":
        """Rebuild from :meth:`to_dict`."""
        consecutive = {"diagnosis": 0, "acceptance": 0}
        consecutive.update({str(key): int(count) for key, count in (value.get("consecutive") or {}).items()})
        per_input = {(str(key), str(category), int(epoch)): int(count)
                     for key, category, epoch, count in value.get("per_input") or []}
        return cls(epoch=int(value.get("epoch") or 0), consecutive=consecutive, per_input=per_input)


def review_input_key(tree: str, checks_digest: str, decisions: list[dict]) -> str:
    """Admission identity of a review input (tree, checks, user decisions)."""
    payload = json.dumps([tree, checks_digest, decisions], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------
# progress
# ----------------------------------------------------------------------

@dataclass
class ProgressGuard:
    """Stops a review loop that keeps producing the same gaps (LH ``ReviewProgressGuard``)."""

    last_gaps: frozenset[str] | None = None
    last_failures: int | None = None
    last_tree: str | None = None
    no_progress_rounds: int = 0
    same_gap_rounds: int = 0
    diagnosis_streak: int = 0
    diagnosis_paused: bool = False
    stop: str | None = None

    def observe(self, *, purpose: str, gaps: list[str], failures: int, tree: str) -> bool:
        """Observe one review after a new worker; returns whether it advanced."""
        current = frozenset(gaps)
        previous = self.last_gaps
        advanced = (
            (self.last_failures is not None and failures < self.last_failures)
            or (previous is not None and current < previous)
        )
        changed = previous is None or current != previous or tree != self.last_tree
        if purpose == "diagnostic":
            if not advanced and not changed:
                self.diagnosis_streak += 1
                self.diagnosis_paused = self.diagnosis_streak >= DIAGNOSIS_PAUSE_ROUNDS
            else:
                self.diagnosis_streak = 0
                self.diagnosis_paused = False
        elif advanced:
            self.no_progress_rounds = 0
            self.same_gap_rounds = 0
        else:
            self.no_progress_rounds += 1
            self.same_gap_rounds = 0 if changed else self.same_gap_rounds + 1
            if self.same_gap_rounds >= PROGRESSION_STOP_ROUNDS:
                self.stop = "review_no_progress_same_gap"
            elif self.no_progress_rounds >= PROGRESSION_STOP_ROUNDS:
                self.stop = "review_no_progress"
        self.last_gaps, self.last_failures, self.last_tree = current, failures, tree
        return advanced

    def recover(self) -> None:
        """Measured progress elsewhere (checks) clears the stop and counters."""
        self.no_progress_rounds = self.same_gap_rounds = self.diagnosis_streak = 0
        self.diagnosis_paused = False
        self.stop = None

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form (resume state)."""
        value = asdict(self)
        value["last_gaps"] = sorted(self.last_gaps) if self.last_gaps is not None else None
        return value

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ProgressGuard":
        """Rebuild from :meth:`to_dict`."""
        gaps = value.get("last_gaps")
        failures = value.get("last_failures")
        return cls(
            last_gaps=frozenset(str(item) for item in gaps) if gaps is not None else None,
            last_failures=int(failures) if failures is not None else None,
            last_tree=value.get("last_tree"),
            no_progress_rounds=int(value.get("no_progress_rounds") or 0),
            same_gap_rounds=int(value.get("same_gap_rounds") or 0),
            diagnosis_streak=int(value.get("diagnosis_streak") or 0),
            diagnosis_paused=bool(value.get("diagnosis_paused")),
            stop=value.get("stop"),
        )


# ----------------------------------------------------------------------
# time
# ----------------------------------------------------------------------

def acceptance_scope(run: LHRun) -> str:
    """Compare full acceptances only for the same obligations and active checks."""
    methods = [(check.fingerprint(), check.version, check.disposition)
               for check in run.checks if check.disposition != "suspended"]
    payload = [run.contract, run.brief, run.user_decisions, run.material_questions, methods]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


@dataclass
class Timings:
    """Observed durations used for time admission (seconds)."""

    worker: list[float] = field(default_factory=list)
    checks: list[float] = field(default_factory=list)
    acceptance: list[float] = field(default_factory=list)  # all attempts, including failed or interrupted ones
    reviewer: list[float] = field(default_factory=list)  # completed acceptance reviews, including verdict repair
    full_acceptance: list[tuple[str, str, float]] = field(default_factory=list)  # scope, accepted tree, seconds

    def record_acceptance(self, scope: str, tree: str, seconds: float) -> None:
        """Repeated confirmation of one tree contributes only its slowest cost."""
        if not scope or not tree or not math.isfinite(seconds) or seconds <= 0:
            return
        for index, (previous_scope, previous_tree, previous_seconds) in enumerate(self.full_acceptance):
            if (previous_scope, previous_tree) == (scope, tree):
                seconds = max(seconds, previous_seconds)
                self.full_acceptance.pop(index)
                break
        self.full_acceptance.append((scope, tree, seconds))

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Timings":
        """Rebuild from :func:`dataclasses.asdict` output (resume state)."""
        timings = cls(**{name: [float(item) for item in value.get(name) or []]
                         for name in ("worker", "checks", "acceptance", "reviewer")})
        if "reviewer" not in value:  # Legacy observations have no comparable tree identity.
            timings.reviewer = timings.acceptance.copy()
        for scope, tree, seconds in value.get("full_acceptance") or []:
            timings.record_acceptance(scope, tree, float(seconds))
        return timings


def _recent_mean(values: list[float], default: float) -> float:
    recent = [value for value in values[-3:] if value > 0]
    return sum(recent) / len(recent) if recent else default


def acceptance_reserve(total: float, timings: Timings, *, scope: str = "") -> float:
    """Keep 5% of T until three distinct trees have completed comparable acceptances."""
    full = [seconds for key, _, seconds in timings.full_acceptance if key == scope][-RECENT_SAMPLES:]
    recent = [seconds for seconds in timings.reviewer if math.isfinite(seconds) and seconds > 0][-RECENT_SAMPLES:]
    cold = 0.05 * total if len(full) < RECENT_SAMPLES else 0.0
    return max(600.0, cold, 1.25 * max(full + recent, default=0.0))


def worker_round_estimate(timings: Timings) -> float:
    """Expected seconds of one worker round plus its checks (LH ``W``)."""
    return _recent_mean(timings.worker, DEFAULT_WORKER_SECONDS) + _recent_mean(timings.checks, DEFAULT_CHECK_SECONDS)


@dataclass(frozen=True)
class FirstPassBudget:
    """Absolute P1 and verification cutoffs, measured from the original run."""

    worker_deadline: float
    checks_deadline: float
    target_start: float

    @property
    def latest_start(self) -> float:
        """The last handoff that still admits one minimum coding turn."""
        return self.worker_deadline - MIN_TURN_SECONDS


def first_pass_budget(run: LHRun) -> FirstPassBudget:
    """Protect the initial checks separately from the final fresh acceptance."""
    from jiuwenswarm.long_horizon.host.checks import VERIFICATION_RUNTIME, checks_digest

    reserve = acceptance_reserve(run.windows.total, run.timings, scope=acceptance_scope(run))
    digest = checks_digest(run.checks)
    observed = [
        result.duration_seconds for result in run.verifications
        if result.runtime_contract == VERIFICATION_RUNTIME and result.checks_digest == digest
        and result.passed and math.isfinite(result.duration_seconds) and result.duration_seconds > 0
    ]
    checks_deadline = run.windows.soft_deadline - reserve
    worker_deadline = checks_deadline - _recent_mean(observed, DEFAULT_CHECK_SECONDS)
    target_start = worker_deadline - _recent_mean(run.timings.worker, DEFAULT_WORKER_SECONDS)
    return FirstPassBudget(worker_deadline, checks_deadline, target_start)


@dataclass(frozen=True)
class TimeAdmission:
    """Whether another worker / diagnosis round and an acceptance still fit."""

    worker_allowed: bool
    acceptance_allowed: bool
    soft_remaining: float
    reserve: float
    round_estimate: float


def time_admission(soft_deadline: float, total: float, timings: Timings, *,
                   now: float | None = None, scope: str = "") -> TimeAdmission:
    """LH time admission: ``S - now > W + A`` for work, ``S - now >= A`` for acceptance."""
    remaining = soft_deadline - (time.time() if now is None else now)
    reserve = acceptance_reserve(total, timings, scope=scope)
    estimate = worker_round_estimate(timings)
    return TimeAdmission(
        worker_allowed=remaining > estimate + reserve,
        acceptance_allowed=remaining >= reserve,
        soft_remaining=remaining,
        reserve=reserve,
        round_estimate=estimate,
    )


__all__ = [
    "ACCEPTANCE_LIMIT",
    "DIAGNOSIS_LIMIT",
    "FirstPassBudget",
    "MIN_TURN_SECONDS",
    "ProgressGuard",
    "ReviewAdmissions",
    "ReviewDecision",
    "TimeAdmission",
    "Timings",
    "acceptance_reserve",
    "acceptance_scope",
    "extract_gap_ids",
    "first_pass_budget",
    "normalize_gap_id",
    "parse_check_decisions",
    "parse_review_decision",
    "parse_review_marker",
    "review_gap_ids",
    "review_input_key",
    "time_admission",
    "worker_round_estimate",
]
