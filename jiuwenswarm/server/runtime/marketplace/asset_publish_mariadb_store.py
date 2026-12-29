# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Cross-instance storage for enterprise Keycloak Skill publication."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
import hashlib
import logging
from pathlib import Path
import uuid

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from jiuwenswarm.infrastructure.db.team_store_actor import (
    fetch_all,
    fetch_one,
    is_unique_violation,
    run_tx,
)

from .asset_publish_artifacts import artifact_path, check_tenant, package_root, remove_skill_artifact
from .asset_publish_context import SKILL_DB_ID_PATTERN, SKILL_DB_ID_PREFIX
from .asset_publish_store import (
    PublishStoreError,
    _identifier,
    _request,
    _request_json,
    _safe_error,
    _safe_result,
    local_publish_status,
    publish_record,
)
from .asset_publish_tables import ensure_publish_tables, publish_handler
from .hub_publish_client import PublishRequest, PublishUploadError

logger = logging.getLogger(__name__)
LEASE_SECONDS = 60
HEARTBEAT_SECONDS = 15
_MAX_ACTIVE = 32
_NOW = "UNIX_TIMESTAMP(CURRENT_TIMESTAMP(6))"
_OWNER_FIELDS = ("tenant_key", "workspace_id", "iam_user_id", "hub_url", "auth_mode")
# Treat the digest as an index only. Compare the original values byte for byte
# even when the database has a case-insensitive or trailing-space collation.
_OWNED = "owner_hash=:owner_hash AND " + " AND ".join(
    f"BINARY {name}=BINARY :{name}" for name in _OWNER_FIELDS
)
_LIVE = f"""{_OWNED} AND operation_id=:operation_id AND owner_id=:owner_id
            AND lease_epoch=:epoch AND lease_until>{_NOW}"""
_RESOURCE_FIELDS = ("local_id", "local_id_hash", "package_name", "version", "target_asset_id")


def _digest(*parts: str) -> str:
    digest = hashlib.sha256()
    for part in parts:
        data = part.encode("utf-8")
        digest.update(len(data).to_bytes(4, "big"))
        digest.update(data)
    return digest.hexdigest()


def _raw_id(value: str) -> str:
    if not isinstance(value, str) or not SKILL_DB_ID_PATTERN.fullmatch(value):
        raise PublishStoreError("not_found")
    return value[len(SKILL_DB_ID_PREFIX):]


@dataclass(frozen=True)
class SkillScope:
    tenant_key: str
    iam_user_id: str
    hub_url: str
    workspace_id: str = "agent"
    auth_mode: str = "keycloak"

    def __post_init__(self) -> None:
        check_tenant(self.tenant_key)
        if not isinstance(self.iam_user_id, str) or not self.iam_user_id or len(self.iam_user_id) > 64:
            raise PublishStoreError("AUTH_REQUIRED")

    def params(self) -> dict:
        values = {name: getattr(self, name) for name in _OWNER_FIELDS}
        return {**values, "owner_hash": _digest(*values.values())}


def _record(row: dict) -> dict:
    result = publish_record(row, {**row, "kind": "skill"})
    for key in ("operation_id", "draft_id"):
        result[key] = SKILL_DB_ID_PREFIX + result[key]
    return result


async def _one(conn: AsyncConnection, sql: str, params: dict) -> dict | None:
    row = (await conn.execute(text(sql), params)).mappings().first()
    return dict(row) if row else None


async def _insert(conn: AsyncConnection, table: str, values: dict) -> None:
    # Both table and keys come exclusively from the static mappings below.
    columns = ", ".join(f"`{name}`" for name in values)
    binds = ", ".join(f":{name}" for name in values)
    await conn.execute(text(f"INSERT INTO {table} ({columns}) VALUES ({binds})"), values)


