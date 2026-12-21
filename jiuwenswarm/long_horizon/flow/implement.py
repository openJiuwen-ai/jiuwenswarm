# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Coding stages: P0 draft, P1 repair and review-driven rework.

Every coding stage is one native SwarmFlow worker rooted at the user's project
with the full tool surface (the Team Code teammate tools). After the worker
returns -- completed, failed or timed out -- the project is captured as a new
candidate, so the run always knows what the worker left behind.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

from jiuwenswarm.long_horizon.flow.protocol import milestone_ready, review_ready
from jiuwenswarm.long_horizon.flow.process_evidence import capture_coding_evidence, evidence_plan
from jiuwenswarm.long_horizon.flow.prompts import command_receipt_guidance
from jiuwenswarm.long_horizon.flow.run import LHRun, facade
from jiuwenswarm.long_horizon.guidance import worker_evidence_guidance
from jiuwenswarm.long_horizon.host.context import ROLE_TURN_SECONDS
from jiuwenswarm.long_horizon.host.scope import POLICY_FULL, CallRecord, scoped_agent
from jiuwenswarm.long_horizon.host.workspace import Candidate, changed_paths
from jiuwenswarm.long_horizon.pact.prompts import build_runtime_handoff_instructions

MIN_DRAFT_RETRY_SECONDS = 60.0

_RECOVERY = {
    "en": (
        "The last coding response reached the output limit. Resume from the files on disk. "
        "Use a tool now to check the latest edit or measure one specific problem. "
        "Choose one small change based on that evidence. Save it, run the smallest relevant check, "
        "and use the result to choose the next step. Repeat this cycle within the original budget. "
        "Do not work out the whole solution before acting or replay incomplete tool arguments. "
        "Preserve useful changes and all acceptance criteria. Report verified progress and unfinished work."
    ),
    "cn": (
        "上一次编码响应达到输出上限。请从磁盘上的现有文件继续，先用工具核实最近的修改或测量一个具体问题。"
        "根据结果选一个小改动，写入文件，运行最小相关检查，再根据结果决定下一步。在原预算内重复这个过程。"
        "不要等到推演完整个方案才动手，也不要重放残缺的工具参数。保留已有的有效修改和全部验收标准，"
        "交接时说明已验证的进展和尚未完成的工作。"
    ),
}


def truncation_source(run: LHRun) -> str | None:
    """Bind L1 only to the last stopped worker and its unchanged checkpoint identity."""
    failure = run.last_coding_failure
    if (not run.worker_output_missing or not failure or failure.get("status") != "failed"
            or failure.get("reason") != "length" or failure.get("finish_reason") not in ("length", "max_tokens")
            or not failure.get("worker_started") or not failure.get("worker_stopped")
            or run.latest is None or not run.latest.commit or run.latest.commit != failure.get("commit")
            or run.scene_unsaved or run.pending_restore or run.resume_drift or run.project_drift or run.external_changes):
        return None
    return failure.get("call_id")


def coding_budget_exhausted() -> bool:
    """Honor the native ledger when the workflow provider exposes one."""
    try:
        tokens = facade().budget.remaining()
    except AttributeError:
        return False
    return tokens is not None and tokens <= 0


@dataclass
class CodingOutcome:
    """Result of one coding stage.

    Attributes:
        stage: Stage name (``p0``, ``p1``, ``r<n>`` ...).
        status: ``completed`` / ``failed`` / ``timeout`` / ``skipped``, or
            ``interrupted`` (a resumed run kept the partial changes).
        candidate: The candidate saved after the worker (``None`` if skipped).
        text: The worker's final reply ('' when it failed).
        ready: The worker flagged the full task ready for acceptance.
        milestone: The worker flagged an intermediate milestone.
        changed: Whether the candidate differs from the stage's input.
    """

    stage: str
    status: str
    candidate: Candidate | None
    text: str = ""
    ready: bool = False
    milestone: bool = False
    changed: bool = False


def contract_block(run: LHRun) -> str:
    """The authoritative requirement block (plus unverified Leader context)."""
    contract = json.dumps(run.contract, ensure_ascii=False, indent=2)
    if run.language == "cn":
        return (f"原始需求：\n{contract}\n"
                + (f"Leader 提供的上下文（未经核实的提示，不是需求）：\n{run.notes}\n" if run.notes else ""))
    return (f"Original requirement:\n{contract}\n"
            + (f"Leader context (unverified hints, not requirements):\n{run.notes}\n" if run.notes else ""))


