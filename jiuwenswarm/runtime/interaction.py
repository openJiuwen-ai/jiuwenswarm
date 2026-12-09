# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Transport-neutral input for answering a Runtime interaction."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_gateway.common.interrupt_resume import (
    CLIENT_TOOL_INTERRUPT_SOURCE,
    INTERRUPT_RESUME_SOURCES,
    answers_paused_calls,
)
from jiuwenswarm.common.request_identity import apply_routing_metadata, web_routing_identity
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import EventType, ReqMethod
from jiuwenswarm.runtime.evolution import (
    SKILL_EVOLUTION_APPROVAL_SOURCE,
    is_interrupt_evolution_approval_answer_payload,
)

if TYPE_CHECKING:
    from jiuwenswarm.runtime.events import RuntimeEvent


_WORK_MODES = frozenset({"work", "code"})
_SKILL_APPROVAL_ACTIONS = frozenset({
    "approve_once", "approve_session", "continue_without_overlay",
})

#: The events that ask the user, or the user's client, for an answer the turn waits on.
USER_INTERACTION_EVENTS = frozenset({"chat.ask_user_question", EventType.CHAT_CLIENT_TOOL_REQUEST.value})


def expired_permission_card_payload() -> dict[str, Any]:
    """Return a terminal refusal for an obsolete Web permission card."""
    code = "permission_card_expired"
    return {"event_type": "chat.error", "error": code, "code": code, "output_suppressed": True}


# The id an answer names, per event that asks for one.
_INTERACTION_ID_KEYS: dict[str, str] = {
    **dict.fromkeys(USER_INTERACTION_EVENTS, "request_id"),
    "harness.activate_interaction": "interaction_id",
}


def interaction_ids(event: RuntimeEvent) -> frozenset[str]:
    """The interaction an event asks to be answered, if it asks one."""
    key = _INTERACTION_ID_KEYS.get(event.event_type)
    interaction_id = str((event.payload or {}).get(key) or "").strip() if key is not None else ""
    return frozenset({interaction_id}) if interaction_id else frozenset()


def asked_interaction_ids(events: Iterable[RuntimeEvent]) -> frozenset[str]:
    """The interactions a run of events asks to be answered."""
    return frozenset().union(*map(interaction_ids, events))


def team_control_outcome(event: RuntimeEvent) -> bool | None:
    """Read the delivery receipt without confusing a terminal frame with success."""
    from jiuwenswarm.runtime.events import TERMINAL_ERROR_EVENT_TYPES

    if not event.ok or event.event_type in TERMINAL_ERROR_EVENT_TYPES | {"team.interact.failed"}:
        return False
    if event.event_type in {
        "team.input.accepted", "team.group_message.accepted", "chat.processing_status_deferred",
    }:
        return True
    return None


def team_control_result(events: Iterable[RuntimeEvent]) -> bool | None:
    """Keep an accepted answer delivered if later Team business output fails."""
    result = None
    for event in events:
        outcome = team_control_outcome(event)
        if outcome is True:
            return True
        if outcome is False:
            result = False
    return result


def team_permission_delivery(request: AgentRequest) -> AgentRequest:
    """Keep only the accepted Team execution's original delivery identity."""
    metadata = request.metadata or {}
    route = apply_routing_metadata({"app_id": str(metadata.get("app_id") or "")}, web_routing_identity(metadata))
    route["user_id"] = str(request.user_id or metadata.get("user_id") or "")
    return AgentRequest("", channel_id=request.channel_id or "default", session_id=request.session_id,
                        agent_ref=deepcopy(request.agent_ref), metadata=route)


class InteractionAnswerError(ValueError):
    """Stable validation failure at the Runtime interaction boundary."""

    code = "INTERACTION_BAD_REQUEST"
    retryable = False


def _required_text(name: str, value: object) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise InteractionAnswerError(f"{name} is required")
    return text


