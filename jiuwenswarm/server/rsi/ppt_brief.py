# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""One chat turn for the PPT brief. No optimization loop."""

from __future__ import annotations

import re
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from jiuwenswarm.agents.harness.common.rsi.errors import RsiBadRequest
from jiuwenswarm.agents.harness.common.rsi.model_resolver import RsiModelConfigResolver

_AGENTS: dict[str, Any] = {}


async def chat_ppt_brief(params: dict[str, Any]) -> dict[str, Any]:
    """Run one brief-agent turn and return the reply, questions, or brief."""
    message = str(params.get("message") or "").strip()
    model_ref = str(params.get("model") or "").strip()
    conversation_id = str(params.get("conversation_id") or "").strip() or "ppt-brief"
    if not message:
        raise RsiBadRequest("message 必填")
    if not model_ref:
        raise RsiBadRequest("model 必填")

    agent = _AGENTS.get(conversation_id)
    if agent is None:
        from openjiuwen.rsi.artifact_rsi.ppt_opt.brief import create_ppt_brief_agent

        workspace = Path(tempfile.mkdtemp(prefix="ppt-brief-"))
        model = RsiModelConfigResolver().build_model(model_ref)
        agent = create_ppt_brief_agent(workspace=workspace, model=model)
        _AGENTS[conversation_id] = agent

    result = await agent.invoke({"query": message, "conversation_id": conversation_id})
    return format_ppt_brief_result(result)


async def generate_ppt_draft(params: dict[str, Any]) -> dict[str, Any]:
    """Generate the first draft from one confirmed brief."""
    model_ref = str(params.get("model") or "").strip()
    conversation_id = str(params.get("conversation_id") or "").strip() or "ppt-brief"
    brief_data = params.get("brief")
    if not model_ref:
        raise RsiBadRequest("model 必填")
    if not isinstance(brief_data, dict):
        raise RsiBadRequest("brief 必填")

    from openjiuwen.rsi.artifact_rsi.ppt_opt.brief.schema import PptBrief
    from openjiuwen.rsi.artifact_rsi.ppt_opt.skill_adapter import generate, resolve_artifact

    try:
        brief = PptBrief.model_validate(brief_data)
    except Exception as exc:
        raise RsiBadRequest("brief 无效") from exc

    model = RsiModelConfigResolver().build_model(model_ref)
    workspace = _draft_workspace(conversation_id)
    workspace.mkdir(parents=True, exist_ok=True)
    result = await generate(
        brief,
        model=model,
        workspace=workspace,
        request_id=f"req-{uuid4().hex[:12]}",
    )
    payload = result.model_dump()
    payload["file_path"] = (
        str(resolve_artifact(workspace, result.artifact.file_uri))
        if result.artifact is not None
        else None
    )
    return payload


async def edit_ppt_draft(params: dict[str, Any]) -> dict[str, Any]:
    """Revise an existing deck from one confirmed edit brief."""
    model_ref = str(params.get("model") or "").strip()
    conversation_id = str(params.get("conversation_id") or "").strip() or "ppt-brief"
    brief_data = params.get("brief")
    if not model_ref:
        raise RsiBadRequest("model 必填")
    if not isinstance(brief_data, dict):
        raise RsiBadRequest("brief 必填")

    from openjiuwen.rsi.artifact_rsi.ppt_opt.brief.schema import PptBrief
    from openjiuwen.rsi.artifact_rsi.ppt_opt.skill_adapter import edit, resolve_artifact

    try:
        brief = PptBrief.model_validate(brief_data)
    except Exception as exc:
        raise RsiBadRequest("brief 无效") from exc
    if brief.input_kind != "edit":
        raise RsiBadRequest("这份 Brief 不走编辑")

    model = RsiModelConfigResolver().build_model(model_ref)
    workspace = _draft_workspace(conversation_id)
    workspace.mkdir(parents=True, exist_ok=True)
    result = await edit(
        brief,
        model=model,
        workspace=workspace,
        request_id=f"req-{uuid4().hex[:12]}",
    )
    payload = result.model_dump()
    payload["file_path"] = (
        str(resolve_artifact(workspace, result.artifact.file_uri))
        if result.artifact is not None
        else None
    )
    return payload


def _draft_workspace(conversation_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", conversation_id).strip("._") or "ppt-brief"
    return Path(tempfile.gettempdir()) / "jiuwen-ppt-draft" / safe


def save_ppt_asset(conversation_id: str, filename: str, data: bytes, kind: str) -> Path:
    """Store an uploaded material or template and return its absolute path."""
    if kind not in {"material", "template"}:
        raise ValueError("invalid_kind")
    if not data:
        raise ValueError("empty_file")
    name = Path(str(filename or "")).name.strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "upload.bin"
    if kind == "template" and not name.lower().endswith(".pptx"):
        raise ValueError("template_must_be_pptx")
    folder = _draft_workspace(conversation_id) / "input" / kind
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{int(time.time())}_{name}"
    path.write_bytes(data)
    return path


def format_ppt_brief_result(result: Any) -> dict[str, Any]:
    """Turn an agent invoke result into a chat payload."""
    if not isinstance(result, dict):
        return {"reply": str(result), "brief": None, "questions": []}
    if result.get("result_type") == "interrupt":
        return {"reply": "", "brief": None, "questions": _questions_from_interrupt(result)}
    reply = _reply_text(result)
    return {"reply": reply, "brief": _parse_brief(reply), "questions": []}


def _reply_text(result: dict[str, Any]) -> str:
    output = result.get("output", result.get("content", ""))
    if isinstance(output, str):
        return output
    if isinstance(output, dict):
        text = output.get("output", output.get("content", ""))
        return text if isinstance(text, str) else str(text)
    return str(output or "")


def _parse_brief(reply: str) -> dict[str, Any] | None:
    if not reply.strip():
        return None
    try:
        from openjiuwen.rsi.artifact_rsi.ppt_opt.brief import parse_ppt_brief
    except Exception:
        return None
    try:
        return parse_ppt_brief(reply).model_dump()
    except Exception:
        return None


def _questions_from_interrupt(result: dict[str, Any]) -> list[Any]:
    questions: list[Any] = []
    state = result.get("state") or []
    if not isinstance(state, list):
        return questions
    for item in state:
        payload = getattr(item, "payload", None)
        value = getattr(payload, "value", payload if payload is not None else item)
        found = value.get("questions") if isinstance(value, dict) else getattr(value, "questions", None)
        if isinstance(found, list):
            questions.extend(_plain_question(question) for question in found)
    return questions


def _plain_question(item: Any) -> dict[str, Any]:
    data = item.model_dump() if hasattr(item, "model_dump") else item
    if not isinstance(data, dict):
        return {"header": "", "question": str(item), "options": []}
    options = []
    for option in data.get("options") or []:
        if hasattr(option, "model_dump"):
            option = option.model_dump()
        if isinstance(option, dict):
            options.append(
                {
                    "label": str(option.get("label") or ""),
                    "description": str(option.get("description") or ""),
                }
            )
        else:
            options.append({"label": str(option), "description": ""})
    return {
        "header": str(data.get("header") or ""),
        "question": str(data.get("question") or ""),
        "options": options,
    }
