# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Route historical obligations to host observations before generating any public checks.

The closed Goal Contract stays intact. Only complete, recognized clauses may
leave the code-check lane. A failed or unavailable check never changes lanes.
"""

from __future__ import annotations

import hashlib
import math
import re
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from jiuwenswarm.long_horizon.flow.prompts import obligation_review_context, process_review_context
from jiuwenswarm.long_horizon.flow.run import LHRun
from jiuwenswarm.long_horizon.host.observations import HostObservation, OfflinePolicy
from jiuwenswarm.long_horizon.host.scope import CallRecord
from jiuwenswarm.long_horizon.host.workspace import Candidate

_OFFLINE = re.compile(
    r"(?:all (?:development )?work (?:is |must be )?(?:performed |done |conducted )?(?:entirely )?offline"
    r"|(?:perform |do )all work offline|work (?:entirely )?offline|全程离线(?:工作|开发)?|所有工作(?:均|必须)?离线完成)",
    re.IGNORECASE,
)
_DURATION = re.compile(
    r"(?:(?:total (?:work|task time|elapsed time)|the (?:task|entire run)) "
    r"(?:stays within|must (?:finish|complete) within|must not exceed|is limited to)"
    r"|(?:finish|complete) (?:the )?(?:task|all work) within) (?:the )?"
    r"(?P<number>[1-9]\d{0,6})[- ](?P<unit>seconds?|minutes?|hours?)(?: (?:local smoke |time )?limit)?"
    r"|(?:总耗时|任务总时长)(?:不超过|不得超过)\s*(?P<count>[1-9]\d{0,6})\s*(?P<cn>秒|分钟|小时)",
    re.IGNORECASE,
)
_COMMAND = re.compile(
    r"(?:(?:after editing,\s*)?(?:run|execute) (?:the (?:submission )?test command )?`(?P<run>[^`\n]+)`"
    r"|the (?:submission )?test command `(?P<passive>[^`\n]+)` (?:is|must be) (?:run|executed)"
    r"|(?:编辑后[，,]?\s*)?(?:运行|执行)(?:测试命令|单测)?\s*`(?P<cn>[^`\n]+)`)"
    r"(?: to check correctness and measure the cycle count)?"
    r"(?:(?:,? (?:and|then) |[;；，]\s*|\s*(?:并且|并|且)\s*)(?P<code>.+))?",
    re.IGNORECASE,
)
_READ_TOOLS = frozenset({"read_file", "grep", "glob", "list_files"})
# Reject explicit evidence of an empty test run. Never infer positive coverage
# from a particular runner's verbose output, or from a zero exit code alone.
_EMPTY_TEST_RUN = re.compile(r"(?im)^\s*(?:=+\s*)?(?:ran 0 tests?\b|no tests ran\b|collected 0 items?\b|0 passed\b)")


def _classify(row: dict[str, str]) -> dict[str, Any]:
    text = row["text"].strip().rstrip(".。").strip()
    item = {"id": row["id"], "text": row["text"], "kind": "code", "code_text": row["text"]}
    duration = _DURATION.fullmatch(text)
    command = _COMMAND.fullmatch(text)
    if _OFFLINE.fullmatch(text):
        item.update(kind="process", code_text="", source="offline")
    elif duration:
        unit = (duration["unit"] or duration["cn"]).lower()
        scale = 3600 if unit.startswith("hour") or unit == "小时" else 60 if unit.startswith("min") or unit == "分钟" else 1
        item.update(kind="process", code_text="", source="duration",
                    limit_seconds=int(duration["number"] or duration["count"]) * scale)
    elif command:
        requested = (command["run"] or command["passive"] or command["cn"]).strip()
        residual = (command["code"] or "").strip()
        if requested and (command["code"] is None or residual):
            item.update(kind="mixed" if residual else "process", code_text=residual,
                        source="command", command=requested)
    return item


def _native_routes(criteria: list[dict], obligations: list[dict]) -> list[dict]:
    """Never discard the project part of an unresolved or mixed obligation."""
    mapped = {item["ac_id"]: item for item in obligations if item["ac_id"]}
    rows = []
    for ac in criteria:
        obligation = mapped.get(ac["id"], {})
        source = obligation.get("kind", "unresolved")
        item = {**ac, "obligation": obligation.get("id"), "kind": "process", "code_text": ""}
        if source == "project":
            item.update(kind="code", code_text=ac["text"])
        elif source in {"command", "coding_command"}:
            item.update(source="command", command=obligation["command"], allow_candidate_check=source == "command")
        elif source == "unresolved":
            item.update(kind="mixed", code_text=ac["text"], source=source)
        else:
            item["source"] = source
        rows.append(item)
    return rows


def evidence_plan(run: LHRun) -> list[dict[str, Any]]:
    """Pin routing alongside the contract so resume cannot silently waive a host obligation."""
    if run.preparation is not None and "evidence_plan" in run.preparation:
        return run.preparation["evidence_plan"]
    if run.preparation is not None and "obligations" in run.preparation:
        return _native_routes(run.contract["acceptance_criteria"], run.preparation["obligations"])
    if not run.ctx.config.process_evidence_enabled:
        return []
    return [_classify(row) for row in run.contract.get("acceptance_criteria") or []]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _recent_commands(call: CallRecord, root: Path, required: set[str]) -> dict[str, dict]:
    """Keep a trailing sequence of requested checks. Stop at the first possible unrelated write."""
    events = call.events(attempt=call.builds or None)
    observations = {}
    # StageScopeRail emits each call/result pair together at tool completion.
    for index in range(len(events) - 1, 0, -2):
        result = events[index]["payload"].get("tool_result", {})
        info = events[index - 1]["payload"].get("tool_call", {})
        if not result.get("tool_call_id") or result["tool_call_id"] != info.get("tool_call_id"):
            break
        if info.get("tool_name") in _READ_TOOLS:
            continue
        if info.get("tool_name") != "bash" or result.get("tool_name") != "bash":
            break
        args = info["arguments"]
        command = args.get("command")
        cwd = args.get("workdir") or result.get("cwd")
        if (not isinstance(command, str) or not command.strip() or args.get("run_in_background")
                or not isinstance(cwd, str) or not Path(cwd).is_absolute() or cwd != str(root)):
            break
        digest = _digest(command.strip())
        if required and digest not in required:
            break
        observations.setdefault(digest, {
            "call_id": call.call_id, "tool_call_id": result["tool_call_id"], "attempt": events[index]["attempt"],
            "cwd": cwd, "command_sha256": digest,
            "success": result.get("success"), "exit_code": result.get("exit_code"),
            "result_sha256": _digest(str(result.get("rendered_result") or "")),
        })
        if _EMPTY_TEST_RUN.search(str(result.get("rendered_result") or "")):
            observations[digest]["empty_test_run"] = True
        if not required or required == observations.keys():
            break
    return observations


def capture_coding_evidence(run: LHRun, candidate: Candidate, call: CallRecord | None) -> None:
    """Bind the final foreground command receipts to this saved coding checkpoint.

    P0 precedes Plan, so only its last command can be associated conservatively.
    Keep hashes instead of arbitrary command lines or stdout. A scratch check,
    a handoff, and the model's account of execution are never inputs.
    """
    if not call or not candidate.commit or call.stage != candidate.name:
        return
    routing = evidence_plan(run)
    if not routing and (run.preparation is not None or not run.ctx.config.require_complete_public_review):
        return
    required = {_digest(item["command"]) for item in routing if item.get("source") == "command"}
    if not required and run.preparation is not None:
        return
    receipts = _recent_commands(call, run.project_dir, required)
    if receipts:
        for row in receipts.values():
            row.update(candidate=candidate.name, tree=candidate.tree, commit=candidate.commit)
        run.outcomes.setdefault("coding_commands", {})[candidate.commit] = receipts
        run.write_json("coding-commands.json", run.outcomes["coding_commands"])


def _candidate_command(run: LHRun, candidate: Candidate, command: str) -> dict | None:
    """A candidate check can prove an unqualified execution, never an earlier required action."""
    verification = run.current_verification()
    if (not verification or not candidate.commit or verification.candidate_commit != candidate.commit
            or verification.candidate_tree != candidate.tree):
        return None
    authorized = {spec.fingerprint() for spec in run.checks
                  if spec.command == command and spec.disposition != "suspended" and spec.source in {"suite", "supplied"}}
    for result in verification.results:
        if (result.fingerprint in authorized and result.command == command and result.status == "passed"
                and type(result.exit_code) is int and result.exit_code == 0):
            if _EMPTY_TEST_RUN.search(result.stdout_tail + "\n" + result.stderr_tail):
                return {"status": "unverified", "reason": "empty_test_run"}
            return {"status": "observed", "receipt": {
                "candidate": candidate.name, "tree": candidate.tree, "commit": candidate.commit,
                "command_sha256": _digest(command), "check": result.name, "exit_code": result.exit_code,
                "cwd": "detached_candidate_root", "checks_digest": verification.checks_digest,
            }}
    return None


def _command_evidence(run: LHRun, candidate: Candidate | None, item: dict) -> dict:
    if candidate and item.get("allow_candidate_check"):
        checked = _candidate_command(run, candidate, item["command"])
        if checked:
            return checked
    receipts = run.outcomes.get("coding_commands", {})
    receipt = receipts.get(candidate.commit, {}).get(_digest(item["command"])) if candidate else None
    if (not receipt or receipt["tree"] != candidate.tree or receipt["commit"] != candidate.commit
            or receipt["command_sha256"] != _digest(item["command"])):
        return {"status": "unverified", "reason": "no_matching_coding_command"}
    if receipt.get("empty_test_run"):
        return {"status": "unverified", "reason": "empty_test_run", "receipt": receipt}
    exit_code = receipt["exit_code"]
    if type(exit_code) is not int or type(receipt["success"]) is not bool:
        return {"status": "unverified", "reason": "incomplete_execution_receipt", "receipt": receipt}
    if not receipt["success"] or exit_code != 0:
        return {"status": "unverified", "reason": "command_not_successful", "receipt": receipt}
    return {"status": "observed", "receipt": receipt}


def _finite_number(value: object) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _host_evidence(observation: HostObservation | None, item: dict, now: float) -> dict:
    if observation is None:
        return {"status": "unverified", "reason": "no_host_observation"}
    start = observation.started_monotonic
    limit = observation.timeout_seconds
    if not _finite_number(start) or not math.isfinite(now) or start > now:
        return {"status": "unverified", "reason": "inconsistent_host_clock"}
    if not _finite_number(limit) or limit <= 0:
        return {"status": "unverified", "reason": "missing_or_inconsistent_host_limit"}
    if item["source"] == "offline":
        policy = observation.offline_policy
        if type(policy) is not OfflinePolicy:
            return {"status": "unverified", "reason": "no_task_network_policy"}
        if (not isinstance(policy.source, str) or not policy.source.strip() or policy.target != "all_task_execution"
                or not _finite_number(policy.started_monotonic) or not _finite_number(policy.enforced_until_monotonic)
                or not policy.started_monotonic <= start
                or not policy.enforced_until_monotonic >= max(now, start + limit)):
            return {"status": "unverified", "reason": "incomplete_network_coverage"}
        return {"status": "observed_so_far", "receipt": asdict(policy)}
    elapsed = now - start
    receipt = {"started_monotonic": start, "observed_monotonic": now, "elapsed_seconds": elapsed,
               "timeout_seconds": limit}
    if elapsed > item["limit_seconds"]:
        return {"status": "violated", "reason": "elapsed_exceeds_limit", "receipt": receipt}
    if limit > item["limit_seconds"] or elapsed > limit:
        return {"status": "unverified", "reason": "missing_or_inconsistent_host_limit", "receipt": receipt}
    return {"status": "observed_so_far", "receipt": receipt}


def process_evidence(run: LHRun, candidate: Candidate | None) -> list[dict[str, Any]]:
    """Return the current host observations, keeping the original AC and any code clause."""
    rows = [item for item in evidence_plan(run) if item["kind"] != "code"]
    if not rows:
        return []
    host = run.ctx.host_observation
    if type(host) is not HostObservation or not host.matches(run.ctx):
        host = None
    now = time.monotonic()
    evidence = []
    for item in rows:
        if item["source"] == "command":
            observation = _command_evidence(run, candidate, item)
        elif item["source"] in {"offline", "duration"}:
            observation = _host_evidence(host, item, now)
        else:
            # A later check cannot reconstruct an unobserved historical sequence.
            reason = "unresolved_obligation" if item["source"] == "unresolved" else "missing_ordered_events"
            observation = {"status": "unverified", "reason": reason}
        evidence.append({**item, **observation})
    return evidence


def reviewer_evidence(run: LHRun, candidate: Candidate) -> str:
    """Supply the independent Reviewer with host-only receipts and explicit gaps."""
    rows = process_evidence(run, candidate)
    context = process_review_context(rows, run.language) if rows else ""
    obligations = (run.preparation or {}).get("obligations")
    if obligations:
        context += obligation_review_context(run.task, obligations, run.language)
    return context


def evidence_blocker(rows: list[dict[str, Any]]) -> str | None:
    """Separate recoverable command omissions from incomplete host instrumentation."""
    if any(row["status"] == "violated" for row in rows):
        return "process_constraint_violated"
    missing = [row for row in rows if row["status"] not in {"observed", "observed_so_far"}]
    if any(row.get("reason") not in {"no_matching_coding_command", "command_not_successful"} for row in missing):
        return "process_evidence_unverified"
    return "process_command_missing" if missing else None


def acceptance_blocker(run: LHRun, candidate: Candidate) -> str | None:
    """A complete verdict cannot waive an unverified or violated process constraint."""
    return evidence_blocker(process_evidence(run, candidate))