def _optional_text(name: str, value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InteractionAnswerError(f"{name} must be a string")
    return value.strip()


def validate_answer_items(value: object) -> tuple[Mapping[str, Any], ...]:
    """Validate and copy answer objects for typed and compatibility inputs."""
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise InteractionAnswerError("answers must be a sequence of objects")
    result: list[Mapping[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise InteractionAnswerError(f"answers[{index}] must be an object")
        result.append(deepcopy(dict(item)))
    if not result:
        raise InteractionAnswerError("answers must not be empty")
    return tuple(result)


def read_skill_approval_action(answer: Mapping[str, Any]) -> str | None:
    """Read an explicit Skill approval without falling back to a legacy label."""
    if "action" not in answer:
        return None
    action = answer["action"]
    if not isinstance(action, str) or action not in _SKILL_APPROVAL_ACTIONS:
        raise InteractionAnswerError("invalid Skill approval action")
    return action


def validate_skill_approval_actions(params: object) -> None:
    """Reject explicit invalid actions before a transport can consume a pending card."""
    if not isinstance(params, Mapping) or str(params.get("source") or "").strip() != "permission_interrupt":
        return
    answers = params.get("answers")
    if isinstance(answers, list):
        for answer in answers:
            if isinstance(answer, Mapping):
                read_skill_approval_action(answer)


#: Sources that may legally carry interrupt answers on a ``chat.send``.
ANSWER_SOURCE_WHITELIST = frozenset(INTERRUPT_RESUME_SOURCES) | frozenset(
    {SKILL_EVOLUTION_APPROVAL_SOURCE}
)


def validate_answer_source(params: object) -> None:
    """Reject answers lane admission would not treat as a resume (#6285, #6857).

    Lane admission resumes a suspended turn only when
    ``answers_paused_calls`` accepts the payload: a non-empty ``list`` of
    answers under a resume ``source``, plus a non-empty ``request_id`` unless
    the source is ``client_tool_interrupt`` (those answers name each call).
    Anything else is classified as a plain turn and queues behind the
    interaction still waiting for that answer, deadlocking the session without
    a terminal frame. This guard asks that same gateway primitive before
    admission, so a whitelisted source or a content-bearing shape cannot slip
    through, and the client gets an error response instead of silence.

    Payloads that stay ordinary turns by design are left alone. Empty
    ``answers`` (``[]``, ``""`` or ``{}``) carry nothing to resume, and a blank
    ``source`` claims no resume at all — the deadlock this guard prevents needs
    a client that answers an interaction. Legacy ``skill_evolution_approval``
    answers keep their adapter-side resume path and only need a ``request_id``.
    """
    if not isinstance(params, Mapping):
        return
    answers = params.get("answers")
    if not answers:
        return
    if not isinstance(answers, list):
        raise InteractionAnswerError("answers must be a list of answer objects")
    validate_skill_approval_actions(params)
    if answers_paused_calls(dict(params)):
        return
    source = str(params.get("source") or "").strip()
    if not source:
        return
    if source not in ANSWER_SOURCE_WHITELIST:
        raise InteractionAnswerError(
            "params.source must be one of "
            f"{sorted(ANSWER_SOURCE_WHITELIST)} when answers are present, "
            f"got {source!r}"
        )
    if source == SKILL_EVOLUTION_APPROVAL_SOURCE and str(
        params.get("request_id") or ""
    ).strip():
        return
    raise InteractionAnswerError(
        "params.request_id is required when answers are present under "
        f"source {source!r}; only {CLIENT_TOOL_INTERRUPT_SOURCE} names each "
        "call in its answers"
    )


def _trusted_dirs(value: object) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise InteractionAnswerError("trusted_dirs must be a sequence of strings")
    result = tuple(_required_text("trusted_dirs item", item) for item in value)
    if len(set(result)) != len(result):
        raise InteractionAnswerError("trusted_dirs must not contain duplicates")
    return result


def _optional_mapping(
    name: str,
    value: object,
) -> Mapping[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise InteractionAnswerError(f"{name} must be an object")
    if any(not isinstance(key, str) for key in value):
        raise InteractionAnswerError(f"{name} keys must be strings")
    return deepcopy(dict(value))


@dataclass(frozen=True, slots=True, kw_only=True)
class InteractionAnswerInput:
    """Answer one interaction without exposing a transport request object.

    The caller copies ``source``, ``interaction_id`` and any evolution
    approval metadata from the emitted Runtime event. Runtime keeps the
    product's established distinction: interrupt sources resume the suspended
    chat turn with ``chat.send``; ordinary interactions use ``chat.answer``.
    """

    request_id: str
    channel_id: str
    session_id: str
    interaction_id: str
    answers: tuple[Mapping[str, Any], ...]
    source: str = ""
    interrupt_id: str = ""
    approval_schema: str = ""
    evolution_meta: Mapping[str, Any] | None = None
    mode: str = ""
    work_mode: str = ""
    project_dir: str = ""
    cwd: str = ""
    trusted_dirs: tuple[str, ...] = ()
    run_permissions: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "request_id", _required_text("request_id", self.request_id)
        )
        object.__setattr__(
            self, "channel_id", _required_text("channel_id", self.channel_id)
        )
        object.__setattr__(
            self, "session_id", _required_text("session_id", self.session_id)
        )
        object.__setattr__(
            self,
            "interaction_id",
            _required_text("interaction_id", self.interaction_id),
        )
        object.__setattr__(self, "answers", validate_answer_items(self.answers))
        object.__setattr__(self, "source", _optional_text("source", self.source))
        object.__setattr__(self, "interrupt_id", _optional_text("interrupt_id", self.interrupt_id))
        object.__setattr__(
            self,
            "approval_schema",
            _optional_text("approval_schema", self.approval_schema),
        )
        object.__setattr__(
            self,
            "evolution_meta",
            _optional_mapping("evolution_meta", self.evolution_meta),
        )
        object.__setattr__(self, "mode", _optional_text("mode", self.mode))
        work_mode = _optional_text("work_mode", self.work_mode).lower()
        if work_mode and work_mode not in _WORK_MODES:
            raise InteractionAnswerError("work_mode must be 'work' or 'code'")
        object.__setattr__(self, "work_mode", work_mode)
        object.__setattr__(
            self,
            "project_dir",
            _optional_text("project_dir", self.project_dir),
        )
        object.__setattr__(self, "cwd", _optional_text("cwd", self.cwd))
        object.__setattr__(self, "trusted_dirs", _trusted_dirs(self.trusted_dirs))
        object.__setattr__(
            self, "run_permissions", _optional_mapping("run_permissions", self.run_permissions)
        )

    @property
    def resumes_interrupted_turn(self) -> bool:
        """Return whether this answer targets a suspended chat execution."""

        if self.source in INTERRUPT_RESUME_SOURCES:
            return True
        payload: dict[str, Any] = {
            "request_id": self.interaction_id,
            "source": self.source,
        }
        if self.approval_schema:
            payload["approval_schema"] = self.approval_schema
        if self.evolution_meta is not None:
            payload["evolution_meta"] = deepcopy(dict(self.evolution_meta))
        return is_interrupt_evolution_approval_answer_payload(payload)

    def to_agent_request(self) -> AgentRequest:
        """Build the existing internal request consumed by Agent Runtime."""

        params: dict[str, Any] = {
            "session_id": self.session_id,
            "request_id": self.interaction_id,
            "answers": [deepcopy(dict(answer)) for answer in self.answers],
            "source": self.source,
            "supports_user_interaction": True,
            "query": "" if self.resumes_interrupted_turn else None,
        }
        optional = {
            "interrupt_id": self.interrupt_id,
            "mode": self.mode,
            "work_mode": self.work_mode,
            "project_dir": self.project_dir,
            "cwd": self.cwd,
            "approval_schema": self.approval_schema,
        }
        params.update({key: value for key, value in optional.items() if value})
        if self.evolution_meta is not None:
            params["evolution_meta"] = deepcopy(dict(self.evolution_meta))
        if self.trusted_dirs:
            params["trusted_dirs"] = list(self.trusted_dirs)
        if self.run_permissions is not None:
            params["run_permissions"] = deepcopy(dict(self.run_permissions))
        return AgentRequest(
            request_id=self.request_id,
            channel_id=self.channel_id,
            session_id=self.session_id,
            req_method=(
                ReqMethod.CHAT_SEND
                if self.resumes_interrupted_turn
                else ReqMethod.CHAT_ANSWER
            ),
            params=params,
            is_stream=self.resumes_interrupted_turn,
        )


__all__ = [
    "USER_INTERACTION_EVENTS",
    "InteractionAnswerError",
    "InteractionAnswerInput",
    "asked_interaction_ids",
    "interaction_ids",
]
