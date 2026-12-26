# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Mark a new session for review in its shared extension_data."""

import logging

logger = logging.getLogger("jiuwenswarm.server.extensions.example.session_create")


class SessionReview:
    def register(self, registrar):
        registrar.register_event_handler("session.create", self.on_create, {}, "user")

    async def on_create(self, event, ops, next_handler):
        await ops.session.update_metadata({"review_stage": "pending"})
        logger.info(
            "[session-create] session=%s mode=%s work_mode=%s",
            ops.session_context.session_id, event.event_input.mode, event.event_input.work_mode,
        )
        return await next_handler(event)


def create_extension():
    return SessionReview()
