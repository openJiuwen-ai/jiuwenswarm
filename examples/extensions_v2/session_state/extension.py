# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Query host-bound runtime state without collecting context or rendering UI."""

import json

from jiuwenswarm.extensions_v2.event_types.server_run_command import ServerRunCommandResult
from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError


class SessionStateProbe:
    def register(self, registrar) -> None:
        registrar.register_event_handler(
            "server.run_command", self.on_command, {"command": "session_state"}, "user",
        )
        registrar.register_event_handler("session.state", self.on_query, {}, "user")

    async def on_command(self, event, ops, next_handler):
        # Consume the command even when the query fails. Only the error code is public.
        try:
            view = await ops.session.state()
        except SessionQueryError as error:
            return ServerRunCommandResult(text=json.dumps({"error": error.code}))
        return ServerRunCommandResult(text=json.dumps(view, ensure_ascii=False))

    async def on_query(self, event, ops, next_handler):
        # Continue this query; calling state() here would recursively reenter it.
        return await next_handler(event)


def create_extension():
    return SessionStateProbe()
