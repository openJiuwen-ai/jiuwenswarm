"""Native clarification/artifact boundary shared by the two existing plugins."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import inspect
import re
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Callable

from ..capacity import scaled
from ..confirmed_behavior import CONFIRMED_BEHAVIOR_CHECK
from ..planning_checkpoint import NativeArtifactInvalid, PlanningCheckpoint, PlanningCheckpointError
from ..ports import Capabilities, ClarificationContext
from ..public_review import (
    PUBLIC_SUPPLEMENT_DECISIONS,
    PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS,
    PlanningWindowElapsed,
    PublicModelOutputStop,
    PublicReviewProgress,
    PublicTransportStop,
    capacity_os_error,
    clear_public_review,
    mark_public_failure,
    public_failure_cause,
    public_failure_metadata,
    public_failure_selects_self,
    recoverable_public_review_error,
    set_public_review,
)
from ..reviewer_execution import NonDegradableIntegrityError
from ..side_calls import SideCallIntegrityError, SideCalls
from ..snapshot_resources import SnapshotResources, native_stage_record
from ..suite import regression_review_hint

# A public-verification artifact that keeps failing its own validation is
# repaired at most this many attempts per criterion stage before the stage is
# treated as unavailable. Native agents may allow more; the controller refuses
# further admissions instead of spending the clarification budget on them.
PUBLIC_VERIFICATION_ATTEMPTS = 3
_PUBLIC_ATTEMPT = re.compile(r"public-verification[^:]*:.*:attempt-(\d+)(?::continuation-\d+)?$")


class PublicRepairCap:
    """Admission wrapper bounding consecutive public-verification repairs per stage."""

    def __init__(self, inner: Any, exhausted: type[BaseException], *, attempts: int) -> None:
        self._inner = inner
        self._exhausted = exhausted
        self._attempts = attempts
        self.capped: list[str] = []

    def with_deadline(self, deadline: float) -> "PublicRepairCap | None":
        """Return a deadline-bound view sharing this cap's repair evidence.

        The inner admission owns refusal and admitted-call accounting. If it
        cannot supply a distinct deadline view, the caller keeps the legacy
        path instead of applying a wider bound to the original admission.
        """
        widen = getattr(self._inner, "with_deadline", None)
        if not callable(widen):
            return None
        view = widen(float(deadline))
        if view is None or view is self._inner:
            return None
        bounded = PublicRepairCap(view, self._exhausted, attempts=self._attempts)
        bounded.capped = self.capped
        return bounded

    def admit(self, stage: str) -> Any:
        match = _PUBLIC_ATTEMPT.search(stage)
        if match is not None and int(match.group(1)) > self._attempts:
            self.capped.append(stage)
            raise self._exhausted(
                f"public verification repair cap ({self._attempts} attempts) reached before {stage}; "
                "the stage is degraded to unavailable"
            )
        return self._inner.admit(stage)

    def try_admit_optional(self, stage: str) -> Any:
        """Forward an atomic optional reservation without a shared refusal.

        The repair cap is a local scheduling policy. When it refuses, the call
        is skipped exactly like an inner capacity refusal; it never writes
        ``refused`` on this wrapper or the inner shared admission and never
        appends to the shared mandatory-repair ``capped`` evidence. Successful
        tickets remain the inner object's real tickets and are finished there.
        """
        match = _PUBLIC_ATTEMPT.search(stage)
        if match is not None and int(match.group(1)) > self._attempts:
            return None
        optional = getattr(self._inner, "try_admit_optional", None)
        return optional(stage) if callable(optional) else None

    @property
    def supports_optional_admission(self) -> bool:
        """Expose whether the wrapped admission can reserve an optional call.

        ``try_admit_optional`` exists unconditionally for wrapper composition,
        so callers must not treat its mere presence as inner capability.
        """
        return callable(getattr(self._inner, "try_admit_optional", None))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @property
    def refused(self) -> str | None:
        # Read-only delegation prevents the wrapper's __getattr__ from growing
        # a shadow attribute that hides another lane's real refusal.
        return getattr(self._inner, "refused", None)


class NativeArtifacts:
    def __init__(self, pact_package: str, clarification_package: str) -> None:
        self._evidence = importlib.import_module(f"{pact_package}.long_horizon_evidence")
        self._store = importlib.import_module(f"{clarification_package}.artifacts").ClarificationArtifactStore
        self.exhausted = importlib.import_module(f"{clarification_package}.budget").SideCallBudgetExhausted
        self.stopped = self._evidence.ClarificationStopped
        self._snapshot_resources = SnapshotResources()

    def configure_snapshot_resources(self, *, max_total_bytes: int) -> None:
        self._snapshot_resources = SnapshotResources(max_total_bytes)

    def create_store(self, session_dir: Path) -> Any:
        return self._store(session_dir, 1)

    def stage_record(self, **kwargs: Any) -> Any:
        return native_stage_record(self._evidence, self._snapshot_resources, **kwargs)

    def evidence_checkpoint(self, **kwargs: Any) -> Any:
        return self._evidence.evidence_checkpoint(**kwargs)

    def load_stage_snapshot(self, output: Path, record: dict[str, object]) -> Any:
        return self._evidence.load_stage_snapshot(output, record)

    def read_clarification_bundle(self, turn_root: Path, *, original_task: str) -> Any:
        return self._evidence.read_clarification_bundle(turn_root, original_task=original_task)

    def make_admission(self, budget: Any, **kwargs: Any) -> Any:
        return self._evidence.BenchSideCallAdmission(budget, **kwargs)


class NativeClarification(SideCalls):
    capabilities = Capabilities(True, True, True, True)
    verification_strategy = "frozen-public-checks"
    resume_completed_planning = False
    # A native plugin opts in only when its worker and native model support
    # independent per-criterion output directories. The generic plugins keep
    # the original serial path.
    public_criterion_concurrency = 1
    _public_evidence_unavailable = ()

    @property
    def requires_complete_public_review(self) -> bool:
        """True only for the real native suite path with generated public checks.

        An explicit ``--verify`` command and every non-frozen verification
        profile keep their pre-change optional public-verification behavior.
        """
        args = getattr(self, "_side_args", None)
        return (
            self.public_criterion_concurrency > 1
            and self.resume_completed_planning
            and getattr(self, "_runner_factory", None) is None
            and getattr(args, "workflow", None) == "suite"
            and getattr(args, "verify_command", None) is None
            and self.verification_strategy == "frozen-public-checks"
        )

    def __init__(self, pact_package: str, clarification_package: str, runner_factory: Callable | None) -> None:
        super().__init__()
        self.artifacts = NativeArtifacts(pact_package, clarification_package)
        self._service_module = importlib.import_module(f"{clarification_package}.service")
        self._service = self._service_module.ClarificationService
        self._types = importlib.import_module(f"{clarification_package}.types")
        native_model = importlib.import_module(f"{clarification_package}.model")
        self._public_evidence_unavailable = getattr(native_model, "PublicEvidenceUnavailable", ())
        self._revision = importlib.import_module(f"{clarification_package}.types").RequirementRevision
        self._runner_factory = runner_factory
        self._planning_call_managers = {}
        self._active_clarification: asyncio.Task | None = None
        self.public_verification_degradation: dict[str, Any] | None = None

    async def planning_runner(self, context: ClarificationContext, original_task: str):
        use_cache = (
            self.resume_completed_planning and self._runner_factory is None and self._side_args.workflow == "suite"
        )
        if use_cache:
            # Validate the captured native object before default_runner can
            # report an expired window. Mutation must retain integrity priority.
            validator = importlib.import_module(self._types.__package__ + ".event_evidence").validate_model_view
            integrity_error = importlib.import_module(self._types.__package__ + ".budget").SideCallIntegrityError
            try:
                await asyncio.to_thread(validator, context.snapshot)
            except integrity_error as exc:
                raise PlanningCheckpointError("planning checkpoint frozen source changed") from exc
        runner = self._runner_factory(context) if self._runner_factory else self.default_runner(context)
        if not use_cache:
            return runner
        from ..side_calls import view_identity
        from .native_checkpoint import NativeStageRunner

        snapshot_identity = await asyncio.to_thread(view_identity, context.snapshot)
        native_modules = [
            importlib.import_module(self._types.__package__ + "." + name)
            for name in (
                "types",
                "service",
                "model",
                "verification",
                "public_checkpoint",
                "validation",
                "prompts",
                "event_evidence",
                "evidence",
            )
        ]
        from ..planning_calls import PlanningCalls

        code_paths = (
            Path(inspect.getfile(PlanningCalls)),
            Path(__file__),
            Path(inspect.getfile(type(runner))),
            Path(inspect.getfile(PlanningCheckpoint)),
            Path(inspect.getfile(view_identity)),
            *(Path(module.__file__) for module in native_modules),
        )
        checkpoint = PlanningCheckpoint(
            context.session_dir,
            {
                "protocol": "native-completed-planning/v1",
                "plugin": self.spec.id,
                "execution": self._side_binding.fingerprint,
                "configuration": self.configuration(self._side_args.profile_name),
                "evidence_configuration": self.evidence_configuration(),
                "original_task_sha256": hashlib.sha256(original_task.encode()).hexdigest(),
                "s0_identity": snapshot_identity,
                "snapshot_manifest_hash": context.snapshot.manifest_hash,
                "native_runtime_evidence": runner.runtime_evidence,
                "implementation": {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in code_paths},
                "wrapper_sha256": hashlib.sha256(Path(inspect.getfile(NativeStageRunner)).read_bytes()).hexdigest(),
            },
            max_bytes=scaled(16 * 1024 * 1024),
        )
        verification = importlib.import_module(self._types.__package__ + ".verification").PublicVerification
        store = importlib.import_module(self._types.__package__ + ".public_checkpoint").PublicCriterionStore
        # Match the pinned native producer's supported actual identity: binary
        # and config bytes always bind, while source_commit is optional.
        actual_worker_identity = {
            "worker_type": type(self._worker).__module__ + "." + type(self._worker).__qualname__,
            "binary_sha256": self._side_binding.summary["binary_sha256"],
            "config_template_sha256": self._side_binding.summary["config_template_sha256"],
        }
        source_commit = self._side_binding.summary.get("source_commit")
        if source_commit:
            actual_worker_identity["source_commit"] = source_commit
        wrapped = NativeStageRunner(
            runner=runner,
            checkpoint=checkpoint,
            context=context,
            types=self._types,
            verification=verification,
            store_type=store,
            validate_pair=self._service_module.validate_pact_runtime_input,
            stopped=self.artifacts.stopped,
            exhausted=self.artifacts.exhausted,
            abort=self._side_context["abort"],
            snapshot_identity=snapshot_identity,
            expected_worker_identity={
                "declared": {"scope": "own-work-stages/v1", "work_scope": str(context.session_dir.absolute())},
                "actual": actual_worker_identity,
                "read_only": True,
                "investigation_tool_policy": "configured",
                "synthesis_tool_policy": "none",
            },
            # Only the real Jiuwen suite cache path with generated public
            # checks opts in. Explicit --verify and non-frozen profiles keep
            # the historical serial runner.
            public_runner_factory=(
                (lambda: self.default_runner(context))
                if use_cache and self.public_criterion_concurrency > 1 and self.requires_complete_public_review
                else None
            ),
            public_concurrency=(
                self.public_criterion_concurrency
                if use_cache and self.requires_complete_public_review
                else 1
            ),
            register_calls=self._register_planning_calls,
        )
        key = self._planning_call_key(context.session_dir, checkpoint.binding)
        if key in self._planning_call_managers:
            wrapped.calls = self._planning_call_managers[key]
        else:
            self._planning_call_managers[key] = wrapped.calls
        return wrapped

    @staticmethod
    def _planning_call_key(session_dir: Path, binding: str, lane: str | None = None) -> tuple:
        key = (str(Path(session_dir).absolute()), binding)
        return key if lane is None else (*key, lane)

    def _register_planning_calls(
        self, session_dir: Path, binding: str, manager: Any, lane: str | None = None
    ) -> Callable[[], None] | None:
        """Register one manager under its explicit ownership lane.

        Ordinary planning managers keep the historical first-writer semantics so
        a resumed invocation reuses the same logical manager. A public-review
        manager is scoped to one invocation and replaces any previous lane
        binding; the returned cleanup removes only that same live mapping.
        """
        if lane is None:
            key = self._planning_call_key(session_dir, binding)
            self._planning_call_managers.setdefault(key, manager)
            return None
        key = self._planning_call_key(session_dir, binding, lane)
        self._planning_call_managers[key] = manager

        def unregister() -> None:
            if self._planning_call_managers.get(key) is manager:
                self._planning_call_managers.pop(key, None)

        return unregister

    async def control_planning_call(self, command):
        matches = [
            manager
            for manager in self._planning_call_managers.values()
            if manager.binding == command["binding"] and command["call_id"] in manager.active
        ]
        if len(matches) != 1:
            raise PlanningCheckpointError("planning call identity is absent or ambiguous")
        return await matches[0].control(command)

    async def frozen_input_options(self, runner, original_task):
        from .native_checkpoint import NativeStageRunner

        if (
            isinstance(runner, NativeStageRunner)
            and self._types.__package__ == "jiuwenswarm.long_horizon.clarification"
        ):
            return {"base_evidence": await runner.frozen_base_evidence(original_task)}
        return {}

    def degraded_clarification(self, reason: str):
        return self._types.ClarificationResult(
            strategy_version=self._service_module.STRATEGY_VERSION,
            revision=1,
            delta="",
            selection=self._types.ClarificationSelection(),
            status="degraded",
            empty_reason="clarification_failed",
            warnings=("bounded planning: " + reason,),
        )

    async def generate_pact_input(
        self, context: ClarificationContext, result: Any, original_task: str, *, hints: str
    ) -> dict[str, Any]:
        # Call-local progress only; a previous attempt or trial cannot leak a
        # review-started/partial marker into this preparation.
        clear_public_review()
        wants_verification = (
            self._side_args.verify_command is None and self.verification_strategy == "frozen-public-checks"
        )
        cap = None
        if wants_verification:
            cap = PublicRepairCap(context.admission, self.artifacts.exhausted, attempts=PUBLIC_VERIFICATION_ATTEMPTS)
            context = replace(context, admission=cap)
        runner = await self.planning_runner(context, original_task)
        self._active_clarification = asyncio.current_task()
        try:
            input_options = await self.frozen_input_options(runner, original_task)
            revision = self._revision(number=1, messages=(original_task,))
            # The Goal Contract and Initial Plan are generated and validated
            # first; public verification is a separate optional stage below.
            pair, _usage = await self._service(runner).generate_pact_input(
                result=result,
                revision=revision,
                background="",
                snapshot=context.snapshot,
                localization_hints=hints,
                **input_options,
                generate_public_verification=False,
            )
            payload = {
                "goal_contract": pair.goal_contract.model_dump(mode="json", by_alias=True),
                "initial_plan": pair.initial_plan.model_dump(mode="json", by_alias=True),
            }
            if wants_verification:
                payload["public_verification"] = await self._bounded_public_verification(
                    runner, context, cap, revision, result, pair
                )
            elif self.verification_strategy == "candidate-review":
                payload["public_verification"] = {
                    "status": "unavailable",
                    "reason": "Deferred until P1 exists: independent Reviewer must propose public behavioral "
                    "checks against the actual candidate. Process obligations need trajectory evidence; "
                    "unobservable obligations stay explicitly unverified. Only Harbor supplies an independent score.",
                    "checks": [],
                }
            return payload
        finally:
            self._active_clarification = None

    def _integrity_errors(self) -> tuple[type[BaseException], ...]:
        errors: list[type[BaseException]] = [
            SideCallIntegrityError,
            NonDegradableIntegrityError,
            self.artifacts.stopped,
        ]
        package = getattr(getattr(self, "_types", None), "__package__", None)
        if package:
            native = getattr(  # Native package boundary: not every agent defines it.
                importlib.import_module(package + ".budget"), "SideCallIntegrityError", None
            )
            if isinstance(native, type):
                errors.append(native)
        return tuple(errors)

    def _review_progress(self, runner, prompt, criteria, base, *, entered: bool) -> PublicReviewProgress:
        completed: tuple[str, ...] = ()
        probe = getattr(runner, "public_review_progress", None)
        if callable(probe):
            try:
                completed = tuple(probe(prompt, criteria))
            except PlanningCheckpointError:
                raise
            except (OSError, ValueError, TypeError):
                completed = ()
        if not completed:
            completed = tuple(getattr(runner, "public_review_completed", ()) or ())
        metrics = getattr(runner, "public_supplement_metrics", None)
        if not isinstance(metrics, dict):
            metrics = getattr(getattr(runner, "runner", None), "public_supplement_metrics", None)
        metrics = metrics if isinstance(metrics, dict) else {}
        attempts = metrics.get("attempts")
        new_files = metrics.get("new_files")
        return replace(
            base,
            started=entered or bool(completed),
            completed_criteria=completed,
            supplement_attempts=attempts if type(attempts) is int and attempts >= 0 else 0,
            supplement_new_files=new_files if type(new_files) is int and new_files >= 0 else 0,
            completed_count=len(completed),
            required_count=len(criteria),
        )

    @staticmethod
    def _worker_failure_cause(exc: BaseException) -> str | None:
        """Classify only a genuine imported native WorkerError subtype.

        Dynamic ``code``, message text and a class-name look-alike are not
        evidence. The bare base and inherited execution subclasses are ordered
        explicitly; an unknown worker shape stays unknown.

        The additive cause is only safe when ``mark_public_failure``'s selector
        also picks this same outer instance. A WorkerError that wraps a
        previously indexed unrelated leaf would otherwise write ``worker_*``
        onto that inner original criterion. Such an ambiguous chain stays
        unknown instead.
        """
        from jiuwenswarm.long_horizon.worker import (
            WorkerBudgetExhaustedError,
            WorkerConfigurationError,
            WorkerError,
            WorkerExecutionError,
            WorkerProtocolError,
            WorkerTimeoutError,
        )

        if not isinstance(exc, WorkerError) or not public_failure_selects_self(exc):
            return None
        if isinstance(exc, WorkerTimeoutError):
            return "worker_timeout"
        if isinstance(exc, WorkerBudgetExhaustedError):
            return "worker_budget"
        if isinstance(exc, WorkerProtocolError):
            return "worker_protocol"
        if isinstance(exc, WorkerConfigurationError):
            return "worker_configuration"
        if isinstance(exc, WorkerExecutionError):
            return "worker_execution"
        return None

    @staticmethod
    def _supplement_decision(
        runner: Any, criteria: tuple, index: int | None, phase: str,
    ) -> str | None:
        """Read the selected criterion's decision from its owning child model.

        This is a read-only diagnostic lookup: it adds no admission/projection
        call, never inspects sibling decisions and is omitted whenever the
        selected criterion or phase is unknown. A malformed or opaque value is
        dropped rather than exposed.
        """
        if index is None or type(index) is not int or not (1 <= index <= len(criteria)):
            return None
        if phase not in {"generation", "review"}:
            return None
        criterion_id = getattr(criteria[index - 1], "id", None)
        if type(criterion_id) is not str:
            return None
        probe = getattr(runner, "public_supplement_decision", None)
        if not callable(probe):
            return None
        try:
            decision = probe(criterion_id, phase)
        except Exception:  # Diagnostic only: never change the invocation outcome.
            return None
        return decision if type(decision) is str and decision in PUBLIC_SUPPLEMENT_DECISIONS else None

    @staticmethod
    def _reviewed_public_checks(runner: Any, prompt: str, criteria: tuple) -> tuple[dict[str, Any], ...]:
        """Read the reviewed checks that survive an incomplete review; never raise.

        What the controller does with them is optional. A runner without the
        reader, a checkpoint that no longer proves itself or an unreadable
        store therefore yields no check instead of changing how the review
        closes.
        """
        reader = getattr(runner, "reviewed_public_checks", None)
        if not callable(reader):
            return ()
        try:
            return tuple(reader(prompt, criteria))
        except (PlanningCheckpointError, OSError, ValueError, TypeError):
            return ()

    def _recoverable_public_review(
        self,
        runner,
        context: ClarificationContext,
        prompt: str,
        criteria: tuple,
        base: PublicReviewProgress,
        *,
        entered: bool,
        reason: str,
        detail: str,
        degradation: dict[str, Any],
        failure: BaseException | None = None,
        timer_owner: str | None = None,
    ) -> None:
        progress = self._review_progress(runner, prompt, criteria, base, entered=entered)
        phase, stop_class, index = public_failure_metadata(failure)
        cause = public_failure_cause(failure)
        decision = self._supplement_decision(runner, criteria, index, phase)
        criterion_id = None
        if index is not None and 1 <= index <= len(criteria):
            candidate = getattr(criteria[index - 1], "id", None)
            if isinstance(candidate, str) and candidate:
                criterion_id = candidate
        degradation = {
            **degradation,
            "criterion_index": index,
            "phase": phase,
            "stop_class": stop_class,
            "supplement_attempts": progress.supplement_attempts,
            "supplement_new_files": progress.supplement_new_files,
            "completed_count": progress.completed_count if progress.completed_count is not None else len(progress.completed_criteria),
            "required_count": progress.required_count if progress.required_count is not None else len(progress.required_criteria),
        }
        if cause is not None:
            degradation["cause"] = cause
        if decision is not None:
            degradation["supplement_decision"] = decision
        progress = replace(
            progress,
            reason=reason,
            detail=detail,
            refused=bool(getattr(context.admission, "refused", None)),
            degradation=degradation,
            criterion_index=index,
            criterion_id=criterion_id,
            phase=phase,
            stop_class=stop_class,
            cause=cause,
            supplement_decision=decision,
            completed_count=degradation["completed_count"],
            required_count=degradation["required_count"],
            timer_owner=timer_owner,
            reviewed_checks=self._reviewed_public_checks(runner, prompt, criteria),
        )
        set_public_review(progress)
        self.public_verification_degradation = degradation
        raise recoverable_public_review_error(self.artifacts.exhausted, progress)

    async def _cancel_and_join(self, task: asyncio.Task) -> bool:
        """Cancel a review task, join it, and report caller cancellation.

        The child's own cancellation must not be mistaken for the caller's.
        Waiting for the child's cleanup also must not swallow the caller's
        cancellation request; each later caller cancellation is forwarded to a
        child that absorbed the first one, so the join never orphans it. The
        child is always joined before returning.

        A native child that never observes cancellation is a process-level
        liveness problem for its backend. This helper deliberately does not
        replace the executor or install a second clock; cooperative children
        must finish their cleanup after a forwarded cancellation.
        """
        task.cancel()
        current = asyncio.current_task()
        caller_cancelled = bool(current is not None and current.cancelling())
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:
                caller_cancelled = True
                if not task.done():
                    # The first cancellation may have been absorbed while the
                    # child was cleaning up. The later caller cancellation must
                    # still reach it instead of leaving it running unobserved.
                    task.cancel()
        return caller_cancelled

    def _join_boundary_outcome(
        self,
        task: asyncio.Task,
        caller_cancelled: bool,
        *,
        unchanged: BaseException,
    ) -> Any:
        """Resolve one timer boundary after its still-running child is joined.

        A task that had already finished before the boundary returns through
        the earlier terminal checks and never reaches this helper. If a caller
        cancellation arrived during the join, it wins over a normal return or
        an ordinary child failure; a genuine integrity failure is preserved.
        """
        if caller_cancelled:
            if not task.cancelled():
                error = task.exception()
                if error is not None and isinstance(error, self._integrity_errors()):
                    raise error
            raise asyncio.CancelledError()
        if not task.cancelled():
            return task.result()
        raise unchanged

    async def _watch_public_review(
        self,
        runner: Any,
        prompt: str,
        criteria: tuple,
        *,
        window: Any,
        clock: Callable[[], float],
    ) -> Any:
        """Let one productive review task finish under successive slices.

        The review is never restarted. At each boundary the set of exact
        public-source-bound criterion checkpoints must be a strict superset of
        the previous boundary's set; otherwise the original no-progress timeout
        wins. The already-running task is allowed to cross boundaries only up to
        the one absolute ceiling. A completed task result or failure wins unless
        the caller cancels while the boundary join is still running; that caller
        cancellation wins over ordinary child outcomes, while a genuine
        integrity failure is never hidden.
        """
        try:
            margin = float(PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS)
            boundary = float(window.soft_deadline) - margin
            ceiling = float(window.ceiling)
            slice_seconds = max(0.0, float(window.slice_seconds))
        except (AttributeError, TypeError, ValueError):
            raise PlanningWindowElapsed("unknown") from None

        def probe() -> set[str]:
            method = getattr(runner, "public_review_progress", None)
            if not callable(method):
                return set()
            return set(method(prompt, criteria, validated=True))

        previous = probe()
        task = asyncio.create_task(
            runner.generate_public_verification(prompt, acceptance_criteria=criteria)
        )
        outcome: BaseException | None = None
        try:
            while True:
                if task.done():
                    return task.result()
                remaining = boundary - clock()
                if remaining > 0:
                    done, _ = await asyncio.wait({task}, timeout=remaining)
                    if task in done:
                        return task.result()
                if self._side_context["abort"].is_set():
                    caller_cancelled = await self._cancel_and_join(task)
                    if not task.cancelled():
                        error = task.exception()
                        if error is not None and isinstance(error, self._integrity_errors()):
                            raise error
                    if caller_cancelled:
                        raise asyncio.CancelledError()
                    raise self.artifacts.stopped("planning checkpoint invocation stopped")
                current = probe()
                if task.done():
                    # A real result/failure that completed during the probe wins.
                    return task.result()
                if current > previous:
                    previous = current
                    next_boundary = min(ceiling, boundary + slice_seconds)
                    if next_boundary <= boundary:
                        caller_cancelled = await self._cancel_and_join(task)
                        return self._join_boundary_outcome(
                            task,
                            caller_cancelled,
                            unchanged=PlanningWindowElapsed(window.owner),
                        )
                    boundary = next_boundary
                    continue
                caller_cancelled = await self._cancel_and_join(task)
                return self._join_boundary_outcome(
                    task,
                    caller_cancelled,
                    unchanged=PlanningWindowElapsed(window.owner),
                )
        except BaseException as exc:
            outcome = exc
            raise
        finally:
            if not task.done():
                caller_cancelled = await self._cancel_and_join(task)
                if not task.cancelled():
                    error = task.exception()
                    if (
                        error is not None
                        and isinstance(error, self._integrity_errors())
                        and not isinstance(outcome, self._integrity_errors())
                    ):
                        raise error
                if caller_cancelled and not isinstance(outcome, asyncio.CancelledError):
                    if not isinstance(outcome, self._integrity_errors()):
                        raise asyncio.CancelledError()

    async def _bounded_public_verification(
        self, runner: Any, context: ClarificationContext, cap: PublicRepairCap, revision: Any, result: Any, pair: Any
    ) -> dict[str, Any]:
        """Run one review, then drop its scoped factory/deadline/manager.

        The inner path configures that scope before the first invocation. This
        wrapper owns the final restore even when setup or the invocation
        returns, raises or is cancelled, so a later ordinary planning call can
        never inherit the strict-review ceiling.
        """
        try:
            return await self._bounded_public_verification_inner(runner, context, cap, revision, result, pair)
        finally:
            restore = getattr(runner, "restore_review", None)
            if callable(restore):
                restore()

    async def _bounded_public_verification_inner(
        self, runner: Any, context: ClarificationContext, cap: PublicRepairCap, revision: Any, result: Any, pair: Any
    ) -> dict[str, Any]:
        """Generate public checks, or record why they are unavailable; never invent one."""
        criteria = tuple(pair.goal_contract.acceptance_criteria)
        # Both native generation and independent review receive this context.
        prompt = (
            "Original requirement:\n"
            + revision.rendered
            + "\n\nValidated clarification:\n"
            + result.delta
            + "\n\nGoal Contract:\n"
            + pair.goal_contract.model_dump_json(by_alias=True)
            + "\n\nInitial Plan:\n"
            + pair.initial_plan.model_dump_json(by_alias=True)
            + "\n\nFor process criteria, verify the actions and timing the public requirement specifies. "
            "A PACT checkpoint can commit several successive edits together. A shared commit leaves their "
            "relative order unknown. Require separate commits only when the public requirement explicitly "
            "requires them. For a required sequence of actions, use ordered public evidence available to the "
            "check at execution, such as a public activity log recording both actions. Document layout alone "
            "does not establish when the actions occurred. If the requirement only asks for a record, check "
            "its contents. If a required sequence cannot be established, report unavailable and identify "
            "the missing evidence."
            + CONFIRMED_BEHAVIOR_CHECK
            + regression_review_hint(getattr(self._side_args, "external_regression_context", ""))
        )
        # A parallel native full review is all-or-nothing. It may degrade to an
        # explicit unavailable result only for a serial/optional verifier.
        complete_review_required = (
            self.requires_complete_public_review
            and getattr(runner, "public_concurrency", 1) > 1
            and getattr(runner, "public_runner_factory", None) is not None
        )
        window = getattr(context, "planning_window", None)
        clock = getattr(context, "clock", time.time)
        watchdog = bool(
            complete_review_required
            and window is not None
            and callable(getattr(runner, "configure_review", None))
            and float(window.ceiling) > float(window.soft_deadline)
            and float(window.soft_deadline) - clock() > PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS
        )
        review_cap: PublicRepairCap | None = None
        if watchdog:
            widen = getattr(cap, "with_deadline", None)
            review_cap = widen(float(window.ceiling)) if callable(widen) else None
            if not isinstance(review_cap, PublicRepairCap):
                # Without a compatible deadline view the original admission and
                # its soft bound remain authoritative.
                review_cap = None
                watchdog = False
        admitted_deadline = float(window.ceiling) if watchdog else context.deadline
        remaining = None
        if admitted_deadline is not None:
            remaining = float(admitted_deadline) - clock() - PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS
        if watchdog and review_cap is not None:
            # Only the strict-review stage gets a nested admission sized to the
            # ceiling. The watchdog enforces the original soft boundary on the
            # same in-flight task, and pre-public callers keep the soft bound.
            review_context = replace(
                context,
                deadline=float(window.ceiling),
                admission=review_cap,
            )
            runner.configure_review(
                window,
                runner_factory=lambda: self.default_runner(review_context),
            )
        base = PublicReviewProgress(
            started=False,
            deadline_unix=admitted_deadline,
            total_seconds=getattr(self._side_args, "budget_seconds", None),
            required_criteria=tuple(criterion.id for criterion in criteria),
        )
        if complete_review_required:
            set_public_review(base)
        reason, detail = "", ""
        transport_stop = None
        model_output_stop = None
        failure: BaseException | None = None
        timer_owner: str | None = None
        if remaining is not None and remaining <= 0:
            reason = "no_time_before_planning_deadline"
        else:
            timeout_scope = None
            try:
                if complete_review_required:
                    set_public_review(replace(base, started=True))
                timeout_scope = asyncio.timeout(remaining)
                async with timeout_scope:
                    if watchdog:
                        verification, _usage = await self._watch_public_review(
                            runner,
                            prompt,
                            criteria,
                            window=window,
                            clock=clock,
                        )
                    else:
                        verification, _usage = await runner.generate_public_verification(
                            prompt, acceptance_criteria=criteria
                        )
                verification.validate_coverage({criterion.id for criterion in criteria})
                payload = verification.model_dump(mode="json", by_alias=True)
                if complete_review_required:
                    set_public_review(
                        replace(
                            base,
                            started=True,
                            completed_criteria=tuple(criterion.id for criterion in criteria),
                        )
                    )
                    payload["requires_complete_review"] = True
                return payload
            except asyncio.CancelledError:
                if complete_review_required:
                    # An outer planning timeout arrives as cancellation. Keep
                    # the call-local progress so the suite can tell this apart
                    # from a timeout before the review stage was entered. A
                    # cancellation/timeout is never attributed to one criterion.
                    set_public_review(self._review_progress(runner, prompt, criteria, base, entered=True))
                raise
            except PlanningWindowElapsed as exc:
                # The implicit planning slice expired without a strictly new
                # validated criterion. This is the only branch that may offer
                # the narrow hosted continuation its remaining safe window.
                failure = mark_public_failure(
                    exc, phase="unknown", stop_class="unknown", clear_index=True,
                )
                reason, detail = "timeout_before_planning_deadline", str(exc)
                timer_owner = exc.public_review_timer_owner
            except NativeArtifactInvalid as exc:
                failure = mark_public_failure(
                    exc, phase="aggregate", stop_class="artifact_invalid",
                    cause="artifact_invalid",
                )
                reason, detail = "invalid_public_verification_artifact", str(exc)
            except PlanningCheckpointError:
                raise
            except Exception as exc:
                if isinstance(exc, self._integrity_errors()):
                    raise
                failure = exc
                detail = f"{type(exc).__name__}: {exc}"
                if capacity_os_error(exc) is not None:
                    reason = "storage_capacity"
                elif isinstance(exc, self._public_evidence_unavailable):
                    reason = "public_evidence_unavailable"
                    mark_public_failure(
                        exc, phase="unknown", stop_class="evidence_unavailable",
                        cause="evidence_unavailable",
                    )
                elif (
                    isinstance(exc, TimeoutError)
                    and timeout_scope is not None
                    and timeout_scope.expired()
                ):
                    # Only the genuine enclosing asyncio timeout outranks a
                    # sibling's repair cap; a lane's own Budget/Timeout keeps
                    # the ordinary cap outcome and ordinal below.
                    reason = "timeout_before_planning_deadline"
                    if watchdog:
                        timer_owner = "ceiling"
                    mark_public_failure(
                        exc, phase="unknown", stop_class="unknown", clear_index=True,
                    )
                elif cap.capped:
                    reason = "repair_cap_reached"
                    # A shared cap is scheduling evidence, not proof that this
                    # leaf's artifact is invalid; keep the legacy tuple only.
                    mark_public_failure(
                        exc, phase="aggregate", stop_class="artifact_invalid",
                    )
                elif isinstance(exc, TimeoutError):
                    # A real timeout is not attributable to one criterion.
                    reason = "timeout_before_planning_deadline"
                    mark_public_failure(
                        exc, phase="unknown", stop_class="unknown", clear_index=True,
                    )
                elif isinstance(exc, OSError):
                    # Permission, path and other filesystem integrity failures
                    # are not volume capacity and must stay fail-closed.
                    raise PlanningCheckpointError("planning checkpoint storage failed") from exc
                elif isinstance(exc, self.artifacts.exhausted):
                    reason = (
                        "trial_budget_refused"
                        if getattr(context.admission, "refused", None)
                        else "native_repair_exhausted"
                    )
                    mark_public_failure(exc, phase="unknown", stop_class="unknown")
                elif isinstance(stop := getattr(exc, "public_model_output_stop", None), PublicModelOutputStop):
                    model_output_stop = stop
                    reason = stop.failure["reason"]
                    detail = f"{stop.failure['stage']}: {stop.failure['field']} repeated {stop.failure['repeat_count']} times"
                    mark_public_failure(
                        exc, phase="aggregate", stop_class="artifact_invalid",
                        cause="receipt_proven_invalid_output",
                    )
                elif isinstance(stop := getattr(exc, "public_transport_stop", None), PublicTransportStop):
                    transport_stop = stop
                    reason = stop.reason
                    terminal = stop.retry_failure or stop.parent
                    detail = f"{terminal['stage']}: {terminal['reason']}"
                    mark_public_failure(
                        exc, phase="aggregate", stop_class="unknown",
                        cause="transport_unavailable",
                    )
                else:
                    reason = "invalid_public_verification_artifact"
                    # Only an actually imported worker subtype adds evidence;
                    # the bare base, look-alikes and generic programming errors
                    # remain unknown.
                    mark_public_failure(
                        exc, phase="unknown", stop_class="unknown",
                        cause=self._worker_failure_cause(exc) or "unknown",
                    )
        degradation = {
            "reason": reason,
            "detail": detail[:1000],
            "capped_stages": list(cap.capped),
            "attempts_per_stage": PUBLIC_VERIFICATION_ATTEMPTS,
        }
        if failure is not None:
            phase, stop_class, index = public_failure_metadata(failure)
            degradation.update({"phase": phase, "stop_class": stop_class, "criterion_index": index})
            cause = public_failure_cause(failure)
            if cause is not None:
                degradation["cause"] = cause
            decision = self._supplement_decision(runner, criteria, index, phase)
            if decision is not None:
                degradation["supplement_decision"] = decision
        if model_output_stop is not None:
            degradation["model_output"] = asdict(model_output_stop)
        if transport_stop is not None:
            degradation["transport"] = asdict(transport_stop)
        if complete_review_required:
            self._recoverable_public_review(
                runner,
                context,
                prompt,
                criteria,
                base,
                entered=reason != "no_time_before_planning_deadline",
                reason=reason,
                detail=detail,
                degradation=degradation,
                failure=failure,
                timer_owner=timer_owner,
            )
        self.public_verification_degradation = degradation
        # Same contract as a profile without a frozen public-check command:
        # no generated checks are registered; Goal Contract and Plan proceed.
        payload = {
            "status": "unavailable",
            "reason": "Generated public verification unavailable (" + reason + "); continuing with the validated "
            "Goal Contract and Initial Plan. No public check was generated or claimed.",
            "checks": [],
            "degradation": self.public_verification_degradation,
        }
        if complete_review_required:
            payload["requires_complete_review"] = True
        return payload

    async def clarify(self, context: ClarificationContext, original_task: str) -> Any:
        runner = await self.planning_runner(context, original_task)
        self._active_clarification = asyncio.current_task()
        try:

            async def invoke():
                input_options = await self.frozen_input_options(runner, original_task)
                value = await self._service(runner).clarify(
                    revision=self._revision(number=1, messages=(original_task,)),
                    background="",
                    snapshot=context.snapshot,
                    **input_options,
                )
                return value, {"native_usage": list(value.usage_details)}

            from .native_checkpoint import NativeStageRunner

            if not isinstance(runner, NativeStageRunner):
                return (await invoke())[0]

            def valid(value):
                service = self._service_module
                if value.status != "completed" or len(value.proposals) < service.MIN_VALID_PROPOSALS:
                    raise ValueError("clarification did not pass the native service")
                indices = value.proposal_sample_indices
                if len(indices) != len(value.proposals) or len(set(indices)) != len(indices):
                    raise ValueError("proposal provenance indices invalid")
                investigations = {row.sample_index: row for row in value.investigations}
                if len(investigations) != len(value.investigations):
                    raise ValueError("duplicate proposal investigation")
                for index in indices:
                    row = investigations.get(index)
                    if (
                        row is None
                        or row.status != "completed"
                        or row.coverage_status != "sufficient"
                        or row.coverage_errors
                        or row.validation_errors
                    ):
                        raise ValueError("clarification contains an unvalidated proposal")

                candidates = service._candidate_map(value.proposals)
                if candidates:
                    decision = value.raw_selection
                    if not isinstance(decision, self._types.ClarificationSelectorDecision) or service._selector_errors(
                        decision, candidates
                    ):
                        raise ValueError("clarification lacks a validated selector decision")
                    selected = service._materialize_selection(decision, candidates)
                    expected = service.sanitize_selection(original_task, selected)
                else:
                    if value.raw_selection is not None:
                        raise ValueError("unexpected selector decision for an empty candidate set")
                    expected = self._types.ClarificationSelection()
                if value.selection != expected or value.delta != service.render_delta(expected):
                    raise ValueError("clarification result does not match the validated selection")

            value, usage = await runner.cached(
                "completed-clarification", original_task, self._types.ClarificationResult, invoke, valid
            )
            return value if usage else replace(value, usage_details=(), elapsed_seconds=0.0)
        finally:
            self._active_clarification = None

    async def cancel(self) -> None:
        task = self._active_clarification
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        await self._cancel_side_calls()

    def default_runner(self, context: ClarificationContext) -> Any:
        raise NotImplementedError
