# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""One-shot handoff of a manual Web permission pause between enterprise Workers."""

from __future__ import annotations

import asyncio
import logging

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.enterprise.edition import is_enterprise
from jiuwenswarm.runtime.request import resolve_request_runtime_mode
from jiuwenswarm.runtime.session.model import NoControlTargetError, PermissionCardExpiredError
from jiuwenswarm.server.execution_state import SessionExecutionStateStore
from jiuwenswarm.server.ipc.protocol import request_scope
from jiuwenswarm.server.runtime.session import lifecycle

logger = logging.getLogger(__name__)

_CARD_FIELDS = (
    "request_id", "interrupt_id", "execution_id", "source", "questions", "kind", "skill_approval_card",
)


def _eligible(request: AgentRequest) -> bool:
    return (
        request.channel_id == "web" and request.is_stream and bool(request.session_id)
        and request.req_method == ReqMethod.CHAT_SEND and is_enterprise()
        and resolve_request_runtime_mode(request).canonical_mode in {"agent.work.normal", "agent.code.normal"}
    )


def _matches(card: dict, params: dict) -> bool:
    return all(card.get(k) and card[k] == params.get(k) for k in ("source", "request_id", "interrupt_id"))


def approval_entry(request: AgentRequest, payload: dict) -> dict | None:
    """Keep only manual permission questions, never an answer or an executable query."""
    if payload.get("source") != "permission_interrupt" or not _eligible(request):
        return None
    for key in ("interrupt_id", "request_id", "execution_id"):
        if not isinstance(payload.get(key), str) or not payload[key]:
            return None
    questions = payload.get("questions")
    if not isinstance(questions, list) or not questions:
        return None
    if not all(isinstance(q, dict) and "card_id" not in q for q in questions):
        return None
    card = {key: payload[key] for key in _CARD_FIELDS if key in payload}
    card["event_type"] = "chat.ask_user_question"
    return {
        "card": card, "mode": resolve_request_runtime_mode(request).canonical_mode,
        "caller": list(request_scope(request)[:3]),
    }


def remember(sid: str, entry: dict) -> None:
    """Publish a recovery snapshot only while the execution still owns its pause."""
    with lifecycle.resource_lock("session", sid):
        resource = lifecycle.state("session", sid)
        stored = resource.get("execution_state") or {}
        fact = stored.get("executions", {}).get(entry["card"]["execution_id"], {})
        if fact.get("state") not in ("running", "waiting_for_control"):
            return
        stored["web_approval"] = entry
        lifecycle.save_locked("session", sid, resource)


async def remember_for_stream(request: AgentRequest, payload: dict, coordinator) -> None:
    """Snapshot failures cannot prevent the live Worker from emitting its question."""
    entry = None
    try:
        entry = approval_entry(request, payload)
        if entry is not None:
            await asyncio.to_thread(remember, request.session_id, entry)
    except Exception as exc:
        logger.warning("Web approval snapshot unavailable: %s", type(exc).__name__)
        if entry is not None:
            coordinator.retain_web_approval(request.session_id, entry)


def _recoverable(stored: dict) -> dict | None:
    card = (stored.get("web_approval") or {}).get("card")
    if not card:
        return None
    facts = stored["executions"]
    fact = facts.get(card["execution_id"], {})
    if not (fact.get("state") == "waiting_for_control" or (
            fact.get("state") == "interrupted" and fact.get("reason") == "worker_exited")):
        return None
    if any(key != card["execution_id"] and item.get("state") in ("queued", "running", "waiting_for_control")
           for key, item in facts.items()):
        return None
    return card


def _live_entry(stored: dict, entry: dict | None, local: dict) -> dict:
    """Retry a missing snapshot under the claim lock, never supersede another durable pause."""
    if entry is not None and not entry.get("claimed"):
        return entry
    card = local["card"]
    key = [card["execution_id"], card["request_id"], card["interrupt_id"]]
    if entry and entry.get("claimed_for") == key:
        raise NoControlTargetError("permission_card_expired")
    fact = stored.get("executions", {}).get(card["execution_id"], {})
    if fact.get("state") not in ("running", "waiting_for_control"):
        raise NoControlTargetError("permission_card_expired")
    return local


def claim(request: AgentRequest, *, live: bool, local: dict | None = None) -> bool:
    """Serialize live and cold deliveries against the same tenant-scoped record."""
    params = request.params
    if params.get("source") != "permission_interrupt" or not _eligible(request):
        return False
    answers = params.get("answers")
    if not isinstance(answers, list) or any("card_id" in a for a in answers):
        return False
    sid = request.session_id
    with lifecycle.resource_lock("session", sid):
        resource = lifecycle.state("session", sid)
        stored = resource.get("execution_state") or {}
        entry = stored.get("web_approval")
        if live and local is not None:
            entry = _live_entry(stored, entry, local)
        if entry is None:
            return False  # Old live Worker or an embedded runtime without an execution sink.
        card = entry.get("card") if live else _recoverable(stored)
        if not card or not _matches(card, params):
            raise NoControlTargetError("permission_card_expired")
        if params.get("query") or len(answers) != 1:
            raise NoControlTargetError("permission_card_expired")
        if (entry["caller"] != list(request_scope(request)[:3])
                or entry["mode"] != resolve_request_runtime_mode(request).canonical_mode):
            raise NoControlTargetError("permission_card_expired")
        transition = ()
        if not live and card.get("skill_approval_card"):
            from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
                FileSkillGrantStore,
            )
            transition = FileSkillGrantStore().take_over_pending(sid)
        SessionExecutionStateStore().commit_web_approval_claim_locked(
            sid, resource, card, live=live,
        )
        if not live:
            request.approval_handoff = transition
    return not live


def restore_snapshot(session_id: str, snapshot: dict, request: AgentRequest) -> bool:
    """A matching durable pause can replace missing Worker memory, never a newer revision."""
    stored = lifecycle.state("session", session_id).get("execution_state") or {}
    card = _recoverable(stored)
    if (not card or stored["projection"]["revision"] != snapshot.get("revision")
            or stored["web_approval"]["caller"] != list(request_scope(request)[:3])):
        return False
    dispatches = snapshot.get("dispatches") or []
    if not any(_matches(item, card) for d in dispatches for item in d.get("pending_interactions", [])):
        dispatches = [*dispatches, {"execution_id": card["execution_id"], "pending_interactions": [card]}]
    snapshot.update(dispatches=dispatches, execution_id=card["execution_id"], execution_state="waiting_for_control",
                    execution_reason="", is_processing=True, has_unfinished=True, recovery_pending=False)
    return True


def validate_checkpoint(request: AgentRequest, events: list[dict], session) -> None:
    """Only the exact SDK pause can consume this answer, including after a cold start."""
    if not any(_matches(event, request.params) for event in events):
        raise PermissionCardExpiredError()
    if not request.approval_handoff:
        return
    from openjiuwen.harness.rails.skills.skill_authorization_rail import PENDING_SKILL_APPROVAL_CONTEXT_KEY

    key = request.params["request_id"]
    pool = session.get_state(PENDING_SKILL_APPROVAL_CONTEXT_KEY) or {}
    pending = pool.get(key)
    old, new = request.approval_handoff
    if not pending or pending.get("authorization_generation") != old:
        raise PermissionCardExpiredError()
    # Rotate only this pending intent. Core still checks the manifest, policy and generation.
    session.update_state({PENDING_SKILL_APPROVAL_CONTEXT_KEY: {
        **pool, key: {**pending, "authorization_generation": new},
    }})
