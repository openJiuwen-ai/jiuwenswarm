# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Retire persisted Skill grants within the owning tenant/session."""

import asyncio
import logging

from agent_gateway.common.protocol_ids import is_valid_session_id

from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
    FileSkillGrantStore,
)
from jiuwenswarm.common.utils import get_agent_sessions_dir
from jiuwenswarm.enterprise import is_enterprise

logger = logging.getLogger(__name__)
_REVOCATION_TIMEOUT_SECONDS = 0.3


def existing_session_store(session_id, *, sessions_root=None):
    if not is_valid_session_id(session_id):
        return None
    root = sessions_root or get_agent_sessions_dir()
    store = FileSkillGrantStore(sessions_root=lambda: root)
    session = store.session_directory(session_id)
    if not (session / ".skill_authorization" / "state.json").is_file():
        return None
    return store


async def revoke_skill_authorization(session_id, *, reason, sessions_root=None):
    """Task cancellation retires only this tenant/session's temporary grants."""
    if not is_enterprise() or not is_valid_session_id(session_id) or session_id == "default":
        return
    from openjiuwen.harness.security.skill_authorization.subagent_approval_registry import (
        SubagentApprovalRegistry,
    )

    registry = SubagentApprovalRegistry.peek_instance()
    if registry is not None:
        registry.cancel_session(session_id)
    try:
        root = sessions_root or get_agent_sessions_dir()
        store = FileSkillGrantStore(sessions_root=lambda: root)
        store.stage_revocation(session_id)
        await asyncio.wait_for(
            asyncio.to_thread(store.publish_revocation, session_id),
            timeout=_REVOCATION_TIMEOUT_SECONDS,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        # The pending fence blocks authorization in this process. The next
        # store access retries publication before reading any grant.
        logger.warning(
            "[skill_authorization] revocation pending session=%s reason=%s error=%s",
            session_id, reason, type(exc).__name__,
        )


def clear_deleted_skill_authorization(session_id, *, sessions_root):
    """Tombstone only the validated tenant/session before directory removal."""
    if not is_enterprise():
        return
    from openjiuwen.harness.security.skill_authorization.subagent_approval_registry import (
        SubagentApprovalRegistry,
    )

    registry = SubagentApprovalRegistry.peek_instance()
    if registry is not None:
        registry.cancel_session(session_id)
    store = FileSkillGrantStore(sessions_root=lambda: sessions_root)
    if (store.session_directory(session_id) / ".skill_authorization" / "state.json").is_file():
        store.clear_session(session_id)
