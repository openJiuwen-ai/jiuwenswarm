# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise current-session tag Ops without collecting context or rendering UI."""

import json
import shlex

from jiuwenswarm.extensions_v2.event_types.server_run_command import ServerRunCommandResult
from jiuwenswarm.extensions_v2.event_types.session_tags import SessionTagError


class SessionTagsExample:
    def register(self, registrar) -> None:
        registrar.register_event_handler(
            "server.run_command", self.on_command, {"command": "session_tag"}, "user",
        )
        registrar.register_event_handler("session.tags", self.on_query, {}, "user")
        registrar.register_event_handler("session.tag", self.on_change, {}, "user")

    async def on_command(self, event, ops, next_handler):
        del next_handler
        action, _, label = event.event_input.args.strip().partition(" ")
        try:
            if action == "read" and not label:
                result = {"tags": await ops.session.tags()}
            elif action in ("add", "remove") and label:
                result = await ops.session.tag(label, action=action)
            elif action == "rename":
                try:
                    labels = shlex.split(label)
                except ValueError:
                    labels = []
                if len(labels) != 2:
                    result = {"error": "EXPECTED_RENAME_OLD_AND_NEW"}
                else:
                    result = await ops.session.tag(labels[0], action="rename", new_tag=labels[1])
            else:
                result = {"error": "EXPECTED_READ_ADD_REMOVE_OR_RENAME"}
        except SessionTagError as error:
            result = {"error": error.code}
        return ServerRunCommandResult(text=json.dumps(result, ensure_ascii=False))

    async def on_query(self, event, ops, next_handler):
        # Continue the query rather than recursively calling tags() here.
        return await next_handler(event)

    async def on_change(self, event, ops, next_handler):
        # Add label policies here; persistence remains the platform CORE's job.
        return await next_handler(event)


def create_extension():
    return SessionTagsExample()
