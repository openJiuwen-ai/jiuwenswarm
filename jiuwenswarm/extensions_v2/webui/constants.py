# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WebUI extension constants: events, slots and size limits."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from importlib.resources import files
from types import MappingProxyType
from typing import Final


class WebUIEvent(StrEnum):
    """Event names shared by the extension bus and the browser bridge."""

    RENDER = "ui.render"
    READY = "ui.ready"
    SELECT = "ui.select"
    CLICK = "ui.click"
    CHANGE = "ui.change"
    VALUES_CHANGE = "ui.values_change"
    PRESS_ENTER = "ui.press_enter"
    SEARCH = "ui.search"
    CLEAR = "ui.clear"
    OK = "ui.ok"
    CANCEL = "ui.cancel"
    ARTIFACT_PREVIEWERS_LIST = "ui.artifact.previewers.list"
    ARTIFACT_PREVIEW_OPEN = "ui.artifact.preview.open"
    ARTIFACT_PREVIEW_CLOSE = "ui.artifact.preview.close"


# Downstream frames consumed by the browser.
FRAME_RENDER: Final[str] = "webui.render"
FRAME_CLEAR: Final[str] = "webui.render.clear"
FRAME_RENDER_ERROR: Final[str] = "webui.render.error"

# Wire value mirrored by the browser's WEBUI_CLEAR_REASON_SHUTDOWN contract constant.
CLEAR_REASON_SHUTDOWN: Final[str] = "shutdown"

# Upstream events: all enter the event chain through the single method webui.dispatch.
UPSTREAM_EVENTS: Final[frozenset[str]] = frozenset(
    {
        WebUIEvent.READY.value,
        WebUIEvent.SELECT.value,
        WebUIEvent.CLICK.value,
        WebUIEvent.CHANGE.value,
        WebUIEvent.VALUES_CHANGE.value,
        WebUIEvent.PRESS_ENTER.value,
        WebUIEvent.SEARCH.value,
        WebUIEvent.CLEAR.value,
        WebUIEvent.OK.value,
        WebUIEvent.CANCEL.value,
    }
)

# Slot mount acknowledgement: the instance does not exist yet, so Liveness is not checked.
SLOT_READY_EVENT: Final[str] = WebUIEvent.READY.value

RENDERER_WEBUI_TREE: Final[str] = "webui-tree"
RENDER_SCHEMA_VERSION: Final[int] = 1
DEFAULT_CHANNEL_ID: Final[str] = "web"


class SlotScope(StrEnum):
    """Whether a slot is tied to one chat or to one browser connection."""

    SESSION = "session"
    APPLICATION = "application"


@dataclass(frozen=True, slots=True)
class SlotSpec:
    """One allowlisted slot. New positions are new rows, not new branches."""

    capacity: str
    scope: SlotScope
    additional_scopes: tuple[SlotScope, ...] = ()
    # Optional per-slot instance cap. It is independent of the global
    # MAX_INSTANCES_PER_SESSION budget and only rejects newly created instances.
    max_instances: int | None = None

    def accepts_scope(self, scope: str) -> bool:
        """Accept only the default or explicitly declared alternate scopes."""
        return scope in (self.scope, *self.additional_scopes)


WEBUI_RESOURCES: Final = files("jiuwenswarm").joinpath("resources", "extensions_v2", "webui")


# The publisher and AgentServer read the same packaged catalog as the browser.
# AgentServer participation is explicitly declared. Drafts exist only in the browser.
SLOT_CATALOG: Final = MappingProxyType({
    row["id"]: row
    for row in json.loads(WEBUI_RESOURCES.joinpath("slots.json").read_text("utf-8"))
})


def _agentserver_slot_specs() -> Mapping[str, SlotSpec]:
    specs = {}
    for slot_id, row in SLOT_CATALOG.items():
        policy = row.get("agentServer")
        if policy is None:
            continue
        scopes = tuple(SlotScope(scope) for scope in row["scopes"] if scope != "draft")
        specs[slot_id] = SlotSpec(
            capacity=row["display"],
            scope=scopes[0],
            additional_scopes=scopes[1:],
            max_instances=row["maxVisible"] if policy.get("limitToVisible") else None,
        )
    return MappingProxyType(specs)


SLOT_SPECS: Final[Mapping[str, SlotSpec]] = _agentserver_slot_specs()


# Capacity of the conversation slots. Application slots live only in SLOT_SPECS.
SESSION_SLOTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        slot_id: spec.capacity
        for slot_id, spec in SLOT_SPECS.items()
        if spec.scope is SlotScope.SESSION
    }
)


def slot_spec(slot_id: str) -> SlotSpec | None:
    """Return the allowlisted definition, or None when the slot is unknown."""

    return SLOT_SPECS.get(slot_id)

# Size limits: the first four match the existing wire truncation budget.
MAX_DEPTH: Final[int] = 8
MAX_PROP_DEPTH: Final[int] = MAX_DEPTH * 3
MAX_LIST_ITEMS: Final[int] = 100
MAX_TEXT_BYTES: Final[int] = 16 * 1024
MAX_NODES: Final[int] = 512
MAX_FRAME_BYTES: Final[int] = 256 * 1024
MAX_INSTANCES_PER_SESSION: Final[int] = 32
MAX_ACTION_ARGS_BYTES: Final[int] = 8 * 1024

# Error codes shared by downstream error frames and upstream receipts.
CODE_SCHEMA_ERROR: Final[str] = "SCHEMA_ERROR"
CODE_TARGET_INACTIVE: Final[str] = "TARGET_INACTIVE"
CODE_DELIVERY_FAILED: Final[str] = "DELIVERY_FAILED"
CODE_SESSION_MISMATCH: Final[str] = "SESSION_MISMATCH"
CODE_WEBUI_DISABLED: Final[str] = "WEBUI_UNAVAILABLE"
CODE_NO_CONTRIBUTION: Final[str] = "NO_CONTRIBUTION"
CODE_CONNECTION_REQUIRED: Final[str] = "CONNECTION_REQUIRED"
CODE_CHANNEL_UNSUPPORTED: Final[str] = "CHANNEL_UNSUPPORTED"
CODE_PREVIEW_TIMEOUT: Final[str] = "PREVIEW_TIMEOUT"
CODE_FILE_TOO_LARGE: Final[str] = "FILE_TOO_LARGE"
CODE_FILE_UNAVAILABLE: Final[str] = "FILE_UNAVAILABLE"
CODE_FILE_VERSION_MISMATCH: Final[str] = "FILE_VERSION_MISMATCH"
CODE_REF_INVALID: Final[str] = "REF_INVALID"
CODE_REF_EXPIRED: Final[str] = "REF_EXPIRED"
CODE_REF_REVOKED: Final[str] = "REF_REVOKED"
CODE_PERMISSION_DENIED: Final[str] = "PERMISSION_DENIED"
CODE_PLUGIN_INACTIVE: Final[str] = "PLUGIN_INACTIVE"
