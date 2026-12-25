# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Persistent JiuwenSwarm ownership store for A4P cron intent tokens."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Protocol

from jiuwenswarm.agents.harness.common.a4p.token_expiry import token_expired


CRON_INTENT_TOKENS_DB_FILENAME = "cron_intent_tokens.sqlite3"
CRON_INTENT_TOKENS_VERSION = 1


class SQLiteCronIntentTokenStore:
    """Atomically maps JiuwenSwarm cron job ids to A4P intent tokens."""

    def __init__(self, path: str | Path, *, timeout_seconds: float = 5.0) -> None:
        self.path = Path(path)
        self.timeout_seconds = float(timeout_seconds)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            self.path,
            timeout=self.timeout_seconds,
            isolation_level=None,
        )
        try:
            connection.execute(
                f"PRAGMA busy_timeout = {int(self.timeout_seconds * 1000)}"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS cron_intent_tokens (
                    cron_job_id TEXT PRIMARY KEY,
                    token_json TEXT NOT NULL,
                    created_at_epoch INTEGER NOT NULL
                )
                """
            )
            connection.execute(f"PRAGMA user_version = {CRON_INTENT_TOKENS_VERSION}")
        except Exception:
            connection.close()
            raise
        return connection

    def put(self, cron_job_id: str, token: dict[str, Any]) -> None:
        job_id = str(cron_job_id or "").strip()
        if not job_id or not isinstance(token, dict) or token_expired(token):
            return
        encoded = json.dumps(token, ensure_ascii=False, separators=(",", ":"))
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO cron_intent_tokens (
                    cron_job_id,
                    token_json,
                    created_at_epoch
                ) VALUES (?, ?, ?)
                ON CONFLICT(cron_job_id) DO UPDATE SET
                    token_json = excluded.token_json,
                    created_at_epoch = excluded.created_at_epoch
                """,
                (job_id, encoded, int(time.time())),
            )
            connection.commit()

    def get(self, cron_job_id: str) -> dict[str, Any] | None:
        job_id = str(cron_job_id or "").strip()
        if not job_id or not self.path.exists():
            return None
        with closing(self._connect()) as connection:
            with closing(connection.cursor()) as cursor:
                cursor.execute(
                    "SELECT token_json FROM cron_intent_tokens "
                    "WHERE cron_job_id = ?",
                    (job_id,),
                )
                row = cursor.fetchone()
        if row is None:
            return None
        encoded = str(row[0])
        try:
            token = json.loads(encoded)
        except (TypeError, ValueError):
            self._remove_if_unchanged(job_id, encoded)
            return None
        if not isinstance(token, dict) or token_expired(token):
            self._remove_if_unchanged(job_id, encoded)
            return None
        return token

    def _remove_if_unchanged(self, cron_job_id: str, token_json: str) -> bool:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                DELETE FROM cron_intent_tokens
                WHERE cron_job_id = ? AND token_json = ?
                """,
                (cron_job_id, token_json),
            )
            connection.commit()
            return cursor.rowcount > 0

    def prune_expired(self) -> int:
        """Remove expired or invalid grants, without touching concurrent replacements."""
        if not self.path.exists():
            return 0
        with closing(self._connect()) as connection:
            with closing(connection.cursor()) as cursor:
                cursor.execute(
                    "SELECT cron_job_id, token_json FROM cron_intent_tokens"
                )
                rows = cursor.fetchall()
        removed = 0
        for job_id, token_json in rows:
            encoded = str(token_json)
            try:
                token = json.loads(encoded)
            except (TypeError, ValueError):
                token = None
            if not isinstance(token, dict) or token_expired(token):
                removed += int(self._remove_if_unchanged(str(job_id), encoded))
        return removed


class CronIntentTokenStore(Protocol):
    """Async store used by A4P runtime for one cron job's intent token."""

    async def put(self, cron_job_id: str, token: dict[str, Any]) -> None:
        """Persist or replace the token bound to one cron job."""

    async def get(self, cron_job_id: str) -> dict[str, Any] | None:
        """Return a still-valid token, or ``None`` when missing or expired."""


class AsyncSQLiteCronIntentTokenStore:
    """Async facade over the personal-edition SQLite token file."""

    def __init__(self, path: str | Path, *, timeout_seconds: float = 5.0) -> None:
        self._store = SQLiteCronIntentTokenStore(path, timeout_seconds=timeout_seconds)
        self._store.prune_expired()

    @property
    def path(self) -> Path:
        return self._store.path

    async def put(self, cron_job_id: str, token: dict[str, Any]) -> None:
        await asyncio.to_thread(self._store.put, cron_job_id, token)

    async def get(self, cron_job_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._store.get, cron_job_id)

    async def prune_expired(self) -> int:
        return await asyncio.to_thread(self._store.prune_expired)


def build_cron_intent_token_store(sqlite_path: str | Path) -> CronIntentTokenStore:
    """Personal edition keeps the local SQLite file; enterprise uses Gateway DB."""
    from jiuwenswarm.common.edition import is_enterprise

    if is_enterprise():
        from jiuwenswarm.agents.harness.common.a4p.gateway_cron_token_store import (
            GatewayCronIntentTokenStore,
        )

        return GatewayCronIntentTokenStore()
    return AsyncSQLiteCronIntentTokenStore(sqlite_path)


__all__ = [
    "AsyncSQLiteCronIntentTokenStore",
    "CRON_INTENT_TOKENS_DB_FILENAME",
    "CRON_INTENT_TOKENS_VERSION",
    "CronIntentTokenStore",
    "SQLiteCronIntentTokenStore",
    "build_cron_intent_token_store",
]