_P0_TEXT = {
    "en": {
        "first": ("Implement the task below in this project. This is the first implementation draft; later stages "
                  "clarify the requirement, plan, add public checks and review your result. "),
        "retry": ("Re-check the task against the existing project before editing. This is one additional "
                  "implementation draft after the previous completed turn left the project exactly equal to its "
                  "starting state. Inspect the current files first: if the project already satisfies the original "
                  "requirement, make no change and explain the evidence; an already-correct tree is legitimate. "
                  "Otherwise implement only the requested behavior and leave working code alone. "),
        "body": ("The original requirement below is authoritative. The user is not available during this stage; "
                 "document uncertainty without inventing an answer or weakening the task. Keep all changes in this "
                 "project directory. When the full task is ready for independent acceptance, optionally put "
                 "PACT_REVIEW_READY on its own line. For an intermediate functional milestone, optionally put "
                 "PACT_MILESTONE_READY on its own line. Both hints are advisory; their absence is valid.\n\n"),
    },
    "cn": {
        "first": "在本项目中实现下面的任务。这是第一版实现草稿；后续阶段会澄清需求、制定计划、补充公开检查并评审你的结果。",
        "retry": ("修改之前，先对照现有项目重新核查任务。上一轮已完成的草稿让项目与初始状态完全一致，这是追加的一版实现"
                  "草稿。先查看当前文件：如果项目已经满足原始需求，就不做改动并说明证据，本来就正确的代码是合理结果；"
                  "否则只实现所要求的行为，不要改动正常工作的代码。"),
        "body": ("下面的原始需求是权威依据。本阶段用户不在场；如实记录不确定之处，不要编造答案，也不要削弱任务。所有改动"
                 "都限定在本项目目录内。整个任务可以交给独立验收时，可以单独一行写 PACT_REVIEW_READY；对于中间的功能"
                 "里程碑，可以单独一行写 PACT_MILESTONE_READY。这两个提示都是建议性的，不写也有效。\n\n"),
    },
}


def p0_prompt(run: LHRun, *, unchanged_draft_retry: bool = False) -> str:
    """The P0 draft prompt (LH ``_p0_prompt`` adapted to a live project)."""
    text = _P0_TEXT["cn" if run.language == "cn" else "en"]
    return (
        text["retry" if unchanged_draft_retry else "first"]
        + text["body"]
        + contract_block(run)
        + "\n" + build_runtime_handoff_instructions(run.language) + worker_evidence_guidance(run.language)
    )


async def _detect_external_change(run: LHRun, stage: str) -> None:
    latest = run.latest
    if latest is None:
        return
    if not await run.ws.project_matches(latest):
        run.external_changes.append({"before_stage": stage, "expected_candidate": latest.name})
        run.note(f"project changed outside the run before {stage}; continuing on the live project")


def _record_output(run: LHRun, stage: str, candidate: Candidate, before: Candidate | None,
                   call: CallRecord, status: str, text: str, changed: bool) -> None:
    """Keep the checkpoint inspectable without promoting a synthetic summary to a handoff."""
    run.worker_output_missing = status != "completed" or not text.strip()
    run.handoff_commit = "" if run.worker_output_missing else candidate.commit
    run.last_coding_failure = None
    if stage == "p1" or stage.startswith("r"):
        if run.worker_output_missing and not changed:
            run.unchanged_worker_failures += 1
        else:
            run.unchanged_worker_failures = 0
    if run.worker_output_missing:
        reason = "stage_timeout" if status == "timeout" else call.failure_reason or "unknown"
        requests = call.attempts[-1]["requests"] if call.attempts else []
        terminal = requests[-1] if requests else {}
        delta = changed_paths(before, candidate) if before else {}
        run.last_coding_failure = {
            "stage": stage, "status": status, "candidate": candidate.name, "commit": candidate.commit,
            "reason": reason, "changed": changed, "call_id": call.call_id, "builds": call.builds,
            "worker_started": call.worker_started, "worker_stopped": call.worker_stopped,
            "finish_reason": terminal.get("finish_reason") if terminal.get("failed") else None,
        }
        notice = ("宿主记录：本轮没有有效的 Worker 交接。已保存现场，本轮禁止验收。"
                  if run.language == "cn" else
                  "Host record. No usable worker handoff. The checkpoint is partial and cannot be accepted this round.")
        run.last_worker_text = f"{notice}\n{stage} ({reason}) {candidate.commit}\n{json.dumps(delta, ensure_ascii=False)}"
        run.write_json(f"{stage}-failure.json", {**run.last_coding_failure, "paths": delta})
    else:
        run.last_worker_text = text
        run.record_handoff(text, stage=stage)
    run.write_text(f"{stage}.md", run.last_worker_text)


