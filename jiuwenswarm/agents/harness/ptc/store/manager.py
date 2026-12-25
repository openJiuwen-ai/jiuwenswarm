# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Process-local lazy owner for per-session PTC stores."""

from __future__ import annotations

from jiuwenswarm.agents.harness.ptc.store.program_store import ProgramStore
from jiuwenswarm.agents.harness.ptc.store.session_store import (
    DEFAULT_SESSION_BYTES,
    PTCSessionStore,
)


class PTCSessionStoreManager:
    """Keep lightweight session indexes and create isolated per-run views."""

    def __init__(
        self,
        *,
        max_session_bytes: int = DEFAULT_SESSION_BYTES,
        max_key_length: int = 256,
    ) -> None:
        self._max_session_bytes = max_session_bytes
        self._max_key_length = max_key_length
        self._stores: dict[str, PTCSessionStore] = {}

    def get_session_store(self, session_id: str, *, max_key_length: int | None = None) -> PTCSessionStore:
        effective_key_length = (
            self._max_key_length if max_key_length is None else max_key_length
        )
        store = self._stores.get(session_id)
        if store is None:
            store = PTCSessionStore(
                session_id,
                max_session_bytes=self._max_session_bytes,
                max_key_length=effective_key_length,
            )
            self._stores[session_id] = store
        elif max_key_length is not None:
            store.max_key_length = effective_key_length
        return store

    def create_program_store(
        self,
        *,
        session_id: str,
        run_id: str,
        max_key_length: int = 256,
        max_value_bytes: int = 16 * 1024 * 1024,
        max_desc_chars: int = 1_024,
        max_session_bytes: int | None = None,
    ) -> ProgramStore:
        if max_session_bytes is not None:
            self._max_session_bytes = max_session_bytes
            existing = self._stores.get(session_id)
            if existing is not None:
                existing.max_session_bytes = max_session_bytes
        store = self.get_session_store(session_id, max_key_length=max_key_length)
        return ProgramStore(
            session_store=store,
            run_id=run_id,
            max_key_length=max_key_length,
            max_value_bytes=max_value_bytes,
            max_desc_chars=max_desc_chars,
        )

    def evict(self, session_id: str) -> None:
        self._stores.pop(session_id, None)


_GLOBAL_PTC_STORE_MANAGER: PTCSessionStoreManager | None = None


def get_ptc_store_manager() -> PTCSessionStoreManager:
    global _GLOBAL_PTC_STORE_MANAGER
    if _GLOBAL_PTC_STORE_MANAGER is None:
        _GLOBAL_PTC_STORE_MANAGER = PTCSessionStoreManager()
    return _GLOBAL_PTC_STORE_MANAGER


def evict_ptc_store_cache(session_id: str) -> None:
    if _GLOBAL_PTC_STORE_MANAGER is not None:
        _GLOBAL_PTC_STORE_MANAGER.evict(session_id)


__all__ = [
    "PTCSessionStoreManager",
    "evict_ptc_store_cache",
    "get_ptc_store_manager",
]
