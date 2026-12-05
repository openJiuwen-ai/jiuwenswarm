# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""No-factory class-rail declarations for swarm-owned team rails.

These rails take no construction params (a bare ``cls()``), so they are declared
with a class ``builder`` rather than a factory function. Only swarm-owned rail
classes live here; the generic openjiuwen rails (``sys_operation`` /
``task_planning`` / ``security`` / ``heartbeat`` / ...) are declared and
registered by openjiuwen itself and referenced by their bare names from
``config_specs``.

Declarations run at import time (the module-level ``harness_element`` calls
populate the catalog). ``registry`` imports this module so the declarations are
present before ``register_from_catalog`` runs.
"""

from __future__ import annotations

from typing import Any

from openjiuwen.agent_teams.harness.manifest import (
    ConstructionInput,
    ElementKind,
    context_field,
    harness_element,
    param_field,
)

from jiuwenswarm.agents.harness.common.rails.avatar_rail import AvatarPromptRail
from jiuwenswarm.agents.harness.common.rails.multimodal_image_rail import (
    MultimodalImageRail,
)
from jiuwenswarm.agents.harness.common.rails.response_prompt_rail import (
    ResponsePromptRail,
)
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import (
    JiuSwarmStreamEventRail,
)
from jiuwenswarm.agents.harness.common.rails.workspace_quota_rail import (
    WorkspaceQuotaRail,
)

# No-parameter swarm-owned rail type names; namespaced under "swarm.".
RESPONSE_PROMPT = "swarm.response_prompt"
STREAM_EVENT = "swarm.stream_event"
AVATAR_PROMPT = "swarm.avatar_prompt"
MULTIMODAL_IMAGE = "swarm.multimodal_image"
WORKSPACE_QUOTA = "swarm.workspace_quota"


class ResponsePromptInput(ConstructionInput):
    """Construction inputs for the response-format prompt rail."""

    channel: str = context_field(
        attr="channel",
        default="default",
        description="Resolved channel key.",
    )
    skip_a2ui: bool = param_field(
        default=False,
        description="Pin the A2UI prompt section off (e.g. group chat members).",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=RESPONSE_PROMPT,
    description="Appends the response-format prompt segment before each model call.",
)
def _build_response_prompt_rail(
    params: dict[str, Any],
    context: Any,
) -> ResponsePromptRail:
    inp = ResponsePromptInput.resolve(params, context)
    rail = ResponsePromptRail()
    rail.set_channel(inp.channel)
    rail.set_skip_a2ui(inp.skip_a2ui)
    return rail


class StreamEventInput(ConstructionInput):
    """Construction inputs for the stream-event rail."""

    role: str = context_field(
        attr="role",
        default="",
        description="Member role ('leader'/'teammate'); empty outside a team.",
    )


@harness_element(
    kind=ElementKind.RAIL,
    name=STREAM_EVENT,
    description="Emits JiuSwarm streaming events across the member's lifecycle.",
)
def _build_stream_event_rail(
    params: dict[str, Any],
    context: Any,
) -> JiuSwarmStreamEventRail:
    inp = StreamEventInput.resolve(params, context)
    return JiuSwarmStreamEventRail(role=inp.role)
harness_element(
    kind=ElementKind.RAIL,
    name=AVATAR_PROMPT,
    description="Injects per-request digital-avatar prompt sections.",
    builder=AvatarPromptRail,
)
harness_element(
    kind=ElementKind.RAIL,
    name=MULTIMODAL_IMAGE,
    description="Feeds request image attachments into the member's model context, "
    "or strips image blocks when the model has no native image input.",
    builder=MultimodalImageRail,
)
harness_element(
    kind=ElementKind.RAIL,
    name=WORKSPACE_QUOTA,
    description="Blocks bash/exec when workspace quota is exhausted.",
    builder=WorkspaceQuotaRail,
)

__all__ = [
    "RESPONSE_PROMPT",
    "STREAM_EVENT",
    "AVATAR_PROMPT",
    "MULTIMODAL_IMAGE",
    "WORKSPACE_QUOTA",
]