async def run_coding_stage(run: LHRun, *, stage: str, prompt: str, phase: str, label: str,
                           timeout: float | None, expected_base: Candidate | None = None) -> CodingOutcome:
    """Run one coding worker on the project and save the resulting candidate."""
    started = time.monotonic()
    record = run.begin_stage(stage)
    recovery_from = None
    if stage in ("p0-retry", "p1") or (stage.startswith("r") and stage[1:].isdigit()):
        recovery_from = truncation_source(run)
        if recovery_from:
            # Recheck the exact base after planning, even for ordinary rework stages.
            expected_base = expected_base or run.latest
    if timeout is not None and timeout > 0:
        if expected_base is not None:
            if run.latest != expected_base or not await run.ws.project_matches(expected_base):
                run.external_changes.append({"before_stage": stage, "expected_candidate": expected_base.name})
                run.project_drift = True
                run.end_stage(record, "skipped", detail="coding base changed outside this run")
                return CodingOutcome(stage=stage, status="skipped", candidate=None)
        else:
            await _detect_external_change(run, stage)
        timeout = min(ROLE_TURN_SECONDS, timeout - (time.monotonic() - started))
    if timeout is None or timeout <= 0:
        run.end_stage(record, "skipped", detail="no time left before the soft deadline")
        return CodingOutcome(stage=stage, status="skipped", candidate=None)
    before = run.latest
    status = "completed"
    text = ""
    call = CallRecord(run.ctx.next_call_id(stage), stage)
    if recovery_from:
        call.recovery_from = recovery_from
        hint = _RECOVERY["cn" if run.language == "cn" else "en"]
        prompt = f"[OUTPUT_LIMIT_RECOVERY]\n{hint}\n\n{prompt}"
    if run.preparation is not None:
        commands = [row["command"] for row in evidence_plan(run) if row.get("source") == "command"]
        if commands:
            prompt += command_receipt_guidance(run.language) + "\n" + json.dumps(commands, ensure_ascii=False)
    try:
        result, call = await scoped_agent(
            run.ctx, stage=stage, prompt=prompt, root=run.project_dir, policy=POLICY_FULL,
            phase=phase, label=label, timeout=timeout, coding=True, record=call,
        )
    except TimeoutError:
        status = "timeout"
    except Exception as exc:
        # The worker may have changed the project before failing: capture the
        # scene so the report reflects it, then let the run stop.
        await save_failure_scene(run, stage)
        run.end_stage(record, "error", candidate=run.latest.name if run.latest else None,
                      detail=f"{type(exc).__name__}: {str(exc)[:300]}")
        run.checkpoint()
        raise
    else:
        if result is None or (isinstance(result, str) and not result.strip()):
            status = "failed"
        else:
            text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    candidate = await run.ws.save(stage)
    changed = before is None or before.tree != candidate.tree
    run.worker_turns += 1
    _record_output(run, stage, candidate, before, call, status, text, changed)
    capture_coding_evidence(run, candidate, call)
    outcome = CodingOutcome(
        stage=stage, status=status, candidate=candidate, text=text,
        ready=status == "completed" and review_ready(text),
        milestone=status == "completed" and milestone_ready(text),
        changed=changed,
    )
    run.ready, run.milestone_ready = outcome.ready, outcome.milestone
    run.end_stage(record, status, candidate=candidate.name,
                  detail="" if changed else "candidate equals the stage input")
    run.checkpoint()
    return outcome


async def save_failure_scene(run: LHRun, stage: str) -> bool:
    """Capture the live project after a failed stage; ``False`` when it could not be saved."""
    workspace = run.workspace
    if workspace is None or workspace.s0 is None:
        return False
    try:
        latest = workspace.latest
        if latest is not None and await workspace.project_matches(latest):
            return True
        name = f"{stage}-failure"
        suffix = 1
        while name in workspace.candidates:
            suffix += 1
            name = f"{stage}-failure-{suffix}"
        await workspace.save(name)
        return True
    except Exception:  # noqa: BLE001 - reported as an unsaved scene
        run.scene_unsaved = True
        return False


async def implement_p0(run: LHRun, s0: Candidate) -> CodingOutcome:
    """P0: the first implementation draft on the live project.

    An opt-in recheck shares the original absolute implementation deadline.
    """
    outcome = await run_coding_stage(
        run, stage="p0", prompt=p0_prompt(run), phase="P0", label="P0 draft",
        timeout=run.windows.soft_remaining(),
    )
    truncated = truncation_source(run) is not None
    recheck = run.ctx.config.retry_unchanged_draft and outcome.status == "completed"
    if ((recheck or truncated)
            and outcome.candidate is not None and outcome.candidate.tree == s0.tree
            and not run.external_changes and run.windows.soft_remaining() >= MIN_DRAFT_RETRY_SECONDS
            and not coding_budget_exhausted()):
        run.note("P0 reached the output limit; retrying incrementally" if truncated else
                 "P0 left the project unchanged; running one re-check draft")
        retry = await run_coding_stage(
            run, stage="p0-retry", prompt=p0_prompt(run, unchanged_draft_retry=recheck), phase="P0",
            label="P0 re-check", timeout=run.windows.soft_remaining(), expected_base=outcome.candidate,
        )
        if retry.status != "skipped":
            outcome = retry
    return outcome


__all__ = ["CodingOutcome", "implement_p0", "p0_prompt", "run_coding_stage", "save_failure_scene"]
