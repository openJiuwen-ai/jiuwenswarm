# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tool revert for chat sessions (agent-core ``openjiuwen.harness.revert``).

Off unless ``JIUWENSWARM_TOOL_REVERT=1``. Each session gets its own
``RevertManager``, which records what every tool call changes in the directory
the session works in: its project, or its projectless task directory. Its rails
are attached before a round runs, once that directory is known; the agent's own
data workspace is not recorded. Cron runs are not recorded.

The chat is never rolled back. Between rounds a person picks operations from
the session's revert list and confirms the plan (``revert.*`` requests). The model
can ask with its ``revert_operations`` tool, which pauses on the chat's confirm
card. What was reverted reaches the model as a note at the next round.

Limits of this adaptation:
    * One session per directory at a time: a session holds the directory while
      its round or a person's revert runs; a round of another session on the
      same directory meanwhile runs without revert (the core's workspace lock).
    * A session whose directory changes keeps its list but cannot revert any more.
    * The list is found through the live session; after a restart, send a
      message first.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ENV_FLAG = "JIUWENSWARM_TOOL_REVERT"


def tool_revert_enabled() -> bool:
    return os.getenv(ENV_FLAG, "").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class SessionRevert:
    """Tool revert state of one swarm session in this process."""

    session_id: str
    root: Path
    manager: Any = None
    """``RevertManager``, or ``None`` when revert is off for this session."""
    busy_reason: str = ""
    attach_error: str = ""
    permanent_reason: str = ""
    """Why this session cannot revert; empty when it can."""
    deleting: bool = False
    record_session_id: str = ""
    """The id the records are stored under (the DeepAgent session's), taken from the manager's events."""

    @property
    def unavailable(self) -> str:
        return self.permanent_reason or self.attach_error or self.busy_reason

    def records_id(self) -> str:
        """The id to list and plan with: the recorded one, else the agent's loop session, else the swarm id."""
        if self.record_session_id:
            return self.record_session_id
        agent = self.manager.rail().deep_agent if self.manager is not None else None
        loop_session = getattr(agent, "loop_session", None) if agent is not None else None
        if loop_session is not None:
            try:
                sid = str(loop_session.get_session_id() or "")
            except Exception:  # noqa: BLE001 - fall back to the swarm id
                sid = ""
            if sid:
                return sid
        return self.session_id


_SESSIONS: dict[str, SessionRevert] = {}
_KV_STORE: Any = None


def storage_dir() -> Path:
    from jiuwenswarm.common.utils import get_user_workspace_dir

    return get_user_workspace_dir() / "tool-revert"


def _kv_store() -> Any:
    """One SQLite store per process, shared by every session's manager."""
    global _KV_STORE
    if _KV_STORE is None:
        from openjiuwen.core.foundation.store.kv.db_based_kv_store import DbBasedKVStore
        from sqlalchemy.ext.asyncio import create_async_engine

        directory = storage_dir()
        directory.mkdir(parents=True, exist_ok=True)
        _KV_STORE = DbBasedKVStore(create_async_engine(f"sqlite+aiosqlite:///{directory / 'revert.db'}"))
    return _KV_STORE


def get_session(session_id: str) -> SessionRevert | None:
    return _SESSIONS.get(str(session_id or "").strip())


def block_session(session_id: str) -> None:
    """Fence outstanding confirmations as soon as a permanent delete is accepted."""
    entry = get_session(session_id)
    if entry is not None and entry.manager is not None:
        entry.deleting = True
        entry.manager.block_session(session_id)


def unblock_session(session_id: str) -> None:
    """Resume the live chat after its host abandons a delete before disposal."""
    entry = get_session(session_id)
    if entry is not None and entry.deleting and entry.manager is not None:
        entry.manager.unblock_session(session_id)
        entry.deleting = False


async def drain_reverts(session_id: str) -> None:
    entry = get_session(session_id)
    if entry is not None and entry.manager is not None:
        entry.deleting = True
        await entry.manager.drain_reverts(session_id)


def release_workspace(entry: SessionRevert) -> None:
    """Let another session record in the directory; done once a person's revert ends."""
    if entry.manager is not None:
        entry.manager.release_session(entry.records_id())


def _manager_class() -> Any:
    """``RevertManager``, or ``None`` when the installed Core has no Revert module."""
    try:
        from openjiuwen.harness.revert import RevertManager
    except ModuleNotFoundError as exc:
        if exc.name != "openjiuwen.harness.revert":
            raise
        return None
    return RevertManager


def _persisted_manager(session_id: str) -> Any:
    manager_class = _manager_class()
    if manager_class is None:
        logger.warning("[tool_revert] the installed Core lacks Revert; the records of session %s in %s stay",
                       session_id, storage_dir())
        return None
    return manager_class(kv_store=_kv_store(), storage_dir=storage_dir(), storage_owner=session_id)


async def has_stored_session(session_id: str) -> bool:
    if not (storage_dir() / "revert.db").is_file():
        return False
    manager = _persisted_manager(session_id)
    return manager is not None and await manager.stored_session_id(session_id) is not None


async def delete_session(session_id: str) -> None:
    """Purge live or persisted records even when the feature has since been disabled."""
    entry = get_session(session_id)
    manager = entry.manager if entry is not None else None
    if manager is None and (storage_dir() / "revert.db").is_file():
        manager = _persisted_manager(session_id)
    if manager is not None:
        await manager.delete_session(session_id)
    _SESSIONS.pop(session_id, None)


def _listener(entry: SessionRevert):
    def on_event(event: Any) -> None:
        if getattr(event, "session_id", ""):
            entry.record_session_id = event.session_id
        kind = getattr(getattr(event, "kind", None), "value", "")
        if kind in ("available", "round_ready"):
            entry.busy_reason = ""
        elif kind == "unavailable":
            entry.busy_reason = str(getattr(event, "detail", "") or "revert is off for this session")
        if kind == "round_ready" and entry.manager is not None:
            # Between rounds another session on the directory may record.
            entry.manager.release_session(event.session_id)
        logger.info("[tool_revert] %s session=%s round=%s %s", kind, entry.session_id,
                    getattr(event, "round", None), getattr(event, "detail", "") or "")

    return on_event


def interface_language() -> str | None:
    """The language set for the web page, as the revert confirmation reads it: ``cn`` or ``en``."""
    from jiuwenswarm.common.i18n import to_runtime_language
    from jiuwenswarm.enterprise.config.preferred_language import resolve_preferred_language

    return to_runtime_language(resolve_preferred_language())


def _auto_permission_check(deep_agent: Any, tool_name: str, command: str) -> str | None:
    """The deny rules of a permission rail that auto mode wraps, where the core's own check does not look."""
    from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
    from openjiuwen.harness.security.permission_engine.models import PermissionLevel

    for rail in deep_agent.configured_rails():
        base = getattr(rail, "base_rail", None)
        if isinstance(base, PermissionInterruptRail):
            level, rule = base.evaluate_global_policy_directly(tool_name, {"command": command})
            if level == PermissionLevel.DENY:
                return f"the command is denied by the permission policy ({rule})"
    return None


def _new_manager(entry: SessionRevert) -> Any:
    manager_class = _manager_class()
    if manager_class is None:
        return None
    return manager_class(
        kv_store=_kv_store(), storage_dir=storage_dir(), storage_owner=entry.session_id,
        workspace_root=entry.root, on_event=_listener(entry),
        display_language=interface_language,  # A model's revert is confirmed on the page, in its language.
        command_check=_auto_permission_check,
    )


async def attach(deep_agent: Any, session_id: str | None, root: str | Path | None) -> None:
    """Make sure the session's revert rails are on ``deep_agent`` before a round runs.

    ``root`` is the round's working directory. Errors only turn revert off for the
    session; they never stop the round.
    """
    if not tool_revert_enabled():
        return
    sid = str(session_id or "").strip()
    if deep_agent is None or not sid or not root:
        return
    try:
        from jiuwenswarm.server.runtime.session import lifecycle as lc

        if (await asyncio.to_thread(lc.state, "session", sid)).get("deleted"):
            return
        await _attach(deep_agent, sid, Path(root).expanduser().resolve())
    except Exception as exc:  # noqa: BLE001 - revert is optional
        logger.warning("[tool_revert] cannot attach session %s: %s", sid, exc, exc_info=True)
        entry = _SESSIONS.get(sid)
        if entry is not None and not entry.permanent_reason:
            entry.attach_error = f"revert failed to start: {exc}"


async def _attach(deep_agent: Any, sid: str, root: Path) -> None:
    entry = _SESSIONS.get(sid)
    if entry is None:
        entry = SessionRevert(sid, root)
        _SESSIONS[sid] = entry
    if entry.permanent_reason:
        return
    if entry.root != root:
        entry.permanent_reason = f"the working directory changed from {entry.root} to {root}"
        logger.warning("[tool_revert] session %s: %s; revert is off", sid, entry.unavailable)
        return
    if entry.manager is None:
        manager = _new_manager(entry)
        if manager is None:
            entry.permanent_reason = (
                "当前安装的 openJiuwen Core 缺少 Revert 模块，请安装已包含该模块的官方 Core 版本。"
                if interface_language() == "cn" else
                "The installed openJiuwen Core lacks Revert support. Install an official Core revision with Revert."
            )
            logger.error("[tool_revert] %s", entry.unavailable)
            return
        try:
            manager.check_workspace(root)
        except Exception as exc:  # noqa: BLE001 - storage inside the directory
            entry.permanent_reason = str(exc)
            return
        entry.manager = manager
        logger.info("[tool_revert] session %s records %s", sid, root)
    # The core keeps the rails on the session's agent: after a hot reload, and on a rebuilt agent.
    await entry.manager.attach(deep_agent)
    entry.attach_error = ""


def model_view(model: Any) -> dict[str, Any]:
    """``model`` for the page, with the core's texts in the page's language (they are kept in English).

    The reasons, and each action's detail and message: e.g. ``given by the model; runs in /w/x`` reads
    ``模型给出；在 /w/x 执行``. Commands, paths and a program's own output stay as they are.
    """
    view = model.model_dump(mode="json")
    if interface_language() != "cn":
        return view
    from openjiuwen.harness.revert.models import RevertAction
    from openjiuwen.harness.revert.presentation import detail_text
    from openjiuwen.harness.revert.reasons import reason_text

    for operation in view.get("operations") or []:
        if operation.get("reason"):  # An operation in the list. A reason may hold "; " itself: read them one by one.
            parts = operation.get("reasons") or operation["reason"].split("; ")  # Split only for a Core without them.
            operation["reasons"] = [reason_text(part, True) for part in parts]
            operation["reason"] = "；".join(operation["reasons"])
        if operation.get("blockers"):  # An operation in a plan or a result.
            operation["blockers"] = [reason_text(reason, True) for reason in operation["blockers"]]
        for action in operation.get("actions") or []:  # Approvals name actions by id, never by these texts.
            action["detail"] = detail_text(RevertAction.model_validate(action), True)
            if action.get("message"):
                action["message"] = reason_text(action["message"], True)
    return view
