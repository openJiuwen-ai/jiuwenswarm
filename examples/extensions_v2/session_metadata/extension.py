# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Query bound-session public metadata without collecting context or rendering UI."""

import json

from jiuwenswarm.extensions_v2.event_types.server_run_command import ServerRunCommandResult


class SessionMetadataProbe:
    def register(self, registrar) -> None:
        registrar.register_event_handler(
            "server.run_command", self.on_command, {"command": "session_metadata"}, "user",
        )
        registrar.register_event_handler("session.metadata", self.on_query, {}, "user")

    async def on_command(self, event, ops, next_handler):
        return ServerRunCommandResult(text=json.dumps({
            "session_id": await ops.session.id(),
            "metadata": await ops.session.metadata(),
            "surfaces": await ops.session.surfaces(),
            "version": await ops.session.version(),
        }, ensure_ascii=False))

    async def on_query(self, event, ops, next_handler):
        # Observe around next; calling metadata() here would recursively reenter.
        return await next_handler(event)


def create_extension():
    return SessionMetadataProbe()