class MariaDBPublishStore:
    """One pool per worker. No account credentials or absolute paths in rows."""

    shared = True

    def __init__(self) -> None:
        self.handler = publish_handler()
        self.owner_id = uuid.uuid4().hex
        self._start_lock = asyncio.Lock()
        self._ready = False

    async def open(self) -> None:
        async with self._start_lock:
            if self._ready:
                return
            try:
                await self.handler.connect()
                await ensure_publish_tables(self.handler, create=False)
            except BaseException:
                await self.handler.disconnect()
                raise
            self._ready = True

    async def close(self) -> None:
        await self.handler.disconnect()
        self._ready = False

    async def save_draft(
        self, scope: SkillScope, local_id: str, request: PublishRequest, *, ttl: float, size: int,
    ) -> tuple[str, float]:
        _identifier(local_id)
        ident = request.identity
        if ident.kind != "skill" or len(ident.version) > 32 or len(local_id) > 256:
            raise PublishStoreError("invalid_draft")
        relative = request.artifact_path.relative_to(package_root(scope.tenant_key)).as_posix()
        draft_id = request.artifact_path.parent.name
        artifact_path(scope.tenant_key, draft_id, relative)
        values = dict(
            scope.params(), draft_id=draft_id, local_id=local_id,
            local_id_hash=hashlib.sha256(local_id.encode()).hexdigest(),
            package_name=ident.package_name, version=ident.version, target_asset_id=ident.target_asset_id,
            artifact_path=relative, artifact_sha256=request.artifact_sha256, size_bytes=size,
            request_json=_request_json(replace(request, artifact_path=Path(relative))),
        )

        async def save(conn: AsyncConnection) -> float:
            clock = await _one(conn, f"SELECT {_NOW} AS stamp", {})
            created = float(clock["stamp"])
            await _insert(conn, "skill_publish_drafts", dict(values, created_at=created, expires_at=created + ttl))
            return created + ttl

        return SKILL_DB_ID_PREFIX + draft_id, await run_tx(self.handler, save)

    async def commit_draft(self, scope: SkillScope, draft_id: str, request_id: str) -> tuple[str, bool]:
        _identifier(request_id)
        draft_id = _raw_id(draft_id)
        params = dict(scope.params(), draft_id=draft_id, request_id=request_id,
                      request_id_hash=hashlib.sha256(request_id.encode()).hexdigest())

        async def commit(conn: AsyncConnection) -> tuple[str, bool]:
            draft = await _one(conn, f"""
                SELECT *, {_NOW} AS stamp FROM skill_publish_drafts
                WHERE draft_id=:draft_id AND {_OWNED} FOR UPDATE
            """, params)
            if draft is None:
                raise PublishStoreError("not_found")
            alias = await _one(conn, f"""
                SELECT operation_id, request_id FROM skill_publish_requests
                WHERE {_OWNED} AND request_id_hash=:request_id_hash
            """, params)
            existing = await _one(conn, f"""
                SELECT operation_id FROM skill_publish_operations
                WHERE draft_id=:draft_id AND {_OWNED}
            """, params)
            if alias:
                if (alias["request_id"] != request_id or not existing
                        or existing["operation_id"] != alias["operation_id"]):
                    raise PublishStoreError("request_conflict")
                return SKILL_DB_ID_PREFIX + alias["operation_id"], False
            now = float(draft["stamp"])
            if existing:
                operation_id = existing["operation_id"]
            else:
                if draft["expires_at"] <= now:
                    raise PublishStoreError("draft_expired")
                operation_id = await self._enqueue(conn, scope, draft, now)
            mapping = dict(scope.params(), request_id=request_id, request_id_hash=params["request_id_hash"],
                           operation_id=operation_id, created_at=now)
            await _insert(conn, "skill_publish_requests", mapping)
            return SKILL_DB_ID_PREFIX + operation_id, not existing

        # A competing transaction can claim the same request, target or slot.
        # Re-read in a fresh transaction after rollback. Never retry a Hub call.
        for attempt in range(5):
            try:
                return await run_tx(self.handler, commit)
            except DBAPIError as exc:
                errno = getattr(exc.orig, "args", ())[:1]
                if attempt == 4 or not (is_unique_violation(exc) or errno == (1213,)):
                    raise
                await asyncio.sleep(0.01 * (attempt + 1))

    async def _enqueue(self, conn: AsyncConnection, scope: SkillScope, draft: dict, now: float) -> str:
        target = draft["target_asset_id"]
        params = scope.params()
        key = _digest(*(params[name] for name in _OWNER_FIELDS), "skill",
                      "id" if target else "name", target or draft["package_name"], draft["version"])
        conflict = await _one(conn, "SELECT 1 FROM skill_publish_operations WHERE active_key=:key", {"key": key})
        if conflict:
            raise PublishStoreError("target_conflict")
        rows = await conn.execute(text(
            "SELECT slot_no FROM skill_publish_operations WHERE owner_hash=:owner_hash AND slot_no IS NOT NULL"
        ), params)
        free = set(range(1, _MAX_ACTIVE + 1)).difference(rows.scalars())
        if not free:
            raise PublishStoreError("queue_full")
        operation_id = uuid.uuid4().hex
        params.update({field: draft[field] for field in _RESOURCE_FIELDS})
        params.update(
            operation_id=operation_id, draft_id=draft["draft_id"], active_key=key,
            execution_status="queued", slot_no=sorted(free)[int(operation_id[:8], 16) % len(free)],
            owner_id=self.owner_id,
            lease_epoch=1, lease_until=now + LEASE_SECONDS, created_at=now, updated_at=now,
        )
        await _insert(conn, "skill_publish_operations", params)
        return operation_id

    async def _operation_draft(self, scope: SkillScope, operation_id: str) -> dict:
        params = dict(scope.params(), operation_id=_raw_id(operation_id))
        draft = await fetch_one(self.handler, f"""
            SELECT *, 'skill' AS kind FROM skill_publish_drafts WHERE {_OWNED} AND draft_id IN (
                SELECT draft_id FROM skill_publish_operations WHERE operation_id=:operation_id AND {_OWNED}
            )
        """, params)
        if draft is None:
            raise PublishStoreError("not_found")
        return draft

    async def operation_request(self, scope: SkillScope, operation_id: str) -> PublishRequest:
        draft = await self._operation_draft(scope, operation_id)
        try:
            path = artifact_path(scope.tenant_key, draft["draft_id"], draft["artifact_path"])
            size = (await asyncio.to_thread(path.stat)).st_size
        except OSError:
            raise PublishUploadError("artifact_unavailable") from None
        except PublishStoreError:
            raise PublishUploadError("artifact_changed") from None
        request = _request(draft["request_json"])
        request_mismatch = request.identity.kind != "skill" or request.artifact_sha256 != draft["artifact_sha256"]
        if (
            request_mismatch
            or request.artifact_path.as_posix() != draft["artifact_path"]
            or size != draft["size_bytes"]
        ):
            raise PublishUploadError("artifact_changed")
        return replace(request, artifact_path=path)

    async def _owned_update(
        self, scope: SkillScope, operation_id: str, changes: str, values: dict, states: str,
    ) -> bool:
        # Uploads are single-attempt: epoch 1 is the only valid initial lease.
        # Retiring a lease bumps the generation and never reassigns the task.
        params = dict(scope.params(), operation_id=_raw_id(operation_id), owner_id=self.owner_id, epoch=1)
        params.update(values)
        async with self.handler.get_engine().begin() as conn:
            result = await conn.execute(text(f"""
                UPDATE skill_publish_operations SET {changes}, updated_at={_NOW}
                WHERE {_LIVE} AND execution_status IN ({states})
            """), params)
            return result.rowcount == 1

    async def start(self, scope: SkillScope, operation_id: str) -> bool:
        return await self._owned_update(
            scope, operation_id, "execution_status='uploading'", {}, "'queued'",
        )

    async def renew(self, scope: SkillScope, operation_id: str, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), HEARTBEAT_SECONDS)
                return
            except TimeoutError:
                pass
            try:
                renewed = await self._owned_update(
                    scope, operation_id, f"lease_until={_NOW}+:duration", {"duration": LEASE_SECONDS},
                    "'queued','uploading'",
                )
            except (SQLAlchemyError, OSError) as exc:
                logger.warning("Skill lease renewal unavailable: %s", type(exc).__name__)
                continue
            except PublishStoreError as exc:
                logger.error("Skill lease renewal rejected: %s", exc.code)
                return
            if not renewed:
                return

    async def finish(
        self, scope: SkillScope, operation_id: str, *, execution_status: str,
        result: dict | None = None, error: dict | None = None,
    ) -> bool:
        if execution_status not in ("completed", "failed", "unknown"):
            raise PublishStoreError("invalid_transition")
        if execution_status == "completed":
            if error is not None:
                raise PublishStoreError("invalid_transition")
            result_json = _safe_result(result, await self._operation_draft(scope, operation_id))
        else:
            if result is not None or not error:
                raise PublishStoreError("invalid_record")
            # Never persist arbitrary response text from an upstream service.
            error = {key: value for key, value in error.items() if key != "message"}
            result_json = None
        changes = """execution_status=:state, result_json=:result_json, error_json=:error_json,
                     lease_epoch=lease_epoch+1, lease_until=NULL, slot_no=NULL"""
        if execution_status != "unknown":
            changes += ", active_key=NULL"
        return await self._owned_update(
            scope, operation_id, changes,
            {"state": execution_status, "result_json": result_json, "error_json": _safe_error(error)},
            "'uploading'" if execution_status == "completed" else "'queued','uploading'",
        )

    async def status(self, scope: SkillScope, operation_id: str) -> dict:
        row = await fetch_one(self.handler, f"""
            SELECT * FROM skill_publish_operations WHERE operation_id=:operation_id AND {_OWNED}
        """, dict(scope.params(), operation_id=_raw_id(operation_id)))
        if not row:
            raise PublishStoreError("not_found")
        return _record(row)

    async def _history(self, scope: SkillScope, local_id: str) -> list[dict]:
        return await fetch_all(self.handler, f"""
            SELECT * FROM skill_publish_operations
            WHERE {_OWNED} AND local_id_hash=:digest AND BINARY local_id=BINARY :local_id
            ORDER BY created_at DESC, seq DESC
        """, dict(scope.params(), digest=hashlib.sha256(local_id.encode()).hexdigest(), local_id=local_id))

    async def records(self, scope: SkillScope, kind: str, local_id: str) -> list[dict]:
        return [_record(row) for row in await self._history(scope, local_id)]

    async def local_status(self, kind: str, local_id: str, *, scope: SkillScope) -> str:
        return local_publish_status(await self._history(scope, local_id))

    async def pending_draft_count(self, scope: SkillScope) -> int:
        row = await fetch_one(self.handler, f"""
            SELECT COUNT(*) AS pending FROM skill_publish_drafts
            WHERE {_OWNED} AND draft_id NOT IN (
                SELECT draft_id FROM skill_publish_operations WHERE owner_hash=:owner_hash
                AND execution_status NOT IN ('queued','uploading')
            )
        """, scope.params())
        return row["pending"]

    async def maintain(self) -> None:
        """Retire expired leases, never reset another live worker on startup."""
        async with self.handler.get_engine().begin() as conn:
            for state, outcome in (("queued", "failed"), ("uploading", "unknown")):
                error = _safe_error({"code": "interrupted", "outcome_unknown": outcome == "unknown"})
                release = ", active_key=NULL" if outcome == "failed" else ""
                await conn.execute(text(f"""
                    UPDATE skill_publish_operations SET execution_status=:outcome, error_json=:error,
                        slot_no=NULL, lease_epoch=lease_epoch+1, lease_until=NULL, updated_at={_NOW} {release}
                    WHERE execution_status=:state AND lease_until<={_NOW}
                """), {"outcome": outcome, "state": state, "error": error})

        # Terminal tasks are immutable. Lock only individual candidates so an
        # unrelated tenant can still prepare/commit during a slow PVC operation.
        eligible = f"""
            SELECT d.draft_id, d.tenant_key, d.artifact_path, o.execution_status
            FROM skill_publish_drafts d LEFT JOIN skill_publish_operations o ON d.draft_id=o.draft_id
            WHERE d.artifact_path<>'' AND (
                (o.operation_id IS NULL AND d.expires_at<={_NOW}) OR o.execution_status IN ('completed','failed')
            )
        """
        rows = await fetch_all(self.handler, eligible + " LIMIT 128", {})
        for candidate in rows:
            params = {"id": candidate["draft_id"]}
            async with self.handler.get_engine().begin() as conn:
                row = await _one(conn, eligible + " AND d.draft_id=:id FOR UPDATE", params)
                if row is None:
                    continue
                try:
                    path = artifact_path(row["tenant_key"], row["draft_id"], row["artifact_path"])
                    await asyncio.to_thread(remove_skill_artifact, path)
                except (PublishStoreError, OSError) as exc:
                    # Retain the locator so the owning replica can retry cleanup.
                    logger.warning("Skill artifact cleanup deferred: %s", type(exc).__name__)
                    continue
                action = ("DELETE FROM skill_publish_drafts" if row["execution_status"] is None
                          else "UPDATE skill_publish_drafts SET artifact_path=''")
                await conn.execute(text(f"{action} WHERE draft_id=:id"), params)
