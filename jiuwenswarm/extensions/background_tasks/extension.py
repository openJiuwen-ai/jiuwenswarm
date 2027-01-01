# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Register unary Web controls without modifying the external Gateway."""

from enum import StrEnum
from functools import partial
from typing import Any

from agent_gateway.extensions.sdk import ApplicationPluginExtension
from agent_gateway.routing.e2a_proxy import proxy_unary_request

from jiuwenswarm.common.schema.message import ReqMethod


class _Method(StrEnum):
    """Gateway tracing needs .value and the E2A encoder accepts strings."""

    LIST = ReqMethod.BACKGROUND_TASK_LIST.value
    CANCEL = ReqMethod.BACKGROUND_TASK_CANCEL.value
    REMOVE = ReqMethod.BACKGROUND_TASK_REMOVE.value
    MOVE = ReqMethod.BACKGROUND_TASK_MOVE.value


class BackgroundTasksExtension(ApplicationPluginExtension):
    plugin_id = "background-tasks"

    async def initialize(self, config: Any) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    def bind_web_channel(self, channel: Any, services: Any) -> None:
        async def forward(method: _Method, ws: Any, req_id: str, params: dict, session_id: str | None) -> None:
            await proxy_unary_request(
                channel=channel, ws=ws, req_id=req_id, agent_client=services.require_agent_client(),
                req_method=method, params=params, session_id=params.get("session_id") or session_id,
                user_id=channel.connection_user_id(ws), drop_params=("user_id",),
                metadata={"app_id": getattr(ws, "_jiuwen_app_id", None) or "default"},
                timeout_seconds=15, label=method.value,
            )

        for method in _Method:
            channel.register_method(method.value, partial(forward, method), local_only=True)


async def register_extensions(registry: Any) -> list[BackgroundTasksExtension]:
    extension = BackgroundTasksExtension()
    registry.register_application_plugin(extension)
    return [extension]
