# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Sticky session → Worker routing.

Desktop AgentServer runs one primary Worker. The spare slot is reserved for
a later warm standby and is not started in phase 2.
"""

from __future__ import annotations

from collections import OrderedDict


class SessionAffinity:
    """Pin each session to one Worker id."""

    DEFAULT_MAX_SESSIONS = 4096

    def __init__(self, primary_id: str = "primary", max_sessions: int = DEFAULT_MAX_SESSIONS) -> None:
        if max_sessions < 1:
            raise ValueError("max_sessions must be >= 1")
        self._primary_id = primary_id
        self._max_sessions = max_sessions
        # Bounded LRU: long-running supervisors keep seeing fresh session ids,
        # and without a cap the mapping grows without bound.
        self._sessions: OrderedDict[str, str] = OrderedDict()

    @property
    def primary_id(self) -> str:
        return self._primary_id

    def worker_for(self, session_id: str | None) -> str:
        sid = str(session_id or "").strip()
        if not sid:
            return self._primary_id
        if sid in self._sessions:
            self._sessions.move_to_end(sid)
            return self._sessions[sid]
        worker_id = self._primary_id
        self._sessions[sid] = worker_id
        if len(self._sessions) > self._max_sessions:
            # Evict the least recently active session; its next request
            # re-pins to the primary worker exactly like a fresh session.
            self._sessions.popitem(last=False)
        return worker_id

    def forget(self, session_id: str) -> None:
        self._sessions.pop(str(session_id or "").strip(), None)

    def clear(self) -> None:
        self._sessions.clear()
