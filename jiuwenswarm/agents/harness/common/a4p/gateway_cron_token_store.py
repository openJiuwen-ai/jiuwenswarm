# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise A4P cron intent tokens stored in the Gateway database."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from jiuwenswarm.agents.harness.common.a4p.token_expiry import token_expired
from jiuwenswarm.common.paths import logger

A4P_CRON_INTENT_TOKEN_TABLE = "a4p_cron_intent_token"
_EXPIRE_AT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _row_mapping(row: Any) -> dict[str, Any]:
    """Normalize a Gateway DB row without importing gateway storage internals."""
    if isinstance(row, dict):
        return dict(row)
    mapping = getattr(row, "_mapping", None)
    if mapping is not None:
        return dict(mapping)
    keys_fn = getattr(type(row), "keys", None)
    if callable(keys_fn):
        return {key: row[key] for key in keys_fn(row)}
    if hasattr(row, "__table__") or hasattr(row, "__dict__"):
        return {
            key: value
            for key, value in vars(row).items()
            if not key.startswith("_sa_")
        }
    return dict(row)


def _token_from_encoded(encoded: Any) -> dict[str, Any] | None:
    if isinstance(encoded, dict):
        return encoded
    if not isinstance(encoded, str) or not encoded.strip():
        return None
    try:
        token = json.loads(encoded)
    except (TypeError, ValueError):
        return None
    return token if isinstance(token, dict) else None


def _db_now() -> datetime:
    """Return naive UTC now truncated to seconds, matching Gateway datetime columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _expire_at_to_db(token: dict[str, Any]) -> datetime:
    expire_at = str(token.get("expireAt") or "").strip()
    return datetime.strptime(expire_at, _EXPIRE_AT_FORMAT)


def _same_token_payload(left: Any, right: Any) -> bool:
    left_token = _token_from_encoded(left)
    right_token = _token_from_encoded(right)
    if left_token is not None and right_token is not None:
        return left_token == right_token
    return left == right


class GatewayCronIntentTokenStore:
    """Read and write cron intent tokens through the Gateway DB handler."""

    async def _handler(self) -> Any:
        from jiuwenswarm.infrastructure.db.database import gateway_db_handler

        return await gateway_db_handler(log_prefix="a4p_cron_token")

    async def put(self, cron_job_id: str, token: dict[str, Any]) -> None:
        job_id = str(cron_job_id or "").strip()
        if not job_id or not isinstance(token, dict) or token_expired(token):
            return
        now = _db_now()
        payload = {
            "job_id": job_id,
            "token_json": dict(token),
            "expire_at": _expire_at_to_db(token),
            "created_at": now,
            "updated_at": now,
        }
        handler = await self._handler()
        existing = await handler.get(A4P_CRON_INTENT_TOKEN_TABLE, {"job_id": job_id})
        if existing is None:
            try:
                await handler.create(A4P_CRON_INTENT_TOKEN_TABLE, payload)
                return
            except Exception as exc:
                existing = await handler.get(
                    A4P_CRON_INTENT_TOKEN_TABLE, {"job_id": job_id}
                )
                if existing is None:
                    raise RuntimeError(
                        f"failed to create A4P cron intent token for job_id={job_id}"
                    ) from exc
        updated = await handler.update(
            A4P_CRON_INTENT_TOKEN_TABLE,
            {"job_id": job_id},
            {
                "token_json": dict(token),
                "expire_at": _expire_at_to_db(token),
                "updated_at": now,
            },
        )
        if updated is None:
            raise RuntimeError(
                f"failed to persist A4P cron intent token for job_id={job_id}"
            )

    async def get(self, cron_job_id: str) -> dict[str, Any] | None:
        job_id = str(cron_job_id or "").strip()
        if not job_id:
            return None
        handler = await self._handler()
        row = await handler.get(A4P_CRON_INTENT_TOKEN_TABLE, {"job_id": job_id})
        if row is None:
            return None
        mapping = _row_mapping(row)
        encoded = mapping.get("token_json")
        token = _token_from_encoded(encoded)
        if token is None or token_expired(token):
            await self._delete_if_unchanged(handler, job_id, encoded)
            return None
        return token

    async def _delete_if_unchanged(
        self,
        handler: Any,
        job_id: str,
        encoded: Any,
    ) -> None:
        current = await handler.get(A4P_CRON_INTENT_TOKEN_TABLE, {"job_id": job_id})
        if current is None:
            return
        mapping = _row_mapping(current)
        current_encoded = mapping.get("token_json")
        if not _same_token_payload(current_encoded, encoded):
            return
        # Compare-and-delete: a concurrent put() may replace the row after this
        # read. Filter by the payload we observed so a newer grant is kept.
        filters: dict[str, Any] = {"job_id": job_id}
        if current_encoded is not None:
            filters["token_json"] = current_encoded
        try:
            await handler.delete(A4P_CRON_INTENT_TOKEN_TABLE, filters)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[A4P] failed to prune expired cron token job_id=%s: %s",
                job_id,
                exc,
            )
