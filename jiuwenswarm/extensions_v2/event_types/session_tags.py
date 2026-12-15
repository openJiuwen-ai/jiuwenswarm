# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Current-session label contracts and event registration."""

from collections.abc import Mapping
from typing import Literal, NotRequired, TypedDict
import unicodedata

from openjiuwen.core.events import ExtensionEventBus

from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

SESSION_TAGS_EVENT = "session.tags"
SESSION_TAG_EVENT = "session.tag"
MAX_TAG_LENGTH = 64
MAX_SESSION_TAGS = 32
TagAction = Literal["add", "remove", "rename"]


class SessionTagInput(TypedDict):
    """One label change; the target Session is host-bound outside the payload."""

    tag: str
    action: TagAction
    new_tag: NotRequired[str]


class SessionTagResult(TypedDict):
    """The collection observed at commit and whether that operation changed it."""

    tags: list[str]
    changed: bool


class SessionTagError(RuntimeError):
    """A stable label error without paths, identities or storage diagnostics."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"session tags failed: {code}")


class SessionTagDenied(SessionTagError):
    """A deliberate pre-commit policy denial, distinct from empty labels."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__("DENIED")


def normalize_tag(value: object) -> str:
    """Normalize NFC and edge whitespace, rejecting controls even at the edges."""
    if not isinstance(value, str) or any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value):
        raise SessionTagError("INVALID_TAG")
    normalized = unicodedata.normalize("NFC", value).strip()
    if not 1 <= len(normalized) <= MAX_TAG_LENGTH:
        raise SessionTagError("INVALID_TAG")
    return normalized


def normalize_tag_input(tag: object, action: TagAction, *, new_tag: object = None) -> SessionTagInput:
    """Validate operation-specific arguments while keeping legacy inputs intact."""
    if action not in ("add", "remove", "rename"):
        raise SessionTagError("INVALID_TAG_ACTION")
    value: SessionTagInput = {"tag": normalize_tag(tag), "action": action}
    if action == "rename":
        if new_tag is None:
            raise SessionTagError("INVALID_TAG_INPUT")
        value["new_tag"] = normalize_tag(new_tag)
    elif new_tag is not None:
        raise SessionTagError("INVALID_TAG_INPUT")
    return value


def valid_tags(value: object) -> bool:
    if not isinstance(value, (list, tuple)) or len(value) > MAX_SESSION_TAGS:
        return False
    try:
        return all(normalize_tag(item) == item for item in value) and len(set(value)) == len(value)
    except SessionTagError:
        return False


def valid_tags_input(value: object) -> bool:
    return isinstance(value, Mapping) and not value


def valid_tag_input(value: object) -> bool:
    from jiuwenswarm.extensions_v2.session_tags.dispatch import current_tag_frame

    frame = current_tag_frame()
    if frame is None or not isinstance(value, Mapping):
        return False
    expected = {"tag", "action", "new_tag"} if frame.action == "rename" else {"tag", "action"}
    if set(value) != expected:
        return False
    if value["action"] != frame.action:
        return False
    if frame.action == "rename" and value["tag"] != frame.source_tag:
        return False
    try:
        normalize_tag_input(value["tag"], value["action"], new_tag=value.get("new_tag"))
        return True
    except SessionTagError:
        return False


def valid_denial(value: object) -> bool:
    return (isinstance(value, Mapping) and set(value) == {"deny"}
            and isinstance(value["deny"], str) and 1 <= len(value["deny"].strip()) <= 512)


def valid_tags_output(value: object) -> bool:
    return valid_denial(value) or (
        isinstance(value, Mapping) and set(value) == {"value"} and valid_tags(value["value"])
    )


def valid_tag_output(value: object) -> bool:
    if valid_denial(value):
        return True
    if not isinstance(value, Mapping) or set(value) != {"value"}:
        return False
    result = value["value"]
    return (isinstance(result, Mapping) and set(result) == {"tags", "changed"}
            and valid_tags(result["tags"]) and isinstance(result["changed"], bool))


def register_session_tag_events(bus: ExtensionEventBus) -> None:
    from jiuwenswarm.extensions_v2.event_handlers.session_tags import session_tag_core, session_tags_core

    bus.register_event_type(
        SESSION_TAGS_EVENT, match_pattern_subset, session_tags_core,
        input_validator=valid_tags_input, output_validator=valid_tags_output,
    )
    bus.register_event_type(
        SESSION_TAG_EVENT, match_pattern_subset, session_tag_core,
        input_validator=valid_tag_input, output_validator=valid_tag_output,
    )
