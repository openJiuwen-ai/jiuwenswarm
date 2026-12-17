# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Per-run staged view over a :class:`PTCSessionStore`."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from jiuwenswarm.agents.harness.ptc.runtime.base import (
    PTCProgramStore,
    PTCStoreError,
    PTCStoreErrorCode,
    StoreRunTelemetry,
)
from jiuwenswarm.agents.harness.ptc.store.records import (
    normalize_desc,
    validate_and_classify_json,
    validate_key,
)
from jiuwenswarm.agents.harness.ptc.store.session_store import PTCSessionStore


@dataclass(frozen=True, slots=True)
class _StagedValue:
    value_json: str
    desc: str


class ProgramStore(PTCProgramStore):
    """Small transactional interface for one isolated PTC Script Run."""

    def __init__(
        self,
        *,
        session_store: PTCSessionStore,
        run_id: str,
        max_key_length: int = 256,
        max_value_bytes: int = 16 * 1024 * 1024,
        max_desc_chars: int = 1_024,
    ) -> None:
        self._session_store = session_store
        self._run_id = run_id
        self._max_key_length = max_key_length
        self._max_value_bytes = max_value_bytes
        self._max_desc_chars = max_desc_chars
        self._staged: dict[str, _StagedValue] = {}
        self._lock = asyncio.Lock()
        self._prepared = False
        self._state = "pending"
        self._telemetry = StoreRunTelemetry()

    async def prepare(self) -> None:
        async with self._lock:
            if not self._prepared:
                await self._session_store.prepare()
                self._prepared = True

    def index(self):
        return self._session_store.index()

    async def read(self, key: str) -> tuple[bool, str | None]:
        validate_key(key, max_length=self._max_key_length)
        async with self._lock:
            staged = self._staged.get(key)
            if staged is not None:
                self._telemetry = StoreRunTelemetry(
                    writes=self._telemetry.writes,
                    write_keys=self._telemetry.write_keys,
                    write_bytes=self._telemetry.write_bytes,
                    loads=self._telemetry.loads,
                    staged_hits=self._telemetry.staged_hits + 1,
                    rejected=self._telemetry.rejected,
                    session_store_bytes=self._session_store.file_bytes,
                )
                return True, staged.value_json
            found, value = await self._session_store.read_live(key)
            self._telemetry = StoreRunTelemetry(
                writes=self._telemetry.writes,
                write_keys=self._telemetry.write_keys,
                write_bytes=self._telemetry.write_bytes,
                loads=self._telemetry.loads + 1,
                staged_hits=self._telemetry.staged_hits,
                rejected=self._telemetry.rejected,
                session_store_bytes=self._session_store.file_bytes,
            )
            return found, value

    async def stage(self, key: str, value_json: str, desc: str | None = None) -> None:
        validate_key(key, max_length=self._max_key_length)
        _, value_bytes = validate_and_classify_json(value_json)
        if value_bytes > self._max_value_bytes:
            self._telemetry = StoreRunTelemetry(
                writes=self._telemetry.writes,
                write_keys=self._telemetry.write_keys,
                write_bytes=self._telemetry.write_bytes,
                loads=self._telemetry.loads,
                staged_hits=self._telemetry.staged_hits,
                rejected=self._telemetry.rejected + 1,
                session_store_bytes=self._telemetry.session_store_bytes,
            )
            raise PTCStoreError(
                "PTC store value quota exceeded",
                code=PTCStoreErrorCode.QUOTA_EXCEEDED,
                error_name="RangeError",
            )
        normalized = normalize_desc(desc, max_chars=self._max_desc_chars)
        async with self._lock:
            if self._state != "pending":
                raise PTCStoreError(
                    "PTC program store is no longer writable",
                    code=PTCStoreErrorCode.CANCELLED,
                )
            if normalized is None or normalized == "":
                previous = self._staged.get(key)
                if previous is not None:
                    normalized = previous.desc
                else:
                    normalized = next((entry.desc for entry in self._session_store.index() if entry.key == key), "")
            candidate = dict(self._staged)
            candidate[key] = _StagedValue(value_json=value_json, desc=normalized)
            projected_bytes = await self._session_store.estimate_commit_bytes(
                self._run_id,
                tuple((name, item.value_json, item.desc) for name, item in candidate.items()),
            )
            if projected_bytes > self._session_store.max_session_bytes:
                self._telemetry = StoreRunTelemetry(
                    writes=self._telemetry.writes,
                    write_keys=self._telemetry.write_keys,
                    write_bytes=self._telemetry.write_bytes,
                    loads=self._telemetry.loads,
                    staged_hits=self._telemetry.staged_hits,
                    rejected=self._telemetry.rejected + 1,
                    session_store_bytes=self._telemetry.session_store_bytes,
                )
                raise PTCStoreError(
                    "PTC session store quota exceeded",
                    code=PTCStoreErrorCode.QUOTA_EXCEEDED,
                    error_name="RangeError",
                )
            self._staged = candidate

    async def commit(self) -> StoreRunTelemetry:
        async with self._lock:
            if self._state != "pending":
                return self._telemetry
            writes = tuple((key, value.value_json, value.desc) for key, value in self._staged.items())
            if not writes:
                self._state = "committed"
                return self._telemetry
            try:
                session_bytes = await self._session_store.commit_batch(self._run_id, writes)
            except PTCStoreError:
                self._state = "discarded"
                raise
            self._state = "committed"
            committed_keys = tuple(key for key, _, _ in writes)
            self._telemetry = StoreRunTelemetry(
                writes=len(writes),
                write_keys=committed_keys,
                write_bytes=sum(len(value_json.encode("utf-8")) for _, value_json, _ in writes),
                loads=self._telemetry.loads,
                staged_hits=self._telemetry.staged_hits,
                rejected=self._telemetry.rejected,
                session_store_bytes=session_bytes,
            )
            self._staged.clear()
            return self._telemetry

    def discard(self) -> StoreRunTelemetry:
        self._staged.clear()
        if self._state == "pending":
            self._state = "discarded"
        return self._telemetry

    def telemetry(self) -> StoreRunTelemetry:
        return self._telemetry


__all__ = ["ProgramStore"]
