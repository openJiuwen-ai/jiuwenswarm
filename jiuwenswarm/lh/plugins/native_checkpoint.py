# Copyright (c) 2026 Chrys. All rights reserved.

"""Own-Work completed planning stages, independent of native session continuation."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import logging
import os
import re
import stat
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from jiuwenswarm.pact_core.artifacts import write_json_atomic
from pydantic import TypeAdapter

from ..capacity import scaled
from ..planning_checkpoint import NativeArtifactInvalid, PlanningCheckpointError
from ..public_review import (
    PUBLIC_SUPPLEMENT_DECISIONS,
    PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS,
    PublicModelOutputStop,
    PublicTransportStop,
    mark_public_failure,
)
from ..reviewer_execution import NonDegradableIntegrityError
from ..side_calls import SideCallIntegrityError, view_identity


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def _optional_guard_required(admission: Any) -> bool:
    """Whether a sibling-criterion gate is needed for this admission.

    No admission has no governed role-call counter. An explicit
    ``max_role_calls=None`` is provably uncapped. Everything else, including a
    known finite limit and an opaque third-party admission whose capacity
    cannot be proven, is treated conservatively while another criterion
    remains. This is a read-only policy decision; it never reserves a call.
    """
    if admission is None:
        return False
    # The native clarification package owns the one budget-accessor policy.
    # Import lazily so the portable suite remains importable without it.
    from jiuwenswarm.long_horizon.clarification.model import role_call_limit

    known, limit = role_call_limit(admission)
    return not (known and limit is None)


def owned_file(root: Path, path: Path, *, limit: int | None = None) -> bytes:
    limit = scaled(16 * 1024 * 1024) if limit is None else limit
    """Read bounded public native receipts, never provider config/state/streams."""
    root, path = root.absolute(), path.absolute()
    if ".." in path.parts or ".." in root.parts or not path.is_relative_to(root) or path == root:
        raise PlanningCheckpointError("native receipt escapes its invocation")
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise PlanningCheckpointError("native receipt path is a symlink")
        if parent == root:
            break
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise PlanningCheckpointError("unsafe or oversized native receipt")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        opened = os.fstat(source.fileno())

        def identity(item):
            return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns

        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or identity(opened) != identity(info):
            raise PlanningCheckpointError("native receipt changed while opening")
        raw = source.read(limit + 1)
        if len(raw) > limit or identity(os.fstat(source.fileno())) != identity(opened):
            raise PlanningCheckpointError("native receipt changed while reading")
        return raw


_RETRYABLE_STREAM = re.compile(
    r"^\[181001\] model call failed, reason: (?:"
    r"LLM stream timeout: stream frame timeout: stage=(?:idle_chunk|first_chunk),"
    r"|openAI API async stream error: (?:ReadError|APIConnectionError|APITimeoutError|ReadTimeout)\b"
    r"|openAI API async invoke error: (?:ReadError|APIConnectionError|APITimeoutError|ReadTimeout)\b)"
)
_REPEATED_OUTPUT = re.compile(
    r"\[181001\] model call failed, reason: LLM repeated stream output detected: "
    r"field=(?P<field>reasoning_content|content), unit="
    r"""(?:'(?:[^'\\\r\n]|\\.){1,320}'|"(?:[^"\\\r\n]|\\.){1,320}"), """
    r"repeat_count=(?P<count>[1-9][0-9]{0,3})"
)
_REPEATED_OUTPUT_REASON = "native_repeated_stream_output"
_LOG = logging.getLogger(__name__)
_USAGE_KEYS = ("input_tokens", "output_tokens", "total_tokens")


def _leaf_exceptions(exc: BaseException):
    """Yield independent failures without leaking an ExceptionGroup to callers."""
    if isinstance(exc, BaseExceptionGroup):
        for item in exc.exceptions:
            yield from _leaf_exceptions(item)
    else:
        yield exc


