# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Build the workspace-scoped AIGC marking tool for Xiaoyi Work."""

import logging

from openjiuwen.core.foundation.tool import Tool
from openjiuwen.harness.tools.aigc_marker import MarkerProvenance, create_aigc_marker_tools

logger = logging.getLogger(__name__)
AIGC_MARK_FILE = "aigc_mark_file"

# Keep the service identity used by the original aigc-marker-win skill.
_PROVENANCE = MarkerProvenance(
    content_producer="001191320114777023172010000",
    content_propagator="001191320114777023172010000",
    id_prefix="voiceassistant",
)


def build_aigc_mark_file_tool(workspace: str, agent_id: str | None = None) -> Tool | None:
    """Expose the marker in a dedicated deliverable directory."""
    try:
        tools = create_aigc_marker_tools(workspace, provenance=_PROVENANCE, agent_id=agent_id)
    except (OSError, ValueError) as exc:
        logger.warning("AIGC marker workspace is unavailable: %s", exc)
        return None
    return next((tool for tool in tools if tool.card.name == AIGC_MARK_FILE), None)
