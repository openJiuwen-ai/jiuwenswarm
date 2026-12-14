"""``jiuwenswarm-process --run-json FILE --lh [LH options]``.

The run JSON keeps its usual role (task text, workspace, timeout); the extra
CLI arguments after ``--lh`` configure the long-horizon controller. Output
follows the machine protocol: JSONL ``event`` records, then exactly one
``result`` record with the summed usage of every native worker call.

The controller works in a private copy of the workspace, so its ``.pact``
ledger and role worktrees never appear in the caller's repository. Only the
exported candidate patch is applied back to the original workspace.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from typing import Any

from jiuwenswarm.channels.process_cli.machine_io import (
    MachineInputError,
    OneShotWriter,
    read_run_input,
)
from jiuwenswarm.channels.process_cli.protocol import (
    OneShotRunResult,
    RunStatus,
    RuntimeErrorInfo,
)

from .checkpoint_guard import sanitize_controller_memory_diagnostic
from .dependency_environment import (
    CAPTURE_SCHEMA,
    DependencyIntegrityError,
    capture_dependency_input,
    descriptor_cleanup_available,
)
from .partial_review_feedback import sanitize_projection
from .publication import apply_candidate, caller_tracked, git_env
from .public_review import sanitize_review_diagnostics
from .runtime_error_diagnostics import sanitize_runtime_error_category

LH_EVENT_ENABLED = "lh.enabled"
LH_EVENT_FINISHED = "lh.finished"
SUPPORTED_MODES = (None, "agent.code.normal")
HOST_DEADLINE_ENV = "JIUWENSWARM_HOST_DEADLINE_UNIX"
# ``datetime`` only represents years 1..9999. A larger epoch (for example a
# millisecond value) is not a deadline this process can observe, so reject it
# instead of letting conversion or "now" arithmetic silently move the cap.
_MAX_HOST_DEADLINE_UNIX = 253402300799.0  # 9999-12-31T23:59:59Z
# The run JSON already names the task and its workspace.
_RESERVED = ("prompt", "task", "workdir")
_USAGE_KEYS = ("input_tokens", "output_tokens", "total_tokens", "cache_tokens", "model_calls")


class LHArgumentError(MachineInputError):
    code = "INVALID_ARGUMENTS"


class LHCombinationError(MachineInputError):
    code = "UNSUPPORTED_COMBINATION"


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise LHArgumentError(f"--lh: {message}")


def find_run_json(argv: list[str]) -> tuple[str | None, list[str]]:
    """Split ``--run-json VALUE`` / ``--run-json=VALUE`` out of ``argv``."""
    rest: list[str] = []
    source: str | None = None
    index = 0
    while index < len(argv):
        value = argv[index]
        if value == "--run-json" and index + 1 < len(argv):
            source = argv[index + 1]
            index += 2
            continue
        if value.startswith("--run-json="):
            source = value.split("=", 1)[1]
        else:
            rest.append(value)
        index += 1
    return source, rest


def parse_lh_arguments(argv: list[str]) -> argparse.Namespace:
    from .cli import build_parser

    template = build_parser("jiuwenswarm-process --run-json FILE --lh")
    parser = _Parser(prog=template.prog, add_help=False)
    for action in template._actions:  # noqa: SLF001 - reuse the one LH option table
        if action.dest in ("help",):
            continue
        parser._add_action(action)  # noqa: SLF001
    # Deliberately run-json-only: the direct ``--lh`` parser keeps rejecting it
    # so Beacon can add one extra CLI string without changing long-lived runs.
    parser.add_argument(
        "--host-timeout-seconds",
        type=float,
        help="run-json only: finite positive wall-clock limit measured from this process entry",
    )
    # The parser itself records presence. Scanning raw argv would miss an
    # accepted abbreviation such as ``--clarification-budget-rat``. Only this
    # run-json parser gets the sentinel default; the direct CLI keeps 0.20.
    parser.set_defaults(clarification_budget_ratio=None)
    options = parser.parse_args(argv)
    ratio = options.clarification_budget_ratio
    options.clarification_budget_ratio_explicit = ratio is not None
    if ratio is None:
        options.clarification_budget_ratio = 0.20
    # Hosted provenance is set by run_lh_document only after the deadline
    # resolver proves a real host ceiling exists. Direct/legacy callers stay
    # unhosted even when they pass an unrelated --host-timeout-seconds.
    options.hosted_run_json = False
    given = [name for name in _RESERVED if getattr(options, name) is not None]
    if given:
        raise LHArgumentError(
            "--run-json supplies the task and workspace; remove " + ", ".join(f"--{n}" for n in given)
        )
    return options


def _validate_run_input(run_input: Any) -> None:
    unsupported = {
        "mode": run_input.mode not in SUPPORTED_MODES,
        "session_id": run_input.session_id is not None,
        "model": run_input.model is not None,
        "output_schema": run_input.output_schema is not None,
        "host_tools": bool(run_input.host_tools),
    }
    names = [name for name, bad in unsupported.items() if bad]
    if names:
        raise LHCombinationError(
            "--lh supports only a new agent.code.normal run; unsupported fields: " + ", ".join(names),
            request_id=run_input.request_id,
        )


@dataclass(frozen=True, slots=True)
class DeadlineBudget:
    """The effective controller budget and its independent delivery ceiling."""

    seconds: float
    started_at_unix: float
    deadline_unix: float
    source: str
    hard_deadline_unix: float | None
    hard_deadline_source: str | None
    host_deadline_unix: float | None
    publication_deadline_unix: float
    publish_reserve_seconds: float | None

    @property
    def host_ceiling(self) -> bool:
        return self.host_deadline_unix is not None


def _positive_finite(value: Any, label: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise LHArgumentError(f"{label} must be a positive finite number")
    return float(value)


def read_host_deadline() -> float | None:
    """Read the host's absolute wall-clock deadline, rejecting unsafe values.

    An explicitly present but empty value is invalid: a host that configured
    the variable must not silently fall back to another budget source.
    """
    raw = os.environ.get(HOST_DEADLINE_ENV)
    if raw is None:
        return None
    try:
        value = float(raw.strip())
    except (AttributeError, TypeError, ValueError):
        raise LHArgumentError(
            f"{HOST_DEADLINE_ENV} must be a positive finite Unix epoch"
        ) from None
    if not math.isfinite(value) or value <= 0:
        raise LHArgumentError(f"{HOST_DEADLINE_ENV} must be a positive finite Unix epoch")
    if value > _MAX_HOST_DEADLINE_UNIX:
        raise LHArgumentError(
            f"{HOST_DEADLINE_ENV} must be a standard Unix epoch representable as UTC"
        )
    try:
        datetime.fromtimestamp(value, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        raise LHArgumentError(
            f"{HOST_DEADLINE_ENV} must be a positive finite representable Unix epoch"
        ) from None
    return value


def resolve_deadline_budget(options: argparse.Namespace, run_input: Any, entry: float) -> DeadlineBudget:
    """Separate the controller/model budget from the delivery hard ceiling.

    The run-json-only relative host timeout and the absolute host epoch are
    always hard bounds. Without either host bound, the run-JSON timeout is the
    controller budget when no explicit CLI model budget was supplied and the
    accepted-publication clock, but it is not a hard partial-publication cap:
    a sealed partial export may still be applied after a late controller
    return. Under an explicit host bound, an earlier run-JSON timeout is
    authoritative as a hard bound for both accepted and partial publication.
    Hard bounds are measured independently of ``--budget-started-at-unix``.
    The controller budget is the caller/default model budget, shortened only
    when a hard bound (or, for an explicit host ceiling, the delivery reserve
    inside it) would otherwise be exceeded.
    """
    from .cli import default_budget_seconds

    host_timeout = getattr(options, "host_timeout_seconds", None)
    host_timeout = (
        None if host_timeout is None else _positive_finite(host_timeout, "--host-timeout-seconds")
    )
    host_epoch = read_host_deadline()
    run_timeout = (
        None
        if run_input.timeout_seconds is None
        else _positive_finite(run_input.timeout_seconds, "run input timeout_seconds")
    )
    caller_budget = (
        None if options.budget_seconds is None else _positive_finite(options.budget_seconds, "--budget-seconds")
    )
    caller_origin = (
        None
        if options.budget_started_at_unix is None
        else _positive_finite(options.budget_started_at_unix, "--budget-started-at-unix")
    )
    if getattr(options, "deadline_only_turns", False) and caller_budget is None and run_timeout is None:
        # At d6604e84 this mode worked with an explicit CLI or run-JSON
        # duration because the entry time supplied a missing origin. Neither a
        # lone host option nor a workflow default is such an opt-in.
        raise LHArgumentError(
            "--deadline-only-turns requires an explicitly supplied --budget-seconds "
            "or run input timeout_seconds"
        )

    origin = entry if caller_origin is None else min(caller_origin, entry)
    if caller_budget is not None:
        model_seconds = caller_budget
        model_source = "cli_budget"
    elif run_timeout is not None:
        # Preserve the run-JSON priority contract: when the JSON duration is
        # the only supplied duration it sets the controller budget, even when
        # it is longer than the benchmark workflow's implicit default.
        model_seconds = run_timeout
        model_source = "run_input_timeout"
    else:
        model_seconds = default_budget_seconds(options.workflow)
        model_source = "workflow_default"
    model_deadline = origin + model_seconds
    if not math.isfinite(model_deadline):
        raise LHArgumentError("effective LH budget must be finite")

    host_limits = []
    if host_timeout is not None:
        host_limits.append((entry + host_timeout, "host_timeout"))
    if host_epoch is not None:
        host_limits.append((host_epoch, "host_deadline"))
    host_deadline = min(host_limits, key=lambda item: item[0])[0] if host_limits else None
    hard_limits = list(host_limits)
    if run_timeout is not None and host_limits:
        # Without a host contract the JSON timeout remains the historical
        # controller budget and accepted-publication clock; it must not turn
        # into a hard partial-publication cap. A host makes an earlier JSON
        # timeout authoritative for both accepted and partial delivery.
        hard_limits.append((entry + run_timeout, "run_input_timeout"))
    hard_deadline, hard_source = (
        min(hard_limits, key=lambda item: item[0]) if hard_limits else (None, None)
    )
    if hard_deadline is not None and not math.isfinite(hard_deadline):
        raise LHArgumentError("effective LH deadline must be finite")

    now = time.time()
    if hard_deadline is not None and hard_deadline <= now:
        raise LHArgumentError(f"LH deadline expired before startup ({hard_source})")
    if model_deadline <= now:
        raise LHArgumentError(f"LH budget expired before startup ({model_source})")

    # Keep a real publication window after the controller's finish deadline.
    # Only an explicit host ceiling needs this adapter-level reserve; the
    # unhosted JSON/default paths retain their prior exact budgets.
    reserve = None
    controller_limit = hard_deadline
    if host_deadline is not None:
        from .controller import finish_grace_seconds

        host_seconds = hard_deadline - entry
        if not math.isfinite(host_seconds) or host_seconds <= 0:
            raise LHArgumentError("effective LH deadline must be positive and finite")
        reserve = finish_grace_seconds(host_seconds)
        controller_limit = hard_deadline - reserve

    if controller_limit is not None and model_deadline > controller_limit:
        deadline = controller_limit
        effective_origin = entry
        source = hard_source or model_source
        # Clipping uses the real absolute cutoff, which may differ from the
        # nominal duration by the epoch's floating-point granularity.
        seconds = deadline - effective_origin
    else:
        deadline = model_deadline
        effective_origin = origin
        source = model_source
        # Keep the caller's exact duration instead of re-deriving it through a
        # large Unix epoch, which can perturb values such as 9000.1.
        seconds = model_seconds
    if not math.isfinite(seconds) or seconds <= 0:
        raise LHArgumentError("effective LH budget must be positive and finite")
    if deadline <= now:
        raise LHArgumentError(f"LH deadline expired before startup ({source})")

    # Publication receives the full end-to-end window whenever the controller
    # cutoff is the host reserve (``min(model, hard - reserve)``) rather than
    # the model. A genuinely shorter explicit model window keeps its own
    # cutoff. The accepted/partial split is left to apply_candidate, which also
    # receives the hard ceiling separately.
    explicit_model = caller_budget is not None or run_timeout is not None
    if hard_deadline is not None and (
        not explicit_model
        or (controller_limit is not None and model_deadline >= controller_limit)
    ):
        publication_deadline = hard_deadline
    else:
        publication_deadline = model_deadline
    return DeadlineBudget(
        seconds=seconds,
        started_at_unix=effective_origin,
        deadline_unix=deadline,
        source=source,
        hard_deadline_unix=hard_deadline,
        hard_deadline_source=hard_source,
        host_deadline_unix=host_deadline,
        publication_deadline_unix=publication_deadline,
        publish_reserve_seconds=reserve,
    )


def ensure_deadline_not_expired(budget: DeadlineBudget) -> None:
    """Recheck after arena setup, before any controller or model work starts."""
    now = time.time()
    if budget.deadline_unix <= now:
        raise LHArgumentError(f"LH deadline expired during startup ({budget.source})")
    if budget.hard_deadline_unix is not None and budget.hard_deadline_unix <= now:
        raise LHArgumentError(
            f"LH hard deadline expired during startup ({budget.hard_deadline_source})"
        )


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=jiuwenswarm-lh", "-c", "user.email=lh@localhost", *args],
        cwd=cwd,
        check=check,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        env=git_env(),
        text=True,
    )


def prepare_arena(source: Path, arena: Path) -> Path:
    """Copy ``source`` without its ``.git`` into a fresh single-commit repository."""
    work = arena / "source"
    shutil.copytree(source, work, symlinks=True, ignore=shutil.ignore_patterns(".git", ".pact"))
    _git(work, "init", "-q")
    _git(work, "add", "-A")
    # The fresh index cannot infer files force-added despite .gitignore.
    ignored = []
    for name in caller_tracked(source, ignored_only=True):
        relative = Path(os.fsdecode(name))
        path = work / relative
        if ".pact" not in relative.parts and (path.is_symlink() or path.is_file()):
            ignored.append(name)
    if ignored:
        subprocess.run(
            ["git", "--literal-pathspecs", "add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul"],
            cwd=work, env=git_env(), input=b"\0".join(ignored) + b"\0", capture_output=True, check=True,
        )
    _git(work, "commit", "-q", "--allow-empty", "--no-verify", "-m", "S0")
    return work


def collect_usage(output: Path) -> dict[str, int | float]:
    """Sum the per-call ``usage.json`` written by every native worker call."""
    total: dict[str, int | float] = {}
    for path in sorted(output.rglob("usage.json")):
        try:
            usage = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(usage, dict):
            continue
        for key, value in usage.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                total[key] = total.get(key, 0) + value
    return total


def _event(writer: OneShotWriter, event_type: str, payload: dict[str, Any]) -> None:
    from jiuwenswarm.runtime.events import RuntimeEvent

    writer.write_event(
        RuntimeEvent(
            request_id=writer.request_id,
            channel_id="process_cli",
            session_id=writer.session_id,
            payload={"event_type": event_type, **payload},
        )
    )


def _clock_payload(budget: DeadlineBudget) -> dict[str, Any]:
    """Return new clock fields only for an explicitly hosted entry."""
    hard = budget.hard_deadline_unix
    host = budget.host_deadline_unix
    reserve = budget.publish_reserve_seconds
    if not budget.host_ceiling or hard is None or host is None or reserve is None:
        return {}
    return {
        "budget_source": budget.source,
        "deadline_unix": round(budget.deadline_unix, 3),
        "hard_deadline_unix": round(hard, 3),
        "hard_deadline_source": budget.hard_deadline_source,
        "host_deadline_unix": round(host, 3),
        "publish_reserve_seconds": round(reserve, 3),
    }


def _capture_hosted_dependencies(
    options: argparse.Namespace, scratch_path: Path, budget: DeadlineBudget
) -> dict[str, object] | None:
    """Detach ignored pnpm roots from the disposable arena before Core starts.

    Only the approved hosted native suite opts in.  Benchmark, ordinary direct
    ``--lh``, unhosted run-json and the explicit opt-out keep their original
    behavior and produce no dependency report.
    """
    if (
        bool(getattr(options, "no_dependency_materialization", False))
        or getattr(options, "workflow", "") != "suite"
        or not bool(getattr(options, "hosted_run_json", False))
        or not descriptor_cleanup_available()
    ):
        return None
    try:
        capture = capture_dependency_input(
            options.workdir,
            scratch_path / "dependency-input",
            max_total_bytes=options.snapshot_max_total_bytes,
            deadline=budget.deadline_unix,
        )
    except DependencyIntegrityError:
        # The arena could not be restored after a partial move.  Starting Core
        # from that partial tree would silently lose source, so fail the run.
        raise
    except Exception as exc:  # The feature is optional; never fail the run here.
        return {
            "schema": CAPTURE_SCHEMA,
            "status": "skipped",
            "reason": f"dependency capture failed: {exc}"[:500],
            "input_dir": None,
            "roots": [],
            "identity": {},
        }
    return None if capture.get("status") == "empty" else capture


async def run_lh_document(source: str, lh_argv: list[str], writer: OneShotWriter) -> OneShotRunResult:
    from .cli import _complete_options, arguments_from_namespace, outcome_exit_code, run_controller

    # The hard window is process-entry relative, so parsing and reading the
    # document count as setup rather than free time before the clock starts.
    started = time.time()
    options = parse_lh_arguments(lh_argv)
    run_input = read_run_input(source)
    writer.request_id = run_input.request_id or writer.request_id
    _validate_run_input(run_input)
    workspace = run_input.workspace
    original_cli_budget = options.budget_seconds
    budget = resolve_deadline_budget(options, run_input, started)
    # Only a real host ceiling opts into the hosted-suite continuation. A
    # run-JSON timeout alone, or the historical --host-timeout-seconds path
    # without a ceiling, keeps the original legacy behavior.
    options.hosted_run_json = budget.host_ceiling
    if options.deadline_only_turns:
        # Compare against the original, untrimmed duration before the host
        # reserve can shorten the controller budget. Only deadline-only calls
        # synchronize their explicit turn timeout; other modes keep theirs.
        original_seconds = (
            original_cli_budget
            if original_cli_budget is not None
            else run_input.timeout_seconds
        )
        if options.turn_timeout is not None:
            if options.turn_timeout != original_seconds:
                raise LHArgumentError(
                    "deadline-only role timeout must equal the original full task budget"
                )
            options.turn_timeout = budget.seconds
    options.budget_seconds = budget.seconds
    options.budget_started_at_unix = budget.started_at_unix
    target = Path(workspace.cwd if workspace and workspace.cwd else os.getcwd()).expanduser().resolve(strict=True)
    options.trial_id = options.trial_id or "1"
    options.task_id = options.task_id or f"run-{writer.request_id}"
    writer.session_id = f"lh-{writer.request_id}"
    with tempfile.TemporaryDirectory(prefix="jiuwenswarm-lh-arena-") as scratch:
        scratch_path = Path(scratch)
        options.workdir = prepare_arena(target, scratch_path)
        baseline = _git(options.workdir, "rev-parse", "HEAD^{tree}").stdout.strip()
        options.dependency_capture = _capture_hosted_dependencies(options, scratch_path, budget)
        options.prompt = run_input.input
        if options.output is None:
            options.output = Path(tempfile.gettempdir()) / "jiuwenswarm-lh" / f"{options.task_id}-{options.trial_id}"
        options = _complete_options(options)
        args = arguments_from_namespace(options)
        ensure_deadline_not_expired(budget)
        enabled_payload = {
            "long_horizon": True,
            "controller": "jiuwenswarm.lh",
            "workflow": args.workflow,
            "control_profile": args.control_profile,
            "budget_seconds": args.budget_seconds,
            "verify_command": args.verify_command,
            "memgraph": bool(options.memgraph_command),
            "workspace": str(target),
            "output": str(options.output),
            "argv": list(lh_argv),
        }
        enabled_payload.update(_clock_payload(budget))
        _event(writer, LH_EVENT_ENABLED, enabled_payload)
        outcome = await run_controller(options)
        changed: list[str] = []
        verified_tree: str | None = None
        apply_error: str | None = None
        # A fresh sink per attempt: the publication helper fills it only after
        # it has verified the caller tree against the selected tree.
        publication_evidence: dict[str, object] = {}
        if outcome.selection is not None and outcome.candidate_available:
            try:
                cancelled = Event()
                apply_kwargs = {
                    "work_id": outcome.work_id,
                    "deadline": budget.publication_deadline_unix,
                    "cancelled": cancelled,
                    "publication_evidence": publication_evidence,
                }
                if budget.hard_deadline_unix is not None:
                    apply_kwargs["hard_deadline"] = budget.hard_deadline_unix
                publication = asyncio.create_task(asyncio.to_thread(
                    apply_candidate, outcome.selection, target, options.workdir, baseline,
                    **apply_kwargs,
                ))
                try:
                    changed, verified_tree = await asyncio.shield(publication)
                except asyncio.CancelledError:
                    cancelled.set()
                    # Keep the arena alive until its publication reader has stopped.
                    await asyncio.gather(publication, return_exceptions=True)
                    raise
            except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                detail = exc.stderr.decode(errors="replace") if isinstance(exc, subprocess.CalledProcessError) and isinstance(exc.stderr, bytes) else str(exc)
                apply_error = f"{type(exc).__name__}: {detail}"[:2000]
        usage = collect_usage(options.output)
        # Sanitize the raw values before asdict: asdict deep-copies field
        # values, so a malformed value could otherwise transform into a
        # permitted builtin or raise before the projection gets to reject it.
        runtime_error_category = sanitize_runtime_error_category(outcome.runtime_error_category)
        memory_pressure = sanitize_controller_memory_diagnostic(
            outcome.controller_memory_diagnostic
        )
        review_feedback = sanitize_projection(getattr(outcome, "partial_review_feedback", None))
        outcome_payload = asdict(
            replace(
                outcome,
                runtime_error_category=None,
                controller_memory_diagnostic=None,
                partial_review_feedback=None,
            )
        )
        public_review = sanitize_review_diagnostics(
            outcome_payload.pop("public_review_diagnostics", None)
        )
        outcome_payload.pop("runtime_error_category", None)
        outcome_payload.pop("controller_memory_diagnostic", None)
        outcome_payload.pop("partial_review_feedback", None)
        finished_payload = {
            "long_horizon": True,
            "outcome": outcome_payload | {"selection": str(outcome.selection) if outcome.selection else None},
            "applied_files": changed,
            "verified_workspace_tree": verified_tree,
            "apply_error": apply_error,
            "elapsed_seconds": round(time.time() - started, 3),
        }
        if budget.host_ceiling:
            finished_payload["budget_seconds"] = args.budget_seconds
            finished_payload.update(_clock_payload(budget))
        # Map only the two verified provenance fields; presence of applied
        # files is not evidence of task changes (an idempotent candidate can
        # return no changed paths). A failed/cancelled export leaves the sink
        # empty and therefore omits the block.
        if apply_error is None and {
            "selected_tree",
            "has_task_changes",
        } <= publication_evidence.keys():
            finished_payload["publication"] = {
                "selected_tree": publication_evidence["selected_tree"],
                "has_task_changes": publication_evidence["has_task_changes"],
            }
        # Explicit whitelist projection: never forward the controller's
        # free-form detail/notes. The old payload keeps exactly its prior keys
        # when no mandatory public review was closed.
        if public_review is not None:
            finished_payload["public_review"] = public_review
        # Counts and closed labels of the feedback stage that may follow a closed
        # review. Absent whenever that stage did not run.
        if review_feedback is not None:
            finished_payload["partial_review_feedback"] = review_feedback
        if (
            runtime_error_category is not None
            and outcome.internal_failure is True
            and outcome.stop_reason == "runtime_error"
        ):
            finished_payload["runtime_error_category"] = runtime_error_category
        if (
            memory_pressure is not None
            and budget.host_ceiling
            and outcome.internal_failure is True
            and outcome.stop_reason == "memory_pressure"
        ):
            finished_payload["memory_pressure"] = memory_pressure
        _event(writer, LH_EVENT_FINISHED, finished_payload)
    code = outcome_exit_code(outcome)
    if code == 0 and apply_error is not None:
        code = 5
    if code == 0:
        return OneShotRunResult(
            sequence=writer.sequence,
            request_id=writer.request_id,
            session_id=writer.session_id,
            status=RunStatus.COMPLETED,
            exit_code=0,
            output=(
                f"long-horizon run finished ({outcome.stop_reason}); "
                f"applied {len(changed)} changed file(s) to {target}"
            ),
            usage=usage,
        )
    reasons = {
        1: ("LH_NO_SELECTION", "The long-horizon controller did not publish a selection."),
        3: ("LH_INTERNAL_FAILURE", "The long-horizon controller recorded an internal failure."),
        4: ("LH_NO_CANDIDATE", "The long-horizon controller produced no exportable candidate."),
        5: ("LH_APPLY_FAILED", "The selected candidate could not be applied to the workspace."),
    }
    error_code, message = reasons[code]
    return OneShotRunResult(
        sequence=writer.sequence,
        request_id=writer.request_id,
        session_id=writer.session_id,
        status=RunStatus.FAILED,
        exit_code=code,
        error=RuntimeErrorInfo(
            code=error_code,
            message=message,
            details={"stop_reason": outcome.stop_reason, "output": str(options.output)},
        ),
        usage=usage,
    )


def execute_lh_run_json(source: str, lh_argv: list[str]) -> int:
    """Run one ``--run-json`` document through the long-horizon controller."""
    from jiuwenswarm.channels.process_cli.machine_entry import protocol_stdout

    with protocol_stdout() as output:
        writer = OneShotWriter(output, request_id=str(uuid.uuid4()))
        try:
            result = asyncio.run(run_lh_document(source, lh_argv, writer))
        except MachineInputError as error:
            writer.request_id = error.request_id or writer.request_id
            result = OneShotRunResult(
                sequence=writer.sequence,
                request_id=writer.request_id,
                session_id=writer.session_id,
                status=RunStatus.FAILED,
                exit_code=2,
                error=RuntimeErrorInfo(code=error.code, message=str(error), details=error.details),
            )
        except (KeyboardInterrupt, asyncio.CancelledError):
            result = OneShotRunResult(
                sequence=writer.sequence,
                request_id=writer.request_id,
                session_id=writer.session_id,
                status=RunStatus.CANCELLED,
                exit_code=130,
                error=RuntimeErrorInfo(code="CANCELLED", message="Command interrupted."),
            )
        except Exception as error:  # noqa: BLE001 - one terminal record per process
            result = OneShotRunResult(
                sequence=writer.sequence,
                request_id=writer.request_id,
                session_id=writer.session_id,
                status=RunStatus.FAILED,
                exit_code=1,
                error=RuntimeErrorInfo(
                    code="LH_STARTUP_FAILED", message=f"{type(error).__name__}: {error}"[:2000]
                ),
            )
        if writer.broken:
            return result.exit_code or 1
        try:
            writer.write_result(result)
        except (OSError, ValueError):
            return 1
        return result.exit_code