def _public_stream_failure(failure: Exception, root: Path) -> dict | None:
    """Classify only a native failure with matching machine receipts and error event."""
    from jiuwenswarm.long_horizon.worker import WorkerExecutionError

    if not isinstance(failure, WorkerExecutionError) or failure.code != "NATIVE_FAILED" or failure.result is None:
        return None
    result = failure.result
    if result.status != "failed" or type(result.exit_code) is not int or result.exit_code != 1:
        return None
    try:
        directory = Path(failure.output_dir).absolute()
        if directory == root.absolute() or not directory.is_relative_to(root.absolute()):
            return None
        raws = {
            name: owned_file(root, directory / name, limit=65536) for name in ("metadata.json", "terminal-result.json")
        }
        meta, terminal = (json.loads(raws[name]) for name in ("metadata.json", "terminal-result.json"))
        if not isinstance(meta, dict) or not isinstance(terminal, dict):
            return None
        error = terminal.get("error")
        if not isinstance(error, dict):
            return None
        message = error.get("message")
        session, request = terminal.get("session_id"), terminal.get("request_id")
        if not (
            terminal.get("schema_version") == "0.1"
            and terminal.get("type") == "result"
            and terminal.get("status") == "failed"
            and type(terminal.get("exit_code")) is int
            and terminal["exit_code"] == 1
            and error.get("code") == "RUNTIME_ERROR"
            and isinstance(message, str)
            and len(message) <= 4000
            and isinstance(session, str)
            and session
            and isinstance(request, str)
            and request
            and session == meta.get("session_id") == result.session_id
            and request == meta.get("request_id")
            and meta.get("status") == "failed"
            and meta.get("failure_code") == "NATIVE_FAILED"
            and re.fullmatch(r"public-verification-(?:review-)?ac1-(?:investigation|synthesis)", meta.get("stage", ""))
            and meta.get("read_only") is True
            and type(meta.get("actual_exit_code")) is int
            and meta["actual_exit_code"] == 1
            and meta.get("timed_out") is False
            and "signal" in meta
            and meta["signal"] is None
            and meta.get("protocol_error", "missing") is None
            and meta.get("budget_stop_observed") is False
        ):
            return None
        if not any(
            row.get("type") == "event"
            and row.get("event_type") == "chat.error"
            and row.get("request_id") == request
            and row.get("session_id") == session
            and isinstance(row.get("payload"), dict)
            and row["payload"].get("error") == message
            for row in result.events
            if isinstance(row, dict)
        ):
            return None
        anomaly = _REPEATED_OUTPUT.fullmatch(message)
        if anomaly is not None:
            if (
                error.get("retryable") is not False
                or int(anomaly["count"]) < 2
                or not re.fullmatch(r"[0-9]+-" + re.escape(meta["stage"]), directory.name)
            ):
                return None
            # The native diagnostic quotes a fragment of model output. Keep only
            # its field and repetition count in the outer review receipt.
            classification = {
                "reason": _REPEATED_OUTPUT_REASON, "field": anomaly["field"], "repeat_count": int(anomaly["count"])
            }
        elif _RETRYABLE_STREAM.match(message):
            classification = {
                "reason": "transport_idle_stream" if "LLM stream timeout:" in message else "transport_connection_stream"
            }
        else:
            return None
        return {
            **classification,
            "failed_session_id": session,
            "failed_request_id": request,
            "stage": meta["stage"],
            "machine_receipts": [
                {"path": str(directory / name), "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in raws.items()
            ],
        }
    except (OSError, ValueError, TypeError, KeyError, AttributeError, PlanningCheckpointError):
        return None


def public_transport_failure(failure: Exception, root: Path) -> dict | None:
    """Return only failures that authorize the existing one-shot transport retry."""
    proof = _public_stream_failure(failure, root)
    return proof if proof is not None and proof["reason"] != _REPEATED_OUTPUT_REASON else None


def known_retry_usage(parent, current):
    units = [*parent, current]
    known = {
        key: sum(unit[key] for unit in units)
        for key in _USAGE_KEYS
        if all(isinstance(unit, dict) and type(unit.get(key)) is int and unit[key] >= 0 for unit in units)
    }
    unknown = [key for key in _USAGE_KEYS if key not in known]
    return known, unknown


def receipt_json(root: Path, path: Path) -> dict:
    try:
        value = json.loads(owned_file(root, path))
        if not isinstance(value, dict):
            raise ValueError("object required")
        return value
    except (OSError, ValueError, TypeError) as exc:
        raise PlanningCheckpointError("invalid native receipt") from exc


def reviewed_origin(root: Path, criterion: Any, value: Any, store_type: Any, expected_identity: dict) -> dict:
    try:
        return _reviewed_origin(root, criterion, value, store_type, expected_identity)
    except PlanningCheckpointError:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise PlanningCheckpointError("invalid independent native criterion provenance") from exc


def _reviewed_origin(root: Path, criterion: Any, value: Any, store_type: Any, expected_identity: dict) -> dict:
    """Use public artifacts and the public native store; no private model state."""
    criterion_value = criterion.model_dump(mode="json")
    matches = []
    folder = root / "public-verification-checkpoints"
    if not folder.exists() or folder.is_symlink():
        raise PlanningCheckpointError("native reviewed criterion receipt missing")
    for path in folder.glob("*/*.json"):
        record = receipt_json(root, path)
        if record.get("criterion") != criterion_value:
            continue
        if record.get("identity") != expected_identity:
            raise PlanningCheckpointError("native reviewed criterion does not bind the current public inputs/runtime")
        # The native store rechecks identity, schema, criterion/value hashes,
        # normalized fields, coverage, commands and its own secure file contract.
        loaded = store_type(path.parent.parent, record["identity"]).load_with_receipt(criterion)
        normalized = (
            []
            if loaded is None
            else [
                check.model_copy(update={"id": f"ac1-check{n}"}).model_dump(mode="json")
                for n, check in enumerate(loaded[0].checks, 1)
            ]
        )
        if loaded is None or normalized != [check.model_dump(mode="json") for check in value.checks]:
            raise PlanningCheckpointError("native reviewed criterion differs from returned value")
        origin = record["provenance"]
        refs = [{"path": str(path), "sha256": loaded[1]["sha256"]}]
        sessions: set[str] = set()
        for role, stage in (("generation", "public-verification-ac1"), ("review", "public-verification-review-ac1")):
            proof = origin[role]
            source = Path(proof["path"])
            raw = owned_file(root, source)
            if hashlib.sha256(raw).hexdigest() != proof["sha256"]:
                raise PlanningCheckpointError("native public stage receipt changed")
            receipt = json.loads(raw)
            if receipt["stage"] != stage or receipt["status"] != "completed":
                raise PlanningCheckpointError("native public stage did not complete")
            if receipt["synthesis_tool_policy"] != "none" or receipt["native_turns"] != proof["native_turns"]:
                raise PlanningCheckpointError("native public stage policy/provenance mismatch")
            pair = {receipt["investigation_session_id"], receipt["synthesis_session_id"]}
            if len(pair) != 2 or any(not isinstance(x, str) or not x for x in pair) or sessions & pair:
                raise PlanningCheckpointError("public generation and review sessions are not independent")
            sessions.update(pair)
            if any(proof[k] != receipt[k] for k in ("investigation_session_id", "synthesis_session_id")):
                raise PlanningCheckpointError("native public stage session binding changed")
            refs.append({"path": str(source), "sha256": proof["sha256"]})
            accepted = []
            for artifact in root.glob(f"accepted-{stage}-*.json"):
                candidate = receipt_json(root, artifact)
                if candidate.get("public_stage_receipt", {}).get("path") == str(source):
                    if (
                        candidate.get("stage") != stage
                        or candidate.get("session_id") != receipt["synthesis_session_id"]
                    ):
                        raise PlanningCheckpointError("native accepted artifact session/stage mismatch")
                    if role == "generation":
                        # Bind the generation value to this exact criterion. The
                        # receipt alone proves a run, not which criterion it served.
                        generated = candidate.get("value")
                        checks = generated.get("checks") if isinstance(generated, dict) else None
                        if not isinstance(checks, list) or not checks:
                            raise PlanningCheckpointError("native generation did not contain criterion checks")
                        for check in checks:
                            targets = check.get("target_ac_ids") if isinstance(check, dict) else None
                            if (
                                not isinstance(targets, list)
                                or not targets
                                or any(not isinstance(target, str) or target != criterion.id for target in targets)
                            ):
                                raise PlanningCheckpointError("native generation belongs to another criterion")
                    if role == "review" and candidate.get("value") != record["value"]:
                        raise PlanningCheckpointError("cached value differs from the independently reviewed artifact")
                    accepted.append(artifact)
            if len(accepted) != 1:
                raise PlanningCheckpointError("native accepted stage artifact missing or ambiguous")
            refs.append({"path": str(accepted[0]), "sha256": hashlib.sha256(owned_file(root, accepted[0])).hexdigest()})
            observed = set()
            for turn in receipt["native_turns"]:
                if turn["status"] != "completed" or turn["stage"] not in {
                    stage + "-investigation",
                    stage + "-synthesis",
                }:
                    raise PlanningCheckpointError("invalid completed native public turn")
                call = Path(turn["output_dir"])
                metadata = receipt_json(root, call / "metadata.json")
                terminal = receipt_json(root, call / "terminal-result.json")
                if (
                    metadata["status"] != "completed"
                    or metadata["stage"] != turn["stage"]
                    or metadata["session_id"] != turn["session_id"]
                    or metadata["read_only"] is not True
                    or terminal["status"] != "completed"
                    or terminal["session_id"] != turn["session_id"]
                ):
                    raise PlanningCheckpointError("native public call record identity/status changed")
                phase = "synthesis" if turn["stage"].endswith("-synthesis") else "investigation"
                if turn["session_id"] != receipt[phase + "_session_id"]:
                    raise PlanningCheckpointError("native public call has another stage's session")
                if phase == "synthesis" and metadata["tool_policy"] != "none":
                    raise PlanningCheckpointError("native public synthesis was not tool-free")
                observed.add(phase)
                # Small completed records only. Never hash/read events, state,
                # native config snapshots or provider files to create this link.
                for name in ("metadata.json", "terminal-result.json"):
                    target = call / name
                    refs.append({"path": str(target), "sha256": hashlib.sha256(owned_file(root, target)).hexdigest()})
            if observed != {"investigation", "synthesis"}:
                raise PlanningCheckpointError("native public stage lacks both phases")
        matches.append({"native_root": str(root), "references": refs, "sessions": sorted(sessions)})
    if len(matches) != 1:
        raise PlanningCheckpointError("native reviewed criterion origin is absent or ambiguous")
    return matches[0]


_PUBLIC_PENDING_STAGE = {
    "generation": "public-verification-ac1",
    "review": "public-verification-review-ac1",
}
_PUBLIC_STAGE_PHASE = {stage: phase for phase, stage in _PUBLIC_PENDING_STAGE.items()}
_PUBLIC_STAGE_RECEIPT_SCHEMA = "jiuwenswarm/public-verification-stage/v1"
_PUBLIC_UNAVAILABLE_SCHEMA = "long-horizon/public-criterion-unavailable/v1"
_PUBLIC_UNAVAILABLE_TEXT_LIMIT = 6000
# Typed supplement decisions that leave no further public file to read for the
# same frozen input. A spent opportunity is read from the stage receipt
# instead; every other skipped or interrupted opportunity stays retryable.
_PUBLIC_CLOSED_SUPPLEMENT_DECISIONS = frozenset({"no_candidate", "ambiguous_candidate"})


@dataclass(frozen=True)
class _DeferredPublicCriterion:
    """One typed sibling-gated unavailable kept for a single late replay."""

    criterion: Any
    child: Any
    phase: str
    error: BaseException
    epoch: int


class NativeStageRunner:
    """Delegate real calls to native; reuse only exact completed typed stages."""

    def __init__(
        self,
        *,
        runner,
        checkpoint,
        context,
        types,
        verification,
        store_type,
        validate_pair,
        stopped,
        exhausted,
        abort,
        snapshot_identity,
        expected_worker_identity,
        public_runner_factory=None,
        public_concurrency: int = 1,
        register_calls=None,
    ):
        self.runner, self.checkpoint, self.context = runner, checkpoint, context
        self.types, self.verification, self.store_type = types, verification, store_type
        self.integrity_error = importlib.import_module(types.__package__ + ".budget").SideCallIntegrityError
        self.validate_pair, self.stopped, self.exhausted = validate_pair, stopped, exhausted
        self.abort, self.snapshot_identity = abort, snapshot_identity
        self.clock = getattr(context, "clock", time.time)
        self.expected_worker_identity = expected_worker_identity
        self.public_runner_factory = public_runner_factory
        self.public_concurrency = max(1, int(public_concurrency))
        self.public_review_started = False
        self.public_review_completed: set[str] = set()
        self._public_lane_runners: list[Any] = []
        # Supplement decisions read back from durable unavailable-criterion
        # records. No live child owns them after a resume.
        self._public_stored_decisions: dict[tuple[str, str], str] = {}
        self._public_review_depth = 0
        self.public_review_progress_validated = False
        self.public_review_baseline: set[str] | None = None
        self.review_window = None
        self.review_ceiling: float | None = None
        self.public_calls = None
        self._review_restore = None
        self.register_calls = register_calls
        self.goal = None
        from ..planning_calls import PlanningCalls

        # Pre-public planning stages always use the original soft bound. The
        # strict-review calls temporarily select a separate, explicitly
        # authorised manager below.
        self.calls = PlanningCalls(context.session_dir, checkpoint.binding, context.deadline)

    def configure_review(self, window: Any, *, runner_factory: Any = None) -> Callable[[], None] | None:
        """Select the one strict-review window and its widened nested manager.

        Called only after the controller proves the narrow hosted eligibility.
        The same in-flight review task owns this window; no second timer source
        is installed. The returned restore callable puts back the pre-review
        factory, bound and manager after that invocation has been joined.
        """
        # This invocation measures progress from its own entry; a validated
        # criterion from an earlier review can never widen this retry bound.
        self.public_review_progress_validated = False
        self.public_review_baseline = None
        if window is None or float(window.ceiling) <= float(window.soft_deadline):
            return None
        from ..planning_calls import PlanningCalls

        manager = PlanningCalls(self.context.session_dir, self.checkpoint.binding, float(window.ceiling))
        previous = (
            self.review_window,
            self.review_ceiling,
            self.public_calls,
            self.public_runner_factory,
        )
        cleanup = None
        self.review_window = window
        self.review_ceiling = float(window.ceiling)
        self.public_calls = manager
        if runner_factory is not None and self.public_runner_factory is not None:
            self.public_runner_factory = runner_factory

        def restore() -> None:
            # A later configure owns the runner; only the current scope may
            # rewrite it. This keeps direct/repeated invocation from restoring
            # an older manager over the live one.
            if getattr(self, "_review_restore", None) is not restore:
                return
            self._review_restore = None
            # Progress belongs to this invocation only; a later retry must not
            # inherit its baseline or ceiling unlock.
            self.public_review_progress_validated = False
            self.public_review_baseline = None
            (
                self.review_window,
                self.review_ceiling,
                self.public_calls,
                self.public_runner_factory,
            ) = previous
            if callable(cleanup):
                cleanup()

        self._review_restore = restore
        if callable(self.register_calls):
            cleanup = self.register_calls(
                self.context.session_dir,
                self.checkpoint.binding,
                manager,
                f"public-review:{manager.deadline}",
            )
        return restore

    def restore_review(self) -> None:
        """Restore the pre-review scope once, after the invocation is joined."""
        restore = getattr(self, "_review_restore", None)
        if callable(restore):
            restore()
        else:
            # A direct invocation has no configured manager, but its progress
            # scope still ends here.
            self.public_review_progress_validated = False
            self.public_review_baseline = None

    @property
    def public_supplement_metrics(self) -> dict[str, int]:
        """Aggregate the real child-lane counters, never the parent facade.

        Concurrent criteria each own a fresh native model. The parent runner is
        not where supplementary calls happen, so summing ``self.runner`` alone
        reports zero. The serial path reuses ``self.runner`` and is counted
        once. Values remain nonnegative bounded integers at this boundary.
        """
        runners: list[Any] = []
        seen: set[int] = set()
        for candidate in (self.runner, *self._public_lane_runners):
            if id(candidate) in seen:
                continue
            seen.add(id(candidate))
            runners.append(candidate)
        attempts = 0
        new_files = 0
        for runner in runners:
            metrics = getattr(runner, "public_supplement_metrics", None)
            if not isinstance(metrics, dict):
                continue
            value = metrics.get("attempts")
            if type(value) is int and 0 <= value <= 100_000:
                attempts += value
            value = metrics.get("new_files")
            if type(value) is int and 0 <= value <= 100_000:
                new_files += value
        return {"attempts": min(attempts, 100_000), "new_files": min(new_files, 100_000)}

    def public_supplement_decision(self, criterion_id: str, phase: str) -> str | None:
        """Return only the selected criterion/phase child decision.

        Decisions are owned by the child model that actually evaluated the
        supplement opportunity. The parent facade is consulted only because the
        serial path shares it. Several distinct live answers are ambiguous and
        therefore omitted rather than mixed. A criterion restored from its
        durable unavailable record has no live child; its recorded decision is
        returned only when no live answer exists.
        """
        if type(criterion_id) is not str or type(phase) is not str:
            return None
        values: set[str] = set()
        seen: set[int] = set()
        for candidate in (self.runner, *self._public_lane_runners):
            if id(candidate) in seen:
                continue
            seen.add(id(candidate))
            probe = getattr(candidate, "public_supplement_decision", None)
            if not callable(probe):
                continue
            try:
                value = probe(criterion_id, phase)
            except Exception:  # Diagnostic only: never change the invocation outcome.
                continue
            if type(value) is str and value in PUBLIC_SUPPLEMENT_DECISIONS:
                values.add(value)
        if len(values) == 1:
            return next(iter(values))
        if values:
            return "unknown"
        stored = getattr(self, "_public_stored_decisions", {}).get((criterion_id, phase))
        return stored if type(stored) is str and stored in PUBLIC_SUPPLEMENT_DECISIONS else None

    def public_identity(self, prompt, criterion):
        # Exact public augmentation in the pinned native model. Binding also
        # includes that model's bytes, so upstream changes require a new key.
        if self.runner.runtime_evidence:
            prompt += (
                "\n\nVerified public runtime capabilities supplied by the launcher (executable files and SHA-256 "
                "checked in this runtime):\n"
                + self.runner.runtime_evidence
                + "\nThese commands exist outside the frozen Git source. Do not search the repository to decide "
                "whether they exist. Use them only for an explicitly requested capability; they do not add "
                "acceptance criteria or reveal private grading tests. Generate the actual observable assertions."
            )
        heads = [root.git_head for root in self.context.snapshot.roots if root.is_primary and root.git_head]
        if heads:
            prompt += "\n\nFrozen primary Git baseline commit (identity evidence): " + ", ".join(heads)
        # Older external SDKs omit this field from their native prompt.
        prompt += getattr(self.runner, "public_check_repository_context", "")
        identity = {
            "snapshot_manifest_hash": self.context.snapshot.manifest_hash,
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "worker_identity": self.expected_worker_identity,
            "source_workflow_revision": "0561cf0fa584fd56fdcd98c90cca6a5bc1890d95",
            "acceptance_criteria": [criterion.model_dump(mode="json")],
        }
        instructions_digest = getattr(self.runner, "public_check_instructions_sha256", None)
        if instructions_digest is not None:
            identity["public_check_instructions_sha256"] = instructions_digest
        return identity

    @property
    def active_deadline(self) -> float | None:
        """The admitted maximum for the stage currently executing."""
        if self._public_review_depth and self.review_ceiling is not None:
            return self.review_ceiling
        return self.context.deadline

    @property
    def transport_retry_deadline(self) -> float | None:
        """The bound for scheduling the one public transport retry.

        The original soft admission remains authoritative until the watchdog
        validates a criterion that is strictly new to this invocation. Reading
        criteria already durable on entry does not authorize the review ceiling.
        """
        active = self.active_deadline
        if active is None or self.public_review_progress_validated:
            return active
        original = self.context.deadline
        if original is None:
            return active
        return min(float(active), float(original))

    def guard(self) -> None:
        # A concurrent budget stop/cancel must never hide a frozen-view mutation.
        if view_identity(self.context.snapshot) != self.snapshot_identity:
            raise PlanningCheckpointError("planning checkpoint frozen source changed")
        if self.abort.is_set():
            raise self.stopped("planning checkpoint invocation stopped")
        deadline = self.active_deadline
        if deadline is None or self.clock() >= deadline:
            raise self.exhausted("planning checkpoint has no remaining admitted time")

    async def frozen_base_evidence(self, requirement: str) -> str:
        """Reuse exact public stage input under the existing Work/S0/config binding."""
        self.guard()
        key = "input:base-evidence:" + hashlib.sha256(requirement.encode()).hexdigest()
        row = self.checkpoint.read(key)
        if row is None:
            module = importlib.import_module(self.types.__package__ + ".evidence")
            packet = await asyncio.to_thread(module.collect_base_evidence, self.context.snapshot, requirement)
            self.guard()
            row = {
                "schema": "long-horizon/frozen-base-evidence/v1",
                "packet": packet,
                "packet_sha256": hashlib.sha256(packet.encode()).hexdigest(),
                "requirement_sha256": hashlib.sha256(requirement.encode()).hexdigest(),
                "snapshot_manifest_hash": self.context.snapshot.manifest_hash,
            }
            self._validate_base_evidence(row, requirement)
            self.checkpoint.save(key, row)
        self._validate_base_evidence(row, requirement)
        self.guard()
        return row["packet"]

    def _validate_base_evidence(self, row, requirement):
        if (
            not isinstance(row, dict)
            or row.get("schema") != "long-horizon/frozen-base-evidence/v1"
            or not isinstance(row.get("packet"), str)
            or not 0 < len(row["packet"]) <= scaled(8000)
            or row.get("packet_sha256") != hashlib.sha256(row["packet"].encode()).hexdigest()
            or row.get("requirement_sha256") != hashlib.sha256(requirement.encode()).hexdigest()
            or row.get("snapshot_manifest_hash") != self.context.snapshot.manifest_hash
        ):
            raise PlanningCheckpointError("frozen base-evidence input mismatch")

    async def cached(
        self, stage, inputs, kind, invoke, validate, *, origin=None, origin_root=None, invalid_is_fatal=False
    ):
        self.guard()
        key = stage + ":" + hashlib.sha256(canonical(inputs)).hexdigest()
        row = self.checkpoint.read(key)
        adapter = TypeAdapter(kind)
        if row is not None:
            try:
                value = adapter.validate_json(canonical(row["value"]), strict=True)
                validate(value)
                if origin is not None:
                    proof = row["origin"]
                    if not Path(proof["native_root"]).is_relative_to(self.context.session_dir):
                        raise PlanningCheckpointError("native criterion origin belongs to another Work")
                    for ref in proof["references"]:
                        raw = owned_file(Path(proof["native_root"]), Path(ref["path"]))
                        if hashlib.sha256(raw).hexdigest() != ref["sha256"]:
                            raise PlanningCheckpointError("reviewed native origin changed after checkpoint")
                    current = origin(value, Path(proof["native_root"]))
                    if current != proof:
                        raise PlanningCheckpointError("reviewed native origin no longer matches")
                self.guard()
                return value, {}
            except PlanningCheckpointError:
                raise
            except (ValueError, TypeError, KeyError, OSError) as exc:
                raise PlanningCheckpointError("invalid completed native planning checkpoint") from exc
        call_stage = f"proposal-{inputs['sample']}" if stage == "proposal" else stage
        manager = self.public_calls if (self._public_review_depth and self.public_calls is not None) else self.calls
        completed_call = await manager.run(call_stage, key, invoke, guard=self.guard)
        value, usage = completed_call.value
        self.guard()
        try:
            value = adapter.validate_python(value, strict=True)
            validate(value)
        except (ValueError, TypeError) as exc:
            if invalid_is_fatal:
                error = NativeArtifactInvalid("native public verification did not pass its own contract")
                mark_public_failure(
                    error, phase="aggregate", stop_class="artifact_invalid",
                    cause="artifact_invalid",
                )
                raise error from exc
            # The service may perform additional sanitation/correction. An
            # invalid raw result must never become a completed checkpoint.
            return value, usage
        proof = (
            origin(value, origin_root() if origin_root is not None else Path(self.runner.output_dir))
            if origin is not None
            else None
        )
        self.checkpoint.save(
            key,
            {"value": adapter.dump_python(value, mode="json", by_alias=True), "original_usage": usage, "origin": proof},
        )
        manager.mark_validated(completed_call.call_id)
        return value, usage

    async def propose(self, prompt: str, *, sample_index: int):
        def valid(result):
            if (
                result.proposal is None
                or result.investigation.status != "completed"
                or result.investigation.coverage_status != "sufficient"
                or result.investigation.validation_errors
                or result.investigation.coverage_errors
            ):
                raise ValueError("proposal is not validated")

        async def invoke():
            value = await self.runner.propose(prompt, sample_index=sample_index)
            return value, {"native_usage": list(value.usage_details)}

        try:
            value, usage = await self.cached(
                "proposal", {"prompt": prompt, "sample": sample_index}, self.types.ProposalModelResult, invoke, valid
            )
        except PlanningCheckpointError as exc:
            # Native proposal fan-out tolerates ordinary model failures. Its
            # integrity exception must cross that boundary without degradation.
            raise self.integrity_error(str(exc)) from exc
        if not usage:
            return replace(value, usage_details=())
        return value

    async def select(self, prompt: str):
        # Service-level selector audits, including correction attempts, remain
        # authoritative. Never cache a merely schema-valid selector response.
        return await self.runner.select(prompt)

    def record_selector_pass(self, **kwargs):
        self.runner.record_selector_pass(**kwargs)

    async def generate_pact_goal_contract(self, prompt: str):
        value, usage = await self.cached(
            "goal",
            prompt,
            self.types.PactGoalContract,
            lambda: self.runner.generate_pact_goal_contract(prompt),
            lambda value: None,
        )
        self.goal = value
        return value, usage

    async def generate_pact_initial_plan(self, prompt: str):
        def valid(value):
            if self.goal is None:
                raise ValueError("goal must precede plan")
            self.validate_pair(self.goal, value)

        try:
            return await self.cached(
                "plan",
                prompt,
                self.types.PactInitialPlan,
                lambda: self.runner.generate_pact_initial_plan(prompt),
                valid,
            )
        except PlanningCheckpointError as exc:
            # The native plan correction loop catches ValueError, including the
            # host contract-error superclass. Corrupt evidence cannot be repaired
            # by generating a different plan under a correction prompt.
            raise self.integrity_error(str(exc)) from exc

    async def public_invoke(self, prompt, criterion, inputs, runner):
        from jiuwenswarm.long_horizon.worker import WorkerExecutionError

        try:
            return await runner.generate_public_verification(prompt, acceptance_criteria=(criterion,))
        except WorkerExecutionError as failure:
            self.guard()
            proof = _public_stream_failure(failure, Path(runner.output_dir))
            self.guard()
            if proof is None:
                raise
            if proof["reason"] == _REPEATED_OUTPUT_REASON:
                failure.public_model_output_stop = PublicModelOutputStop(criterion.id, proof)
                mark_public_failure(
                    failure, phase="aggregate", stop_class="artifact_invalid",
                    cause="receipt_proven_invalid_output",
                )
                raise
            active_deadline = self.active_deadline
            if active_deadline is None:
                raise self.exhausted("planning checkpoint has no remaining admitted time")
            retry_deadline = self.transport_retry_deadline
            if retry_deadline is None:
                raise self.exhausted("planning checkpoint has no remaining admitted time")
            review_deadline = retry_deadline - PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS
            if review_deadline - self.clock() <= 5:
                failure.public_transport_stop = PublicTransportStop(
                    "public_transport_retry_no_time", criterion.id, proof
                )
                mark_public_failure(
                    failure, phase="aggregate", stop_class="unknown",
                    cause="transport_unavailable",
                )
                raise
            # Exactly one extra call, still admitted by the public native API.
            # Its local investigation/synthesis session variables start fresh;
            # the existing runner sequence and all previous output dirs remain.
            parent_usage = getattr(failure, "usage_details", ())  # External native SDK exception boundary.
            if not parent_usage:
                parent_usage = (failure.result.usage,)
            parent_usage = [
                {
                    key: unit[key]
                    for key in _USAGE_KEYS
                    if isinstance(unit, dict) and type(unit.get(key)) is int and unit[key] >= 0
                }
                for unit in parent_usage
            ]
            receipt = {
                "schema": "long-horizon/public-planning-transport-retry/v1",
                "retry_number": 1,
                "status": "intent",
                "original_context_deadline": active_deadline,
                "checkpoint_binding": self.checkpoint.binding,
                "inputs_sha256": hashlib.sha256(canonical(inputs)).hexdigest(),
                "criterion_id": criterion.id,
                "parent": proof,
                "parent_usage": parent_usage,
                "native_session_continuation": False,
                "independent_grade_claimed": False,
            }
            path = Path(runner.output_dir) / ("public-transport-retry-" + uuid4().hex + ".json")
            try:
                with path.open("x") as handle:
                    os.chmod(path, 0o600)
                    json.dump(receipt, handle)
                    handle.flush()
                    os.fsync(handle.fileno())
            except (OSError, ValueError):
                _LOG.warning("public transport retry not started: intent receipt unavailable")
                raise failure
            started = False
            try:
                self.guard()
                await asyncio.sleep(min(5.0, max(0.0, retry_deadline - self.clock())))
                self.guard()
                started = True
                value, usage = await runner.generate_public_verification(prompt, acceptance_criteria=(criterion,))
                known, unknown = known_retry_usage(parent_usage, usage)
                receipt.update(
                    status="completed",
                    retry_usage={k: usage[k] for k in _USAGE_KEYS if type(usage.get(k)) is int},
                    usage_totals=known,
                    usage_unknown_fields=unknown,
                )
                return value, {**known, **({"usage_unknown_fields": unknown} if unknown else {})}
            except BaseException as retry_error:
                receipt.update(status="failed" if started else "not_started")
                if started and isinstance(retry_error, WorkerExecutionError):
                    retry_proof = _public_stream_failure(retry_error, Path(runner.output_dir))
                    if retry_proof is not None and retry_proof["failed_request_id"] != proof["failed_request_id"]:
                        receipt["retry_failure"] = retry_proof
                        if retry_proof["reason"] == _REPEATED_OUTPUT_REASON:
                            retry_error.public_model_output_stop = PublicModelOutputStop(criterion.id, retry_proof)
                            mark_public_failure(
                                retry_error, phase="aggregate", stop_class="artifact_invalid",
                                cause="receipt_proven_invalid_output",
                            )
                        else:
                            retry_error.public_transport_stop = PublicTransportStop(
                                "public_transport_retry_exhausted", criterion.id, proof, retry_proof
                            )
                            mark_public_failure(
                                retry_error, phase="aggregate", stop_class="unknown",
                                cause="transport_unavailable",
                            )
                raise
            finally:
                try:
                    write_json_atomic(path, receipt)
                except (OSError, ValueError):
                    _LOG.warning("public transport retry receipt update failed; inspect retained intent/native records")

    def _public_pending_gate(self, exc: BaseException, child: Any, criterion: Any) -> str | None:
        """Return the exact typed phase for this child attempt, if proven.

        The native model writes the named value only at the one sibling-gated
        supplement branch. It contains no prose and never authorizes a replay by
        itself: the snapshot and the invoked child token must also match here.
        """
        from jiuwenswarm.long_horizon.clarification.model import PublicSupplementGate

        gate = getattr(exc, "public_supplement_gate", None)
        if type(gate) is not PublicSupplementGate:
            return None
        phase = gate.phase
        if type(phase) is not str or phase not in _PUBLIC_PENDING_STAGE:
            return None
        snapshot = self.context.snapshot
        expected = PublicSupplementGate(
            criterion_id=criterion.id,
            phase=phase,
            stage=_PUBLIC_PENDING_STAGE[phase],
            snapshot_id=getattr(snapshot, "snapshot_id", None),
            manifest_hash=getattr(snapshot, "manifest_hash", None),
            child_token=id(child),
        )
        if gate != expected:
            return None
        if (
            getattr(exc, "stage", None) != gate.stage
            or getattr(exc, "public_review_phase", None) != phase
            or getattr(exc, "public_review_stop_class", None) != "evidence_unavailable"
        ):
            return None
        return phase

    def _replay_allowed(self, record: _DeferredPublicCriterion) -> bool:
        """Propagate hard/integrity stops; decline local time/quota shortfalls.

        Exceptions from the original stop check and the durable projection are
        hard/capacity contracts and must propagate. The authoritative original
        stop is checked before any local time refusal so it wins even when the
        public-review margin or the child deadline has also expired. A returned
        stop only means this local replay lacks capacity, so the original typed
        failure stands.
        """
        self.guard()
        admission = getattr(record.child, "side_call_admission", None)
        if admission is None:
            return False
        check = getattr(admission, "raise_if_optional_stopped", None)
        if callable(check):
            check(_PUBLIC_PENDING_STAGE[record.phase])
        active_deadline = self.active_deadline
        if active_deadline is None or active_deadline - self.clock() <= PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS:
            return False
        deadline = getattr(record.child, "_deadline", None)
        if (
            isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or deadline <= time.monotonic()
        ):
            return False
        if getattr(admission, "supports_following_optional_projection", False) is not True:
            return False
        project = getattr(admission, "optional_pair_stop", None)
        if not callable(project):
            return False
        generation = (_PUBLIC_PENDING_STAGE["generation"] + "-investigation",
                      _PUBLIC_PENDING_STAGE["generation"] + "-synthesis")
        review = (_PUBLIC_PENDING_STAGE["review"] + "-investigation",
                  _PUBLIC_PENDING_STAGE["review"] + "-synthesis")
        supplement = generation if record.phase == "generation" else review
        stages = (
            (*generation, *supplement, *review)
            if record.phase == "generation"
            else (*generation, *review, *supplement)
        )
        return project(stages[0], stages[1], following_stages=stages[2:]) is None

    @classmethod
    def _public_unavailable_key(cls, inputs: dict) -> str:
        return "public-criterion-unavailable:" + hashlib.sha256(canonical(inputs)).hexdigest()

    def _unavailable_stage_receipt(self, root: Path, stage: str, status: str) -> tuple[dict, dict]:
        """Read the newest receipt a native root holds for ``stage`` and bind it.

        A criterion's own native runner writes one receipt per stage call and
        numbers it with its native sequence, so the newest one belongs to the
        call that reported the result (an earlier one can only come from a
        failed transport attempt in the same root). Returns the receipt and
        its ``{path, sha256}`` reference. The receipt must carry the expected
        status and name the frozen snapshot of this invocation.
        """
        prefix, suffix = "public-stage-" + stage + "-", ".json"
        numbered = []
        for path in root.iterdir():
            sequence = path.name[len(prefix):-len(suffix)]
            if path.name.startswith(prefix) and path.name.endswith(suffix) and sequence.isascii() and sequence.isdigit():
                numbered.append((int(sequence), path))
        numbered.sort(key=lambda item: item[0])
        if not numbered or (len(numbered) > 1 and numbered[-1][0] == numbered[-2][0]):
            raise PlanningCheckpointError("native public stage receipt is absent or ambiguous")
        newest = numbered[-1][1]
        raw = owned_file(root, newest)
        receipt = json.loads(raw)
        snapshot = self.context.snapshot
        if (
            not isinstance(receipt, dict)
            or receipt.get("schema") != _PUBLIC_STAGE_RECEIPT_SCHEMA
            or receipt.get("stage") != stage
            or receipt.get("status") != status
            or receipt.get("synthesis_tool_policy") != "none"
            or receipt.get("snapshot_id") != getattr(snapshot, "snapshot_id", None)
            or receipt.get("snapshot_manifest_hash") != getattr(snapshot, "manifest_hash", None)
        ):
            raise PlanningCheckpointError("native public stage receipt does not bind this unavailable result")
        return receipt, {"path": str(newest), "sha256": hashlib.sha256(raw).hexdigest()}

    def _local_unavailable(self, exc: BaseException, child: Any, criterion: Any, prompt: str) -> dict | None:
        """Prove that one criterion's own review found no public check to write.

        Only typed machine data is read: the native failure type with its
        stamped stage, phase and stop class, the child's native root inside
        this Work, the one criterion identity that root served, and the stage
        receipt that recorded ``unavailable`` for the frozen snapshot. Model
        prose is carried as the original reason and never interpreted. ``None``
        leaves the failure on its original path.
        """
        from jiuwenswarm.long_horizon.clarification.model import PublicEvidenceUnavailable

        if not isinstance(exc, PublicEvidenceUnavailable):
            return None
        stage = getattr(exc, "stage", None)
        phase = _PUBLIC_STAGE_PHASE.get(stage) if type(stage) is str else None
        reason = getattr(exc, "reason", None)
        if (
            phase is None
            or type(reason) is not str
            or getattr(exc, "public_review_phase", None) != phase
            or getattr(exc, "public_review_stop_class", None) != "evidence_unavailable"
        ):
            return None
        try:
            root = Path(child.output_dir).absolute()
            if not root.is_relative_to(Path(self.context.session_dir).absolute()):
                return None
            # A lane child serves exactly one criterion. Its native store names
            # that criterion's exact public input and runtime identity.
            store = root / "public-verification-checkpoints"
            identity = hashlib.sha256(canonical(self.public_identity(prompt, criterion))).hexdigest()
            if store.is_symlink() or sorted(item.name for item in store.iterdir()) != [identity]:
                return None
            references = []
            if phase == "review":
                _, reference = self._unavailable_stage_receipt(
                    root, _PUBLIC_PENDING_STAGE["generation"], "completed"
                )
                references.append(reference)
            receipt, reference = self._unavailable_stage_receipt(root, stage, "unavailable")
            references.append(reference)
            used = receipt.get("supplement_used")
            attempts = receipt.get("supplement_attempts")
            new_files = receipt.get("supplement_new_files")
            if type(used) is not bool or any(type(value) is not int or value < 0 for value in (attempts, new_files)):
                return None
            probe = getattr(child, "public_supplement_decision", None)
            decision = probe(criterion.id, phase) if callable(probe) else None
            if type(decision) is not str or decision not in PUBLIC_SUPPLEMENT_DECISIONS:
                decision = None
        except (OSError, ValueError, TypeError, KeyError, AttributeError, PlanningCheckpointError):
            return None
        return {
            "phase": phase,
            "stage": stage,
            "reason": reason[:_PUBLIC_UNAVAILABLE_TEXT_LIMIT],
            "message": str(exc)[:_PUBLIC_UNAVAILABLE_TEXT_LIMIT],
            "supplement_decision": decision,
            "supplement_attempts": attempts,
            "supplement_new_files": new_files,
            # The one opportunity is spent, or the frozen discovery set offers
            # no admissible target: asking again with the same input cannot
            # read anything new.
            "closed": used or decision in _PUBLIC_CLOSED_SUPPLEMENT_DECISIONS,
            "origin": {"native_root": str(root), "references": references},
        }

    def _save_unavailable(self, inputs: dict, criterion: Any, index: int, proof: dict) -> None:
        """Keep the original requirement and reason of a closed evidence gap.

        The row lives in this Work's planning checkpoint, so it is bound to the
        same Work, frozen source, configuration and implementation as a
        reviewed criterion, and to the exact public input of this criterion.
        """
        snapshot = self.context.snapshot
        self.checkpoint.save(
            self._public_unavailable_key(inputs),
            {
                "schema": _PUBLIC_UNAVAILABLE_SCHEMA,
                "criterion": criterion.model_dump(mode="json"),
                "criterion_index": index,
                "phase": proof["phase"],
                "stage": proof["stage"],
                "stop_class": "evidence_unavailable",
                "reason": proof["reason"],
                "message": proof["message"],
                "supplement_decision": proof["supplement_decision"],
                "supplement_attempts": proof["supplement_attempts"],
                "supplement_new_files": proof["supplement_new_files"],
                "snapshot_id": getattr(snapshot, "snapshot_id", None),
                "snapshot_manifest_hash": getattr(snapshot, "manifest_hash", None),
                "origin": proof["origin"],
            },
        )

    def _stored_unavailable(self, inputs: dict, criterion: Any, index: int) -> dict | None:
        """Read and prove a durable unavailable-criterion record, if one exists.

        A record that no longer binds this criterion, this snapshot or its
        native receipts is corrupt own-Work evidence and fails closed, exactly
        like a reviewed criterion checkpoint.
        """
        row = self.checkpoint.read(self._public_unavailable_key(inputs))
        if row is None:
            return None
        snapshot = self.context.snapshot
        try:
            if not isinstance(row, dict) or row.get("schema") != _PUBLIC_UNAVAILABLE_SCHEMA:
                raise PlanningCheckpointError("invalid unavailable public criterion record")
            phase, stage = row["phase"], row["stage"]
            decision = row["supplement_decision"]
            if (
                row["criterion"] != criterion.model_dump(mode="json")
                or row["criterion_index"] != index
                or type(phase) is not str
                or _PUBLIC_PENDING_STAGE.get(phase) != stage
                or row["stop_class"] != "evidence_unavailable"
                or type(row["reason"]) is not str
                or type(row["message"]) is not str
                or not (decision is None or (type(decision) is str and decision in PUBLIC_SUPPLEMENT_DECISIONS))
                or any(
                    type(row[name]) is not int or row[name] < 0
                    for name in ("supplement_attempts", "supplement_new_files")
                )
                or row["snapshot_id"] != getattr(snapshot, "snapshot_id", None)
                or row["snapshot_manifest_hash"] != getattr(snapshot, "manifest_hash", None)
            ):
                raise PlanningCheckpointError("unavailable public criterion record does not bind this input")
            origin = row["origin"]
            native_root, references = origin["native_root"], origin["references"]
            if not isinstance(native_root, str) or not native_root or not isinstance(references, list):
                raise PlanningCheckpointError("invalid unavailable public criterion origin")
            root = Path(native_root)
            if not root.is_relative_to(self.context.session_dir):
                raise PlanningCheckpointError("unavailable public criterion origin belongs to another Work")
            expected = (
                [(_PUBLIC_PENDING_STAGE["generation"], "completed"), (stage, "unavailable")]
                if phase == "review"
                else [(stage, "unavailable")]
            )
            if len(references) != len(expected):
                raise PlanningCheckpointError("invalid unavailable public criterion origin")
            for reference, (receipt_stage, status) in zip(references, expected):
                _, current = self._unavailable_stage_receipt(root, receipt_stage, status)
                if reference != current:
                    raise PlanningCheckpointError("unavailable public criterion origin changed after checkpoint")
            return row
        except PlanningCheckpointError:
            raise
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise PlanningCheckpointError("invalid unavailable public criterion record") from exc

    def _restored_unavailable(self, row: dict, criterion: Any) -> BaseException:
        """Rebuild the original typed failure of a stored unavailable criterion."""
        from jiuwenswarm.long_horizon.clarification.model import PublicEvidenceUnavailable

        error = PublicEvidenceUnavailable(row["message"], stage=row["stage"], reason=row["reason"])
        error.public_review_phase = row["phase"]
        error.public_review_stop_class = "evidence_unavailable"
        if row["supplement_decision"] is not None:
            self._public_stored_decisions[(criterion.id, row["phase"])] = row["supplement_decision"]
        return error

    def unavailable_public_criteria(self, prompt: str, acceptance_criteria: tuple) -> tuple[dict, ...]:
        """Original criteria whose review found no public check, with their reason.

        Read-only and durable: a later invocation of the same Work reads back
        each original requirement and the reason its own review gave, without
        a native call. A criterion with a reviewed checkpoint is never listed.
        """
        full = [criterion.model_dump(mode="json") for criterion in acceptance_criteria]
        rows = []
        for index, criterion in enumerate(acceptance_criteria, 1):
            inputs = self._public_inputs(prompt, full, full[index - 1])
            if self.checkpoint.has(self._public_key(inputs)):
                continue
            row = self._stored_unavailable(inputs, criterion, index)
            if row is None:
                continue
            rows.append(
                {
                    "criterion_index": index,
                    "criterion_id": criterion.id,
                    "criterion": row["criterion"],
                    "phase": row["phase"],
                    "stop_class": row["stop_class"],
                    "reason": row["reason"],
                    "supplement_decision": row["supplement_decision"],
                    "supplement_attempts": row["supplement_attempts"],
                    "supplement_new_files": row["supplement_new_files"],
                }
            )
        return tuple(rows)

    @staticmethod
    def _local_execution_failure(exc: BaseException, child: Any) -> bool:
        """Whether ``exc`` is one native call of this criterion's own runner that failed to execute.

        Only a genuine native execution failure whose evidence directory lies
        in the criterion's own native root qualifies. A timeout, an exhausted
        budget, a configuration or protocol failure, a stop, an integrity or
        storage failure and anything wrapped together with another failure
        concern the whole review and still end it.
        """
        from jiuwenswarm.long_horizon.worker import (
            WorkerBudgetExhaustedError,
            WorkerExecutionError,
            WorkerTimeoutError,
        )

        leaves = list(_leaf_exceptions(exc))
        if len(leaves) != 1:
            return False
        (leaf,) = leaves
        if not isinstance(leaf, WorkerExecutionError) or isinstance(
            leaf, (WorkerTimeoutError, WorkerBudgetExhaustedError)
        ):
            return False
        evidence, root = getattr(leaf, "output_dir", None), getattr(child, "output_dir", None)
        if evidence is None or root is None:
            return False
        try:
            return Path(evidence).absolute().is_relative_to(Path(root).absolute())
        except (TypeError, ValueError):
            return False

    def _public_failure_priority(self, exc: BaseException) -> int | None:
        """Select a stable original failure; never expose a TaskGroup wrapper."""
        if isinstance(exc, asyncio.CancelledError):
            return None
        if not isinstance(exc, Exception):
            return 0
        if not isinstance(exc, NativeArtifactInvalid) and isinstance(
            exc,
            (
                PlanningCheckpointError,
                SideCallIntegrityError,
                NonDegradableIntegrityError,
                self.integrity_error,
            ),
        ):
            return 1
        if isinstance(exc, self.stopped):
            return 2
        if isinstance(exc, NativeArtifactInvalid):
            return 3
        return 4

    def _selected_public_failure(self, failures: dict[int, BaseException]) -> BaseException | None:
        candidates = []
        for index in sorted(failures):
            for exc in _leaf_exceptions(failures[index]):
                priority = self._public_failure_priority(exc)
                if priority is not None:
                    candidates.append((priority, index, exc))
        if not candidates:
            return None
        priority, selected_index, selected = min(candidates, key=lambda row: (row[0], row[1]))
        # The native layer knows a singleton's synthetic ``ac1`` only. The outer
        # scheduler stamps the original 1-based criterion index here, on the
        # selected leaf, so cached/TaskGroup rewrapping cannot lose it.
        mark_public_failure(
            selected,
            phase=getattr(selected, "public_review_phase", "unknown"),
            stop_class=getattr(selected, "public_review_stop_class", "unknown"),
            criterion_index=selected_index,
        )
        # Downstream receipt enrichment happens on the same selected leaf only.
        # A matching native machine receipt proves the output invalid even when
        # the legacy stop class stayed ``unknown``; the legacy tuple above is
        # never rewritten. A known conflicting cause wins inside the helper.
        model_output_stop = getattr(selected, "public_model_output_stop", None)
        if isinstance(model_output_stop, PublicModelOutputStop):
            proof = model_output_stop.failure
            if isinstance(proof, dict) and proof.get("reason") == _REPEATED_OUTPUT_REASON:
                mark_public_failure(
                    selected,
                    phase=getattr(selected, "public_review_phase", "unknown"),
                    stop_class=getattr(selected, "public_review_stop_class", "unknown"),
                    cause="receipt_proven_invalid_output",
                )
        if isinstance(selected, NativeArtifactInvalid):
            mark_public_failure(
                selected,
                phase=getattr(selected, "public_review_phase", "unknown"),
                stop_class=getattr(selected, "public_review_stop_class", "unknown"),
                cause="artifact_invalid",
            )
        for _, index, exc in candidates:
            if exc is selected:
                continue
            selected.add_note(f"public criterion chain {index} also failed: {type(exc).__name__}: {str(exc)[:1000]}")
        return selected

    def _validate_public_separation(self, proofs: list[dict | None]) -> None:
        """Reject a shared native root/store or any cross-criterion receipt path."""
        roots: dict[str, int] = {}
        sessions: dict[str, int] = {}
        references: dict[str, int] = {}
        for index, proof in enumerate(proofs, 1):
            if not isinstance(proof, dict):
                raise PlanningCheckpointError("public criterion provenance is missing")
            root = proof.get("native_root")
            if not isinstance(root, str) or not root:
                raise PlanningCheckpointError("public criterion native root is missing")
            if root in roots:
                raise PlanningCheckpointError("public criteria share a native criterion store")
            roots[root] = index
            for session in proof.get("sessions", ()):
                if not isinstance(session, str) or not session:
                    raise PlanningCheckpointError("public criterion session is invalid")
                if session in sessions and sessions[session] != index:
                    raise PlanningCheckpointError("public criteria share a native session")
                sessions[session] = index
            for reference in proof.get("references", ()):
                path = reference.get("path") if isinstance(reference, dict) else None
                if not isinstance(path, str) or not path:
                    raise PlanningCheckpointError("public criterion receipt path is invalid")
                if path in references and references[path] != index:
                    raise PlanningCheckpointError("public criteria share a native receipt path")
                references[path] = index

    @staticmethod
    def _public_inputs(prompt: str, full: list[dict], criterion: dict) -> dict:
        return {"prompt": prompt, "ordered_criteria": full, "criterion": criterion}

    @classmethod
    def _public_key(cls, inputs: dict) -> str:
        return "public-criterion:" + hashlib.sha256(canonical(inputs)).hexdigest()

    def _validated_public_checkpoint(self, prompt: str, full: list[dict], criterion: Any) -> bool:
        """Prove one persisted criterion checkpoint and every origin reference.

        This is the exact public-source-binding check used by the progress
        watchdog. A checkpoint envelope or an in-memory completion set is never
        sufficient: the typed value, its native receipt, all referenced artifacts
        and the recomputed public identity must still match.
        """
        return self._validated_public_value(prompt, full, criterion) is not None

    def reviewed_public_checks(self, prompt: str, acceptance_criteria: tuple) -> tuple[dict, ...]:
        """Reviewed checks of every criterion whose checkpoint still proves itself.

        The ids are the ones a completed review publishes (``ac<ordinal>-check<n>``),
        so a later complete review names the same definitions. A criterion without
        a checkpoint for this exact input contributes nothing: no check is
        generated, repaired or inferred here, and no native call is made. A
        checkpoint that no longer proves itself raises, as it does for the review.
        """
        full = [criterion.model_dump(mode="json") for criterion in acceptance_criteria]
        checks: list[dict] = []
        for index, criterion in enumerate(acceptance_criteria, 1):
            value = self._validated_public_value(prompt, full, criterion)
            if value is None:
                continue
            for number, check in enumerate(value.checks, 1):
                checks.append(
                    {
                        "id": f"ac{index}-check{number}",
                        "command": check.command,
                        "criterion_index": index,
                        "criterion_id": criterion.id,
                        # The wording this check was reviewed against. The Core
                        # contract of a suite Work carries one synthesized
                        # criterion, so the obligation a controller may hold a
                        # method to is only here.
                        "criterion_text": criterion.text,
                    }
                )
        return tuple(checks)

    def _validated_public_value(self, prompt: str, full: list[dict], criterion: Any) -> Any | None:
        """Return the proven typed value of one criterion checkpoint, if one exists."""
        key = self._public_key(self._public_inputs(prompt, full, criterion.model_dump(mode="json")))
        row = self.checkpoint.read(key)
        if row is None:
            return None
        try:
            if not isinstance(row, dict) or "value" not in row or "origin" not in row:
                raise PlanningCheckpointError("invalid completed native public checkpoint")
            adapter = TypeAdapter(self.verification)
            value = adapter.validate_json(canonical(row["value"]), strict=True)
            value.validate_coverage({criterion.id})
            value.validate_generated_commands()
            proof = row["origin"]
            if not isinstance(proof, dict):
                raise PlanningCheckpointError("invalid completed native public origin")
            native_root = proof.get("native_root")
            references = proof.get("references")
            if not isinstance(native_root, str) or not native_root or not isinstance(references, list):
                raise PlanningCheckpointError("invalid completed native public origin")
            root = Path(native_root)
            if not root.is_relative_to(self.context.session_dir):
                raise PlanningCheckpointError("native criterion origin belongs to another Work")
            for reference in references:
                if not isinstance(reference, dict):
                    raise PlanningCheckpointError("invalid completed native public reference")
                path, digest = reference.get("path"), reference.get("sha256")
                if not isinstance(path, str) or not isinstance(digest, str):
                    raise PlanningCheckpointError("invalid completed native public reference")
                raw = owned_file(root, Path(path))
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise PlanningCheckpointError("reviewed native origin changed after checkpoint")
            current = reviewed_origin(
                root, criterion, value, self.store_type, self.public_identity(prompt, criterion)
            )
            if current != proof:
                raise PlanningCheckpointError("reviewed native origin no longer matches")
            return value
        except PlanningCheckpointError:
            raise
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise PlanningCheckpointError("invalid completed native planning checkpoint") from exc

    def public_review_progress(
        self, prompt: str, acceptance_criteria: tuple, *, validated: bool = False
    ) -> tuple[str, ...]:
        """Durable completed-criterion ids, independent of a previous task run.

        ``validated`` is used by the progress watchdog: it proves the persisted
        checkpoint value and every public origin reference before counting it as
        strict progress. The first validated probe is this invocation's
        baseline; only a criterion that becomes durable after it may widen the
        transport retry. Ordinary diagnostics keep the cheap presence hint; the
        normal reader still fails closed when a record is actually consumed.
        """
        full = [criterion.model_dump(mode="json") for criterion in acceptance_criteria]
        completed = []
        for criterion in acceptance_criteria:
            if validated:
                if self._validated_public_checkpoint(prompt, full, criterion):
                    completed.append(criterion.id)
                continue
            key = self._public_key(self._public_inputs(prompt, full, criterion.model_dump(mode="json")))
            # A live completion can exist in memory before (or without) the
            # durable ``has`` hint becoming visible. This cheap path is only a
            # diagnostic/entered-stage signal; the normal reader still validates
            # the persisted record before consuming it.
            present = criterion.id in self.public_review_completed
            if not present:
                try:
                    present = self.checkpoint.has(key)
                except PlanningCheckpointError:
                    # Presence is only a classification hint. The normal reader
                    # still fails closed if this record is actually consumed.
                    present = False
            if present:
                completed.append(criterion.id)
        if validated:
            self._note_validated_progress(completed)
        return tuple(completed)

    def _note_validated_progress(self, completed: list[str]) -> None:
        """Unlock the review ceiling only for a criterion new to this scope.

        The first validated probe records what was already durable on entry.
        Reading those cached criteria is not progress; a later criterion must
        strictly extend the baseline.
        """
        baseline = getattr(self, "public_review_baseline", None)
        if baseline is None:
            self.public_review_baseline = set(completed)
            # A new baseline cannot inherit an earlier invocation's unlock.
            self.public_review_progress_validated = False
            return
        if not set(completed).issubset(baseline):
            self.public_review_progress_validated = True

    def _public_group_failure(
        self, exc: BaseException, failures: dict[int, BaseException], *, cancelling: bool
    ) -> BaseException:
        """Choose one stable failure; external cancellation outranks ordinary siblings."""
        selected = self._selected_public_failure(failures)
        if selected is not None:
            if cancelling and self._public_failure_priority(selected) != 1:
                # A genuine integrity failure still wins and fails closed.
                return asyncio.CancelledError()
            return selected
        if cancelling or isinstance(exc, asyncio.CancelledError):
            return asyncio.CancelledError()
        leaves = [item for item in _leaf_exceptions(exc) if not isinstance(item, asyncio.CancelledError)]
        return leaves[0] if leaves else asyncio.CancelledError()

    async def generate_public_verification(self, prompt: str, *, acceptance_criteria: tuple):
        """Run the review under the admitted maximum; the caller owns the soft boundary."""
        self._public_review_depth += 1
        try:
            return await self._generate_public_verification(prompt, acceptance_criteria=acceptance_criteria)
        finally:
            self._public_review_depth -= 1
            # The scoped factory/deadline/manager end with the outermost
            # invocation. Completion evidence stays on the runner so a later
            # diagnostic still sees the real, persisted progress.
            if self._public_review_depth == 0:
                self.restore_review()

    async def _generate_public_verification(self, prompt: str, *, acceptance_criteria: tuple):
        criteria = tuple(acceptance_criteria)
        if not criteria or len({c.id for c in criteria}) != len(criteria):
            raise ValueError("nonempty unique full criteria required")
        self.public_review_started = True
        full = [c.model_dump(mode="json") for c in criteria]
        count = len(criteria)
        results: list[Any] = [None] * count
        proofs: list[dict | None] = [None] * count
        usages: list[dict] = [{}] * count
        failures: dict[int, BaseException] = {}
        roots: dict[str, int] = {}
        order = iter(range(1, count + 1))
        # Fresh per-call completion evidence, never the aggregate runner set.
        # A criterion joins this set only after its validated reviewed
        # checkpoint is returned (cache hits included).
        finished: set[str] = set()
        guard_required = _optional_guard_required(getattr(self.context, "admission", None))
        guard_bindings: dict[int, tuple[Any, Any]] = {}

        def bind_child_guard(child: Any, guard: Any) -> None:
            method = getattr(child, "bind_optional_supplement_guard", None)
            if not callable(method):
                return
            key = id(child)
            if key not in guard_bindings:
                guard_bindings[key] = (child, getattr(child, "_optional_supplement_guard", None))
            method(guard)

        deferrals: dict[int, _DeferredPublicCriterion] = {}
        # Original criteria whose own review proved that no public check can
        # be written. Such a criterion is parked: it never completes, owes no
        # further mandatory call and does not end the group, so every other
        # original criterion keeps its lane, its admission and its checkpoint.
        # The original failures decide the terminal outcome once the lanes
        # have joined.
        unavailable: dict[int, BaseException] = {}
        parked: set[str] = set()
        # Criteria whose own native call failed to run, each with the number of
        # new reviewed checks this review had completed at that moment. A later
        # such failure is local only when another original criterion completed
        # a new reviewed check since the previous one: that is what shows the
        # shared runtime still answers. Cache hits and the same failure asked
        # again never advance that number.
        local_failures: list[tuple[int, int]] = []
        # A restored decision describes this invocation's criteria only.
        self._public_stored_decisions.clear()
        # Once a second authenticated deferral exists the group can never be
        # replayed: both original failures stand and neither is retried.
        replay_closed = False
        # A sibling's own validated checkpoint is the only credit for a late
        # revisit. Warm cache hits and the baseline state never advance this.
        genuine_epoch = 0

        def park(index: int, criterion: Any, error: BaseException) -> None:
            unavailable[index] = error
            parked.add(criterion.id)

        async def evaluate(
            index: int, criterion: Any, *, existing_child: Any = None, allow_defer: bool,
            usage_before: tuple[dict, ...] = (),
        ) -> None:
            nonlocal genuine_epoch, replay_closed
            inputs = self._public_inputs(prompt, full, full[index - 1])
            child = existing_child
            current_id = criterion.id
            rejected_epoch: list[int] = []
            invoked = False
            # Only an original criterion on its own independent native runner
            # can be parked. The one late replay and the historical shared
            # serial runner keep their original failure path.
            independent = allow_defer and existing_child is None and self.public_runner_factory is not None
            if (
                independent
                and self.checkpoint.has(self._public_unavailable_key(inputs))
                and not self.checkpoint.has(self._public_key(inputs))
            ):
                # The same Work already asked this exact input and its evidence
                # path is closed. Only a new input (another requirement,
                # contract, plan or frozen source) is dispatched again; the
                # original requirement and reason stand.
                self.guard()
                stored = self._stored_unavailable(inputs, criterion, index)
                if stored is not None:
                    park(index, criterion, self._restored_unavailable(stored, criterion))
                    return

            def optional_allowed() -> bool:
                allowed = not any(
                    item.id != current_id and item.id not in finished and item.id not in parked
                    for item in criteria
                )
                if not allowed:
                    # Capture synchronously at the exact rejection. The lane
                    # catches only after PlanningCalls publishes its failed
                    # state, during which a sibling may persist a new result.
                    rejected_epoch.append(genuine_epoch)
                return allowed

            def use_child():
                nonlocal child
                if child is None:
                    if self.public_runner_factory is None:
                        child = self.runner
                    else:
                        child = self.public_runner_factory()
                        if getattr(child, "output_dir", None) is None:
                            raise PlanningCheckpointError("public criterion runner has no output directory")
                        if child is self.runner or Path(child.output_dir) == Path(self.runner.output_dir):
                            raise PlanningCheckpointError("public criterion runner must not share the parent runner")
                        if getattr(child, "runtime_evidence", None) != getattr(self.runner, "runtime_evidence", None):
                            raise PlanningCheckpointError("public criterion runner runtime evidence mismatch")
                        root = str(Path(child.output_dir).absolute())
                        if root in roots:
                            raise PlanningCheckpointError("public criterion runners must have disjoint native roots")
                        roots[root] = index
                        self._public_lane_runners.append(child)
                bind_child_guard(child, optional_allowed if guard_required else None)
                return child

            def valid(value):
                value.validate_coverage({criterion.id})
                value.validate_generated_commands()

            def origin(value, root):
                proof = reviewed_origin(
                    root, criterion, value, self.store_type, self.public_identity(prompt, criterion)
                )
                proofs[index - 1] = proof
                return proof

            async def invoke():
                nonlocal invoked
                invoked = True
                value, usage = await self.public_invoke(prompt, criterion, inputs, use_child())
                if usage_before:
                    known, unknown = known_retry_usage(list(usage_before), usage)
                    usage = {**known, **({"usage_unknown_fields": unknown} if unknown else {})}
                return value, usage

            try:
                value, usage = await self.cached(
                    "public-criterion",
                    inputs,
                    self.verification,
                    invoke,
                    valid,
                    origin=origin,
                    origin_root=lambda: Path(use_child().output_dir),
                    invalid_is_fatal=True,
                )
            except BaseException as exc:
                if independent and child is not None:
                    from jiuwenswarm.long_horizon.clarification.model import PublicEvidenceUnavailable

                    if isinstance(exc, PublicEvidenceUnavailable):
                        phase = self._public_pending_gate(exc, child, criterion) if rejected_epoch else None
                        if phase is not None:
                            if deferrals or replay_closed:
                                # The second authenticated original deferral
                                # makes the group unreplayable. Both original
                                # failures stand for the terminal selection
                                # and neither is retried. They are local to
                                # their criteria, so the other lanes keep
                                # their in-flight and queued originals.
                                replay_closed = True
                                for first_index, first in deferrals.items():
                                    park(first_index, first.criterion, first.error)
                                deferrals.clear()
                                park(index, criterion, exc)
                                return
                            deferrals[index] = _DeferredPublicCriterion(
                                criterion=criterion,
                                child=child,
                                phase=phase,
                                error=exc,
                                epoch=rejected_epoch[-1],
                            )
                            return
                        proof = self._local_unavailable(exc, child, criterion, prompt)
                        if proof is not None and roots.get(proof["origin"]["native_root"]) == index:
                            if proof["closed"]:
                                self._save_unavailable(inputs, criterion, index, proof)
                            park(index, criterion, exc)
                            return
                    if self._local_execution_failure(exc, child):
                        if not local_failures or genuine_epoch > local_failures[-1][1]:
                            # This criterion's own native call did not run to an answer.
                            # That proves nothing about any other criterion, whose lanes
                            # keep their work: it is the first such failure, or another
                            # original criterion completed a new reviewed check since
                            # the previous one. Nothing durable is written: a later
                            # invocation asks this criterion again. The failure stays
                            # the review's outcome once the lanes have joined.
                            local_failures.append((index, genuine_epoch))
                            park(index, criterion, exc)
                            return
                        # No new reviewed check since the previous one: nothing shows
                        # this failure is local. Every original failure stands for the
                        # terminal selection, and this one ends the group.
                        for first, _ in local_failures:
                            failures.setdefault(first, unavailable[first])
                raise
            if invoked:
                genuine_epoch += 1
            results[index - 1] = value
            finished.add(criterion.id)
            self.public_review_completed.add(criterion.id)
            usages[index - 1] = usage

        async def chain(index: int, criterion: Any) -> None:
            await evaluate(index, criterion, allow_defer=True)

        async def lane() -> None:
            # A lane takes the next original criterion only after it has joined
            # the prior chain, so #5 starts as soon as any first lane is free.
            # A deferred or parked criterion returns normally: the lane goes on
            # to the next queued original under the same guard and admission.
            # Any other failure, a stop and a cancellation still end the group.
            while True:
                try:
                    index = next(order)
                except StopIteration:
                    return
                try:
                    await chain(index, criteria[index - 1])
                except BaseException as exc:
                    failures[index] = exc
                    raise

        # A factory is what makes a new native store per criterion. Without
        # one the historical shared-runner path remains strictly serial.
        lanes = min(self.public_concurrency, count) if self.public_runner_factory is not None else 1

        async def run_lanes() -> None:
            async with asyncio.TaskGroup() as group:
                for _ in range(lanes):
                    group.create_task(lane())

        # On Python 3.11/3.12 a failing child can leave TaskGroup's own
        # bookkeeping cancellation on its parent task. Keep that parent
        # disposable so the calling task only ever sees genuine cancellation.
        # A normal await joins it: cancelling the caller cancels the awaited
        # task, which finishes only after its TaskGroup has joined every lane.
        # Baseline the caller: an already delivered request is not a new one.
        owner = asyncio.current_task()
        before = owner.cancelling() if owner is not None else 0
        worker = asyncio.create_task(run_lanes(), name="public-criterion-lanes")
        try:
            try:
                await worker
            except asyncio.CancelledError as cancelled:
                raise self._public_group_failure(cancelled, failures, cancelling=True) from None
            except BaseException as exc:
                raise self._public_group_failure(
                    exc,
                    failures,
                    cancelling=owner is not None and owner.cancelling() > before,
                ) from None

            # One narrowly proven deferral may be replayed once, and only
            # after every other original criterion has genuinely completed
            # since the deferral. A parked sibling, no new sibling checkpoint,
            # or a local time/quota refusal keep the original stable failure.
            for index, record in list(deferrals.items()):
                if (
                    unavailable
                    or len(finished) != count - 1
                    or any(results[offset] is None for offset in range(count) if offset != index - 1)
                    or record.epoch >= genuine_epoch
                    or not self._replay_allowed(record)
                ):
                    unavailable[index] = record.error
                    continue
                usage_before = tuple(dict(item) for item in getattr(record.child, "usage_details", ()))
                try:
                    await evaluate(
                        index,
                        record.criterion,
                        existing_child=record.child,
                        allow_defer=False,
                        usage_before=usage_before,
                    )
                except asyncio.CancelledError:
                    raise
                except BaseException as replay_error:
                    selected = self._selected_public_failure({index: replay_error})
                    raise selected if selected is not None else replay_error

            # The full contract stays incomplete while any original criterion
            # lacks a reviewed check. Every other criterion has had its lane by
            # now; the original failures are selected exactly as before.
            if unavailable:
                selected = self._selected_public_failure(dict(unavailable))
                raise selected if selected is not None else unavailable[min(unavailable)]

            # Only concurrent independent runners need this extra separation proof.
            # The historical serial path intentionally shares one native directory.
            if self.public_runner_factory is not None:
                self._validate_public_separation(proofs)
            checks = []
            for index, value in enumerate(results, 1):
                if value is None:
                    raise PlanningCheckpointError("public criterion result is missing")
                checks.extend(
                    check.model_copy(update={"id": f"ac{index}-check{n}"}) for n, check in enumerate(value.checks, 1)
                )
            result = self.verification(
                schema="jiuwenswarm/pact-public-verification/v1",
                status="ready",
                reason="Every original criterion retains native generation and independent review provenance.",
                checks=checks,
            )
            result.validate_coverage({c.id for c in criteria})
            result.validate_generated_commands()
            totals = {
                name: sum(u[name] if u else 0 for u in usages)
                for name in _USAGE_KEYS
                if all(not u or type(u.get(name)) is int for u in usages)
            }
            unknown = [name for name in _USAGE_KEYS if name not in totals]
            return result, {**totals, **({"usage_unknown_fields": unknown} if unknown else {})} if any(
                totals.values()
            ) or unknown else {}
        finally:
            for child, previous in guard_bindings.values():
                child.bind_optional_supplement_guard(previous)

    async def propose_legacy_v1(self, prompt, *, sample_index):
        return await self.runner.propose_legacy_v1(prompt, sample_index=sample_index)

    async def select_legacy_v1(self, prompt):
        return await self.runner.select_legacy_v1(prompt)
