# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Register label Ops without putting storage implementations into the catalog."""

from openjiuwen.core.events import EventHandlerOps, EventHandlerOpsBuilder

from jiuwenswarm.extensions_v2.event_types.session_tags import SessionTagError, TagAction


def add_session_tag_methods(builder: EventHandlerOpsBuilder, service) -> None:
    async def tags(ops: EventHandlerOps) -> list[str]:
        if service is None:
            raise SessionTagError("TAG_SERVICE_UNAVAILABLE")
        return await service.tags(ops)

    async def tag(
        ops: EventHandlerOps, tag: str, *, action: TagAction = "add", new_tag: str | None = None,
    ) -> dict:
        if service is None:
            raise SessionTagError("TAG_SERVICE_UNAVAILABLE")
        return await service.tag(ops, tag, action=action, new_tag=new_tag)

    builder.add_method("session", "tags", tags)
    builder.add_method("session", "tag", tag)
