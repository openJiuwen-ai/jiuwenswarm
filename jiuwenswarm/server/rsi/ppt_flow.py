# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""One test entry for brief, generate, evaluate, Edit Plan, and modify."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jiuwenswarm.agents.harness.common.rsi.errors import RsiBadRequest
from jiuwenswarm.agents.harness.common.rsi.model_resolver import RsiModelConfigResolver
from jiuwenswarm.server.rsi.ppt_brief import _draft_workspace, resolve_ppt_asset


async def run_ppt_flow(params: dict[str, Any]) -> dict[str, Any]:
    """Run up to K optimize rounds from one requirement."""
    message = str(params.get("message") or "").strip()
    model_ref = str(params.get("model") or "").strip()
    conversation_id = str(params.get("conversation_id") or "").strip() or "ppt-flow"
    rounds = _rounds(params.get("rounds"))
    if not message:
        raise RsiBadRequest("message 必填")
    if not model_ref:
        raise RsiBadRequest("model 必填")

    try:
        materials = resolve_ppt_asset(conversation_id, str(params.get("materials_path") or "").strip(), "material")
        templates = resolve_ppt_asset(conversation_id, str(params.get("template_path") or "").strip(), "template")
    except ValueError as exc:
        raise RsiBadRequest(str(exc)) from exc

    from openjiuwen.rsi.artifact_rsi.ppt_opt.flow import run_rounds
    from openjiuwen.rsi.artifact_rsi.ppt_opt.versions import resolve_artifact

    model = RsiModelConfigResolver().build_model(model_ref)
    workspace = _draft_workspace(conversation_id)
    workspace.mkdir(parents=True, exist_ok=True)
    _queue_reply(workspace, message)
    backend_options = {}
    backend_name = str(params.get("ppt_backend") or "html")
    if backend_name != "html":
        from jiuwenswarm.server.rsi.relay_ppt_backend import make_ppt_backend
        backend_options["artifact_backend"] = make_ppt_backend(backend_name)
    result = await run_rounds(
        message,
        workspace=workspace,
        rounds=rounds,
        model=model,
        model_name=model_ref,
        materials=[materials] if materials else None,
        templates=[templates] if templates else None,
        **backend_options,
    )
    artifact = result.artifact.model_dump() if result.artifact is not None else None
    file_path = None
    if result.artifact is not None and result.artifact.artifact is not None:
        file_path = str(resolve_artifact(workspace, result.artifact.artifact.file_uri))
    return {
        "status": result.status,
        "stop_reason": result.stop_reason,
        "question": result.question,
        "brief": result.brief.model_dump() if result.brief is not None else None,
        "artifact": artifact,
        "file_path": file_path,
        "workspace": str(workspace),
        "task": result.task,
        "rounds": _round_summaries(workspace),
    }


_CONFIRM = {"确认", "确认并继续", "继续", "好", "好的", "可以", "行", "ok", "okay", "yes", "同意", "就这样", "没问题"}


def _queue_reply(workspace: Path, message: str) -> None:
    """Apply a confirmation or a revision before the waiting task is resumed."""
    if not (workspace / "task.json").is_file():
        return
    from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.controller import confirm_brief, revise_brief
    from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state import load_task

    task = load_task(workspace)
    if task.get("status") != "WAIT_USER":
        return
    feedback = _latest_feedback(message, str(task.get("requirement") or ""))
    if not feedback:
        return
    revision = int(task.get("brief_revision") or 0)
    if task.get("wait_reason") == "brief_confirmation" and _is_confirm(feedback):
        confirm_brief(workspace, revision)
        return
    revise_brief(workspace, revision, feedback)


def _is_confirm(feedback: str) -> bool:
    return feedback.strip().strip("。.!！").casefold() in _CONFIRM


def _latest_feedback(message: str, requirement: str) -> str:
    marker = "\n\n补充："
    if marker in message:
        return message.rsplit(marker, 1)[-1].strip()
    text = message.strip()
    if text and text != requirement.strip():
        return text
    return ""


def _rounds(value: Any) -> int:
    try:
        rounds = int(value if value is not None else 1)
    except (TypeError, ValueError) as exc:
        raise RsiBadRequest("rounds 必须是 1 到 5 的整数") from exc
    if rounds < 1 or rounds > 5:
        raise RsiBadRequest("rounds 必须是 1 到 5 的整数")
    return rounds


def _round_summaries(workspace: Path) -> list[dict[str, Any]]:
    root = workspace / "rounds"
    if not root.is_dir():
        return []
    summaries: list[dict[str, Any]] = []
    for path in sorted(root.iterdir(), key=lambda item: item.name):
        if not path.is_dir():
            continue
        report = _read_json(path / "evaluation_report.json")
        plan = _read_json(path / "edit_plan.json")
        overall = report.get("overall") if isinstance(report.get("overall"), dict) else {}
        edits = plan.get("edits") if isinstance(plan.get("edits"), list) else []
        summaries.append(
            {
                "iteration": path.name,
                "total_score": overall.get("total_score"),
                "ready_for_delivery": overall.get("ready_for_delivery"),
                "plan_id": plan.get("plan_id"),
                "edit_count": len(edits),
                "instructions": [
                    str(item.get("instruction") or "")
                    for item in edits
                    if isinstance(item, dict) and str(item.get("instruction") or "").strip()
                ],
            }
        )
    return summaries


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}
