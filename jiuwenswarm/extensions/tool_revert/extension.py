# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway side of tool revert: forward ``revert.*`` from the web page to the AgentServer.

The Gateway forwards only the methods it lists. This plugin registers the revert
methods on the web channel and passes each request to the AgentServer, where
``ToolRevertAdapter`` handles it. Off unless ``JIUWENSWARM_TOOL_REVERT=1``; while
off, the methods answer ``APPLICATION_PLUGIN_DISABLED`` and the page hides its
entry.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from agent_gateway.routing.e2a_proxy import proxy_unary_request

from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions.sdk import ApplicationPluginExtension, ApplicationPluginServices
from jiuwenswarm.server.runtime.tool_revert_runtime import tool_revert_enabled


class _GatewayMethod(StrEnum):
    """The pinned protocol does not list these; the proxy reads ``.value`` and sends the string."""

    ROUNDS = ReqMethod.REVERT_ROUNDS.value
    PLAN = ReqMethod.REVERT_PLAN.value
    APPLY = ReqMethod.REVERT_APPLY.value
    DECLINE = ReqMethod.REVERT_DECLINE.value


# Applying runs revert commands and reinstalls packages; give it time.
_TIMEOUT_SECONDS = 600


class ToolRevertApplicationPlugin(ApplicationPluginExtension):
    """Expose the revert RPCs through the Web channel."""

    plugin_id = "tool-revert"

    def is_enabled(self) -> bool:
        return tool_revert_enabled()

    async def initialize(self, config: Any) -> None:
        del config

    async def shutdown(self) -> None:
        return None

    def bind_web_channel(self, channel: Any, services: ApplicationPluginServices) -> None:
        agent_client = services.require_agent_client()

        def forward(method: _GatewayMethod):
            async def handler(ws, req_id, params, session_id):  # noqa: ANN001
                params = params if isinstance(params, dict) else {}
                await proxy_unary_request(
                    channel=channel, agent_client=agent_client, ws=ws, req_id=req_id,
                    req_method=method, params=params,
                    session_id=str(params.get("session_id") or session_id or "") or None,
                    user_id=channel.connection_user_id(ws),
                    timeout_seconds=_TIMEOUT_SECONDS, label=method.value,
                    # The AgentServer always names its error; a missing code is a server fault.
                    default_error_code="INTERNAL_ERROR",
                )

            return handler

        for method in _GatewayMethod:
            channel.register_method(method.value, forward(method))


async def register_extensions(registry: Any) -> list[ToolRevertApplicationPlugin]:
    extension = ToolRevertApplicationPlugin()
    registry.register_application_plugin(extension)
    return [extension]
