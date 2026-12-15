# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Append-only per-session PTC store with a lightweight live index."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from jiuwenswarm.agents.harness.ptc.runtime.base import (
    PTCStoreError,
    PTCStoreErrorCode,
    StoreIndexEntry,
)
from jiuwenswarm.agents.harness.ptc.store.file_backend import append_bytes, read_value, rollback
from jiuwenswarm.agents.harness.ptc.store.records import (
    encode_set_record,
    validate_and_classify_json,
    validate_key,
)
from jiuwenswarm.server.runtime.session.lifecycle import get_agent_sessions_dir
from jiuwenswarm.server.runtime.session.lifecycle import validate_id

logger = logging.getLogger(__name__)

DEFAULT_SESSION_BYTES = 128 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class _StoredMeta:
    entry: StoreIndexEntry
    value_offset: int


class PTCSessionStore:
    """Persist one session's latest values while retaining only offset metadata."""

    def __init__(
        self,
        session_id: str,
        *,
        max_session_bytes: int = DEFAULT_SESSION_BYTES,
        max_key_length: int = 256,
    ) -> None:
        self.session_id = validate_id(session_id)
        self.max_session_bytes = max_session_bytes
        self.max_key_length = max_key_length
        self._lock = asyncio.Lock()
        self._live_index: dict[str, _StoredMeta] = {}
        self._committed_run_ids: set[str] = set()
        self._file_bytes = 0
        self._last_valid_offset = 0
        self._file_ino: int | None = None
        self._next_seq = 1
        self._poisoned = False

    @property
    def path(self) -> Path:
        return get_agent_sessions_dir() / self.session_id / "ptc_store" / "store.jsonl"

    @property
    def poisoned(self) -> bool:
        return self._poisoned

    @property
    def file_bytes(self) -> int:
        return self._file_bytes

    async def prepare(self) -> None:
        async with self._lock:
            await self._sync_from_disk_locked()
            self._ensure_healthy()

    def index(self) -> tuple[StoreIndexEntry, ...]:
        return tuple(
            meta.entry
            for meta in sorted(self._live_index.values(), key=lambda item: (item.entry.seq, item.entry.key))
        )

    async def read_live(self, key: str) -> tuple[bool, str | None]:
        validate_key(key, max_length=self.max_key_length)
        async with self._lock:
            await self._sync_from_disk_locked()
            self._ensure_healthy()
            meta = self._live_index.get(key)
            if meta is None:
                return False, None
            try:
                value = await asyncio.to_thread(
                    read_value,
                    self.path,
                    offset=meta.value_offset,
                    size=meta.entry.value_bytes,
                )
            except (OSError, UnicodeError) as exc:
                raise PTCStoreError(
                    f"Failed to read stored value for {key!r}: {exc}",
                    code=PTCStoreErrorCode.STORAGE_FAILED,
                ) from exc
            return True, value

    async def commit_batch(
        self,
        run_id: str,
        writes: Iterable[tuple[str, str, str]],
    ) -> int:
        """Append the final staged values for one run and return file bytes."""
        async with self._lock:
            await self._sync_from_disk_locked()
            self._ensure_healthy()
            if run_id in self._committed_run_ids:
                return self._file_bytes
            entries = list(writes)
            if not entries:
                self._committed_run_ids.add(run_id)
                return self._file_bytes

            payload, next_seq = self._encode_batch(run_id, entries)
            if self._last_valid_offset + len(payload) > self.max_session_bytes:
                raise PTCStoreError(
                    "PTC session store quota exceeded",
                    code=PTCStoreErrorCode.QUOTA_EXCEEDED,
                    error_name="RangeError",
                )

            previous_size = self._last_valid_offset
            try:
                await asyncio.to_thread(
                    append_bytes,
                    self.path,
                    payload,
                    truncate_to=previous_size if previous_size < self._file_bytes else None,
                )
                self._next_seq = next_seq
                self._committed_run_ids.add(run_id)
                await self._sync_from_disk_locked()
                return self._file_bytes
            except PTCStoreError:
                raise
            except OSError as exc:
                try:
                    if self.path.exists():
                        await asyncio.to_thread(rollback, self.path, previous_size)
                except OSError:
                    self._poisoned = True
                    raise PTCStoreError(
                        "PTC session store rollback failed",
                        code=PTCStoreErrorCode.SESSION_POISONED,
                    ) from exc
                raise PTCStoreError(
                    f"Failed to commit PTC session store: {exc}",
                    code=PTCStoreErrorCode.STORAGE_FAILED,
                ) from exc

    async def estimate_commit_bytes(
        self,
        run_id: str,
        writes: Iterable[tuple[str, str, str]],
    ) -> int:
        """Return the physical size that *writes* would occupy if committed now."""
        async with self._lock:
            await self._sync_from_disk_locked()
            self._ensure_healthy()
            entries = list(writes)
            if run_id in self._committed_run_ids or not entries:
                return self._file_bytes
            payload, _ = self._encode_batch(run_id, entries)
            return self._last_valid_offset + len(payload)

    def _encode_batch(
        self,
        run_id: str,
        entries: list[tuple[str, str, str]],
    ) -> tuple[bytes, int]:
        timestamp = time.time()
        lines: list[bytes] = []
        next_seq = self._next_seq
        for key, value_json, desc in entries:
            validate_key(key, max_length=self.max_key_length)
            _, value_bytes = validate_and_classify_json(value_json)
            if value_bytes > self.max_session_bytes:
                raise PTCStoreError(
                    "Stored value exceeds the session quota",
                    code=PTCStoreErrorCode.QUOTA_EXCEEDED,
                    error_name="RangeError",
                )
            line, _, _ = encode_set_record(
                seq=next_seq,
                run_id=run_id,
                key=key,
                value_json=value_json,
                desc=desc,
                timestamp=timestamp,
            )
            lines.append(line)
            next_seq += 1
        return b"".join(lines), next_seq

    async def _sync_from_disk_locked(self) -> None:
        path = self.path
        if not path.exists():
            self._reset_index()
            return
        try:
            stat = await asyncio.to_thread(path.stat)
        except OSError as exc:
            raise PTCStoreError(
                f"Failed to inspect PTC session store: {exc}",
                code=PTCStoreErrorCode.STORAGE_FAILED,
            ) from exc
        if self._file_ino == stat.st_ino and self._file_bytes == stat.st_size:
            return

        rebuild = (
            self._file_ino is None
            or self._file_ino != stat.st_ino
            or stat.st_size < self._last_valid_offset
        )
        if rebuild:
            self._reset_index()
            start_offset = 0
        else:
            start_offset = self._last_valid_offset
        try:
            with path.open("rb") as stream:
                stream.seek(start_offset)
                raw = await asyncio.to_thread(stream.read)
        except OSError as exc:
            raise PTCStoreError(
                f"Failed to read PTC session store: {exc}",
                code=PTCStoreErrorCode.STORAGE_FAILED,
            ) from exc

        offset = start_offset
        lines = raw.splitlines(keepends=True)
        for position, line in enumerate(lines):
            is_last = position == len(lines) - 1
            line_end = offset + len(line)
            if not line.endswith(b"\n"):
                if is_last:
                    logger.warning("Ignoring incomplete PTC store tail for session=%s", self.session_id)
                    break
                self._poison("incomplete middle JSONL record")
            try:
                record = json.loads(line.decode("utf-8"))
                if not isinstance(record, dict) or record.get("op") != "set":
                    raise ValueError("unknown or missing operation")
                key = validate_key(record["key"], max_length=self.max_key_length)
                marker = b',"value":'
                marker_at = line.find(marker)
                if marker_at < 0:
                    raise ValueError("value field is not positioned in the record")
                value_offset = offset + marker_at + len(marker)
                value_end = len(line) - 2
                raw_value = line[marker_at + len(marker) : value_end]
                value_json = raw_value.decode("utf-8")
                value_type, value_bytes = validate_and_classify_json(value_json)
                entry = StoreIndexEntry(
                    key=key,
                    value_type=str(record.get("type") or value_type),
                    value_bytes=value_bytes,
                    desc=str(record.get("desc") or ""),
                    run_id=str(record.get("run_id") or ""),
                    seq=int(record.get("seq") or 0),
                    ts=float(record.get("ts") or 0.0),
                )
            except (KeyError, TypeError, ValueError, UnicodeError, json.JSONDecodeError) as exc:
                if is_last:
                    logger.warning("Ignoring invalid PTC store tail for session=%s: %s", self.session_id, exc)
                    break
                self._poison(f"invalid middle JSONL record: {exc}")
            else:
                self._live_index[key] = _StoredMeta(entry=entry, value_offset=value_offset)
                if entry.run_id:
                    self._committed_run_ids.add(entry.run_id)
                self._next_seq = max(self._next_seq, entry.seq + 1)
                offset = line_end
                self._last_valid_offset = offset
        self._file_bytes = stat.st_size
        self._file_ino = stat.st_ino

    def _reset_index(self) -> None:
        self._live_index.clear()
        self._committed_run_ids.clear()
        self._file_bytes = 0
        self._last_valid_offset = 0
        self._file_ino = None
        self._next_seq = 1

    def _ensure_healthy(self) -> None:
        if self._poisoned:
            raise PTCStoreError(
                "PTC session store is poisoned",
                code=PTCStoreErrorCode.SESSION_POISONED,
            )

    def _poison(self, reason: str) -> None:
        self._poisoned = True
        raise PTCStoreError(
            f"PTC session store is poisoned: {reason}",
            code=PTCStoreErrorCode.SESSION_POISONED,
        )


__all__ = ["DEFAULT_SESSION_BYTES", "PTCSessionStore"]
