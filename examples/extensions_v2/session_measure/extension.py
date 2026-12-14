# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Observe host measurements and inspect receipts without any UI rendering."""

from collections import deque
from collections.abc import Mapping
import json
import logging

from jiuwenswarm.common import paths
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.extensions_v2.event_types.server_run_command import ServerRunCommandResult

logger = logging.getLogger(__name__)


def _plain(value):
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _identity(context):
    return TenantContext.current_tenant_key(), paths.get_agent_sessions_dir(), context.session_id


class SessionMeasureProbe:
    def __init__(self) -> None:
        # A bounded diagnostic buffer, not a second usage database.
        self._notifications = deque(maxlen=64)

    def register(self, registrar) -> None:
        registrar.register_event_handler("session.measure", self.on_measure, {}, "user")
        registrar.register_event_handler(
            "server.run_command", self.on_command, {"command": "session_measure"}, "user",
        )

    async def on_measure(self, event, ops, next_handler):
        context = ops.session_context
        observation = _plain(event.event_input)
        logger.info("session.measure session=%s changed=%s turns=%s", context.session_id,
                    observation["changed"], observation.get("turns"))
        result = await next_handler(event)
        self._notifications.append((_identity(context), observation))
        return result

    async def on_command(self, event, ops, next_handler):
        receipt = await ops.session.measure()
        usage = await ops.session.usage()
        turns = await ops.session.turns()
        key = _identity(ops.session_context)
        notifications = [value for identity, value in self._notifications if identity == key]
        return ServerRunCommandResult(text=json.dumps({
            "session_id": ops.session_context.session_id, "receipt": receipt,
            "usage": _plain(usage), "turns": turns, "notifications": notifications,
        }, ensure_ascii=False))


def create_extension():
    return SessionMeasureProbe()
