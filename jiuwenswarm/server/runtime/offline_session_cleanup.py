# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runtime-owned cleanup for persisted Sessions while AgentServer is offline."""

from __future__ import annotations

import asyncio
import logging

from jiuwenswarm.runtime.service import AgentRuntime
from jiuwenswarm.runtime.session_delete import SessionDeleteResult
from jiuwenswarm.runtime.session_lifecycle import RuntimeParticipantRegistry

logger = logging.getLogger(__name__)


async def delete_offline_session(
    *,
    channel_id: str,
    session_id: str,
) -> SessionDeleteResult:
    """Delete a local orphan through Runtime without attempting remote KVC work."""
    from jiuwenswarm.server.runtime import tool_revert_runtime
    from jiuwenswarm.server.runtime.session import lifecycle as lc
    from jiuwenswarm.server.runtime.session.session_archive import SessionArchiveService

    try:
        lc.validate_id(session_id)
    except lc.LifecycleError as exc:
        return SessionDeleteResult.failure(session_id, code=exc.code, message=str(exc))

    runtime = AgentRuntime(participant_registry=RuntimeParticipantRegistry())
    try:
        if (await asyncio.to_thread(lc.session_delete_pending, session_id)
                or await tool_revert_runtime.has_stored_session(session_id)):
            service = SessionArchiveService(runtime)
            try:
                result = await service.delete_offline_and_wait(session_id, channel_id)
            finally:
                await service.close()
        else:
            result = await runtime.delete_session(channel_id=channel_id, session_id=session_id)
    except BaseException:
        try:
            await runtime.close()
        except BaseException:
            logger.warning(
                "Offline Session Runtime cleanup failed after delete error: session_id=%s",
                session_id,
                exc_info=True,
            )
        raise

    try:
        await runtime.close()
    except Exception:
        logger.warning(
            "Offline Session Runtime cleanup failed after delete completed: session_id=%s",
            session_id,
            exc_info=True,
        )
    return result


__all__ = ["delete_offline_session"]
