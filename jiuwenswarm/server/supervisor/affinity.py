# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Sticky session → Worker routing.

Desktop AgentServer runs one primary Worker. The spare slot is reserved for
a later warm standby and is not started in phase 2.
"""

from __future__ import annotations

from collections import OrderedDict

_MAX_SESSIONS = 4096


class SessionAffinity:
    """Pin each session to one Worker id with bounded LRU retention."""

    def __init__(
        self,
        primary_id: str = "primary",
        *,
        max_sessions: int = _MAX_SESSIONS,
    ) -> None:
        if max_sessions < 1:
            raise ValueError("max_sessions must be at least 1")
        self._primary_id = primary_id
        self._max_sessions = max_sessions
        self._sessions: OrderedDict[str, str] = OrderedDict()

    @property
    def primary_id(self) -> str:
        return self._primary_id

    def worker_for(self, session_id: str | None) -> str:
        sid = str(session_id or "").strip()
        if not sid:
            return self._primary_id
        worker_id = self._sessions.get(sid)
        if worker_id is not None:
            self._sessions.move_to_end(sid)
            return worker_id
        self._sessions[sid] = self._primary_id
        if len(self._sessions) > self._max_sessions:
            self._sessions.popitem(last=False)
        return self._primary_id

    def forget(self, session_id: str) -> None:
        self._sessions.pop(str(session_id or "").strip(), None)

    def clear(self) -> None:
        self._sessions.clear()
