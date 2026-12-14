# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Public field allowlist for the bound-session metadata query."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
import math
from typing import TypedDict
import unicodedata

from openjiuwen.core.events import ExtensionEventBus

from agent_gateway.common.protocol_ids import is_valid_session_id
from jiuwenswarm.extensions_v2.event_types.matching import match_pattern_subset

SESSION_METADATA_EVENT = "session.metadata"
METADATA_FIELDS = (
    "session_id", "title", "type", "mode", "work_mode", "project_id",
    "created_at", "last_message_at", "last_user_message_at", "message_count",
    "pinned", "pin_order", "tags",
)


class SessionMetadataView(TypedDict):
    """Independent public data; no runtime objects, delivery targets or credentials."""

    session_id: str
    title: str
    type: str
    mode: str
    work_mode: str
    project_id: str
    created_at: int | float | None
    last_message_at: int | float | None
    last_user_message_at: int | float | None
    message_count: int
    pinned: bool
    pin_order: int
    tags: list[str]


def _timestamp(value: object) -> bool:
    return value is None or (isinstance(value, (int, float)) and not isinstance(value, bool)
                             and math.isfinite(value) and value >= 0)


def _tags(value: object) -> bool:
    # Match the documented tag storage format without importing an unmerged
    # tag feature. This query never creates, trims or renames persisted labels.
    if not isinstance(value, (list, tuple)) or len(value) > 32:
        return False
    for tag in value:
        if (not isinstance(tag, str) or not 1 <= len(tag) <= 64 or tag != tag.strip()
                or unicodedata.normalize("NFC", tag) != tag
                or any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in tag)):
            return False
    return len(set(value)) == len(value)


def valid_session_metadata_view(value: object) -> bool:
    """Reject unknown public keys and invalid fields rather than stringify them."""
    if value is None:
        return True
    if not isinstance(value, Mapping) or set(value) != set(METADATA_FIELDS):
        return False
    if not isinstance(value["session_id"], str) or not is_valid_session_id(value["session_id"]):
        return False
    if not all(isinstance(value[field], str) for field in ("title", "mode", "work_mode", "project_id")):
        return False
    if value["type"] not in ("chat", "group_chat"):
        return False
    if not all(_timestamp(value[field]) for field in ("created_at", "last_message_at", "last_user_message_at")):
        return False
    for name in ("message_count", "pin_order"):
        if not isinstance(value[name], int) or isinstance(value[name], bool) or value[name] < 0:
            return False
    return isinstance(value["pinned"], bool) and _tags(value["tags"])


def register_session_metadata_event(bus: ExtensionEventBus) -> None:
    """Register an empty-input query and its platform default CORE."""
    from jiuwenswarm.extensions_v2.event_handlers.session_metadata import session_metadata_core
    from jiuwenswarm.extensions_v2.event_types.session_queries import valid_query_input, valid_query_output

    bus.register_event_type(
        SESSION_METADATA_EVENT, match_pattern_subset, session_metadata_core,
        input_validator=partial(valid_query_input, SESSION_METADATA_EVENT),
        output_validator=partial(valid_query_output, SESSION_METADATA_EVENT),
    )
