# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The compact result a Long Horizon run returns to the Leader.

Statuses:

* ``accepted`` -- an independent Reviewer accepted the delivered candidate
  after the public checks passed on it;
* ``partial`` -- the run produced changes but no acceptance;
* ``blocked`` -- the run could not start or needs a user decision;
* ``stopped`` -- an unexpected error ended the run early;
* ``resume_unsupported`` -- SwarmFlow resumed a paused / relaunched run whose
  saved state could not be loaded (a resumable run simply continues).

SwarmFlow marks the run itself ``completed`` whenever the script returns;
the ``status`` field here is the LH outcome. Detailed records stay under the
artifacts directory.
"""

from __future__ import annotations

from typing import Any

from jiuwenswarm.long_horizon.flow.process_evidence import evidence_blocker, process_evidence
from jiuwenswarm.long_horizon.flow.protocol import strip_protocol
from jiuwenswarm.long_horizon.flow.run import LHRun
from jiuwenswarm.long_horizon.host.workspace import changed_paths

REPORT_SCHEMA = "jiuwenswarm/long-horizon-result/v1"
_SUMMARY_CHARS = 1500

# Result summaries the Leader relays to the user (run language).
SUMMARIES = {
    "en": {
        "resume": ("This Long Horizon run could not continue after it was paused or relaunched ({reason}). The "
                   "project keeps the changes made so far and nothing was rolled back. Start a new run to "
                   "continue the task."),
        "unavailable": "Long Horizon Coding could not start: {reason}.",
        "accepted": "The delivered candidate was independently accepted.",
        "feedback_retained": ("Public review was incomplete. Draft {stage!r} was retained after feedback. "
                              "P1 and independent acceptance did not run."),
        "feedback_conflict": ("Public review was incomplete. The project could not be matched to the retained "
                              "draft. Check the live files before using the result."),
        "draft_restored": ("P1 did not finish. The project was restored to draft {stage!r}. "
                           "The failed repair was saved separately. Independent acceptance did not run."),
        "worker_uncertain": ("The last saved candidate was {stage!r}. The project could not be safely restored "
                             "({reason}). Check the live files before using this result."),
        "partial": ("The project holds candidate {stage!r} (worker status: {status}). It was not independently "
                    "accepted; review the changed files and the worker summary."),
        "stopped": "The run stopped early. The project keeps the changes made so far; nothing was rolled back.",
        "review_incomplete": ("The independent public-check review did not cover every acceptance criterion, so the "
                              "planned implementation (P1) did not start. The project holds the P0 draft; the "
                              "reviewed checks and their results on P0 are listed."),
        "not_accepted": ("The project holds candidate {stage!r}, which was not accepted (stop reason: {reason}). "
                         "Review the changed files, the public check results and the latest review."),
        "audit_fallback": ("The candidate was accepted; a later coverage-audit repair was not accepted, so the "
                           "project was returned to the accepted candidate."),
        "restore_conflict": ("Candidate {candidate!r} was accepted, but after the coverage audit the project could "
                             "not be returned to it ({reason}). Check the project state before relying on it."),
        "audit_error": ("The candidate was accepted; the later coverage audit stopped with an error and the project "
                        "holds the accepted candidate."),
        "accepted_drift": ("Candidate {candidate!r} was independently accepted, but the project was changed outside "
                           "this run afterwards: the live project is not the accepted candidate."),
        "audit_interrupted": ("The candidate was accepted; the later coverage audit was interrupted and the project "
                              "holds the accepted candidate."),
        "conflict_changed_outside_run": "the project changed outside this run",
        "conflict_unknown_state": "the project state after an error is unknown",
    },
    "cn": {
        "resume": "该长程编码运行在暂停或重新启动后无法继续（{reason}）。项目保留目前已做的修改，没有回滚。如需继续，请重新发起一次运行。",
        "unavailable": "长程编码无法启动：{reason}。",
        "accepted": "交付的候选已通过独立验收。",
        "feedback_retained": "公开复审不完整。补写后保留草稿 {stage!r}，未进入 P1 或独立验收。",
        "feedback_conflict": "公开复审不完整，无法确认项目与选定草稿一致。请核对实际文件。",
        "draft_restored": "P1 未完成，项目已恢复到草稿 {stage!r}。失败现场已单独保存，未执行独立验收。",
        "worker_uncertain": "最后保存的候选为 {stage!r}。无法安全恢复项目（{reason}），请使用前核对实际文件。",
        "partial": "项目当前为候选 {stage!r}（Worker 状态：{status}），尚未通过独立验收；请查看改动文件和 Worker 总结。",
        "stopped": "运行提前结束。项目保留目前已做的修改，没有回滚。",
        "review_incomplete": ("公开检查的独立复审没有覆盖全部验收标准，因此没有启动按计划的实现（P1）。项目当前为 P0 草稿；"
                              "已列出复审通过的检查及其在 P0 上的结果。"),
        "not_accepted": "项目当前为候选 {stage!r}，未通过验收（停止原因：{reason}）。请查看改动文件、公开检查结果和最近一次评审。",
        "audit_fallback": "候选已通过验收；之后的覆盖审计修复未通过验收，项目已恢复到已验收的候选。",
        "restore_conflict": "候选 {candidate!r} 已通过验收，但覆盖审计之后无法把项目恢复到该候选（{reason}）。使用前请先检查项目状态。",
        "audit_error": "候选已通过验收；之后的覆盖审计因错误中止，项目保持为已验收的候选。",
        "accepted_drift": "候选 {candidate!r} 已通过独立验收，但之后项目在本次运行之外被修改：当前项目不等于已验收的候选。",
        "audit_interrupted": "候选已通过验收；之后的覆盖审计被中断，项目保持为已验收的候选。",
        "conflict_changed_outside_run": "项目在本次运行之外被修改",
        "conflict_unknown_state": "出错后的项目状态未知",
    },
}


def summary_text(run: LHRun, key: str, **values: Any) -> str:
    """A result summary in the run language."""
    table = SUMMARIES["cn" if run.language == "cn" else "en"]
    return table[key].format(**values)


def restore_conflict_text(run: LHRun, code: str) -> str:
    """Localized reason for a ``restore_conflict`` code (``changed_outside_run`` / ``unknown_state``)."""
    table = SUMMARIES["cn" if run.language == "cn" else "en"]
    return table.get(f"conflict_{code}", code)


def _changes(run: LHRun) -> dict[str, list[str]] | None:
    """Changes from S0 to the latest candidate; ``None`` when the live project was not captured."""
    if run.scene_unsaved:
        return None
    workspace = run.workspace
    if workspace is None or workspace.s0 is None or workspace.latest is None:
        return {"added": [], "modified": [], "deleted": []}
    return changed_paths(workspace.s0, workspace.latest)


def _public_checks(run: LHRun) -> dict[str, Any]:
    verification = run.current_verification()
    if verification is None:
        status = "stale" if run.checks and run.verifications else "not_run"
        return {"status": status, "checks": [check.name for check in run.checks]}
    return {
        "status": verification.status,
        "candidate": verification.candidate,
        "results": [{"name": row.name, "status": row.status, "exit_code": row.exit_code}
                    for row in verification.results],
    }


def _project_state(run: LHRun) -> str:
    conflict = (run.outcomes.get("partial_review_feedback") or {}).get("restore_conflict")
    if run.scene_unsaved or run.stop_reason == "worker_stop_unconfirmed" or conflict in (
        "unknown_state", "worker_shutdown_unknown",
    ):
        return "unknown_unsaved_changes"
    if run.project_drift or conflict or (run.acceptance or {}).get("restore_conflict"):
        return "changed_outside_run"
    return "matches_candidate"


def build_report(run: LHRun, *, status: str, summary: str, stop_reason: str | None = None,
                 error: str | None = None) -> dict[str, Any]:
    """Assemble the result dict and persist the run record."""
    run.stop_reason = stop_reason or run.stop_reason
    latest = run.latest
    evidence = process_evidence(run, latest)
    blocker = evidence_blocker(evidence)
    if status == "accepted" and blocker:
        # A timed obligation can lapse during the coverage audit, after review.
        status = "partial"
        run.stop_reason = blocker
        run.acceptance = {**(run.acceptance or {}), "accepted": False, "reason": blocker}
        summary = summary_text(run, "not_accepted", stage=latest.name if latest else "", reason=blocker)
    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "status": status,
        "summary": summary,
        "stop_reason": run.stop_reason,
        "candidate": None if latest is None else {"name": latest.name, "tree": latest.tree},
        "changed_files": _changes(run),
        "project_state": _project_state(run),
        "acceptance": run.acceptance or {"accepted": False},
        "audit": run.audit_status,
        "public_checks": _public_checks(run),
        "open_questions": [
            {"assumption": item.get("assumption"), "basis": item.get("basis")} for item in run.material_questions
        ],
        "assumptions": [
            {"assumption": item.get("assumption"), "material": bool(item.get("material")),
             "resolution": item.get("resolution")}
            for item in run.assumptions
        ],
        "external_changes": run.external_changes,
        "resumed": max(0, run.ctx.epoch - 1),
        "paused_seconds": round(float(run.paused_seconds or 0.0)),
        "worker_summary": strip_protocol(run.last_worker_text, _SUMMARY_CHARS),
        "stages": [{"name": stage.name, "status": stage.status, "candidate": stage.candidate}
                   for stage in run.stages],
        "artifacts_dir": str(run.ctx.artifacts_root),
    }
    if evidence:
        report["process_evidence"] = evidence
    # The Leader has not replied yet. Neither execution nor candidate acceptance
    # can attest to a future message or to the outer request's elapsed time.
    delivery = [{"id": row["id"], "kind": row["kind"], "source_text": row["source_text"], "status": "pending"}
                for row in (run.preparation or {}).get("obligations", []) if not row["ac_id"]]
    if (run.preparation or {}).get("planning_status") == "degraded_original_task" and not delivery:
        # The fallback keeps the full request as its sole goal. Tell the outer
        # observer what to reconcile without claiming the user requested all three.
        delivery = [
            {"id": f"unmapped-{kind}", "kind": kind, "status": "pending",
             "applicability": "unresolved", "source_ref": "goal_contract.goal"}
            for kind in ("launch", "budget", "chat")
        ]
    if delivery:
        report["delivery_obligations"] = delivery
    feedback = run.outcomes.get("partial_review_feedback")
    if feedback:
        report["partial_review_feedback"] = {
            "rounds": len(feedback["rounds"]), "selected": feedback["selected"],
            "stop_reason": feedback.get("stop_reason"), "restore_conflict": feedback.get("restore_conflict"),
        }
    if error:
        report["error"] = error
    run.outcomes["delivered"] = report
    run.checkpoint()
    run.write_json("result.json", report)
    return report


def _previous_record(run: LHRun) -> dict[str, Any]:
    """The interrupted run's last ``records/run.json`` (same run id), if any."""
    import json

    path = run.records_dir / "run.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def early_report(run: LHRun) -> dict[str, Any] | None:
    """Report for a run that must not go on (resume failure, delivered, unavailable), else ``None``."""
    if run.is_resume and run.resume_error is not None:
        previous = _previous_record(run)
        return {
            "schema": REPORT_SCHEMA,
            "status": "resume_unsupported",
            "summary": summary_text(run, "resume", reason=run.resume_error),
            "resume_error": run.resume_error,
            "stop_reason": "resume_unsupported",
            "last_saved_candidate": previous.get("latest_candidate"),
            "completed_stages": [
                stage.get("name") for stage in previous.get("stages") or []
                if isinstance(stage, dict) and stage.get("status") == "completed"
            ],
            "artifacts_dir": str(run.ctx.artifacts_root),
        }
    delivered = run.outcomes.get("delivered")
    if run.is_resume and isinstance(delivered, dict):
        # The interrupted epoch already delivered; return the same result.
        return delivered
    reason = run.unavailable_reason()
    if reason is not None:
        return {
            "schema": REPORT_SCHEMA,
            "status": "blocked",
            "summary": summary_text(run, "unavailable", reason=reason),
            "stop_reason": "run_unavailable",
            "artifacts_dir": str(run.ctx.artifacts_root),
        }
    return None


__all__ = ["REPORT_SCHEMA", "SUMMARIES", "build_report", "early_report", "restore_conflict_text", "summary_text"]
