# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SkillHub session credentials for CLI-style and local OAuth clients."""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any

import httpx

SESSION_TOKEN_PREFIX = "skhub_sess_"
# Shorter than Hub idle timeout (default 1h) so PAT users re-exchange before reuse fails.
SESSION_CACHE_TTL_SECONDS = 1800.0
_EXCHANGE_CACHE: dict[tuple[str, str, str], tuple[str, float]] = {}


class HubSessionAuthError(RuntimeError):
    """Raised when a Hub user token cannot be turned into a session bearer."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def is_hub_session_token(token: str | None) -> bool:
    value = str(token or "").strip()
    return value.startswith(SESSION_TOKEN_PREFIX)


def session_token_from_set_cookie(values: Iterable[str] | None) -> str | None:
    """Return the Hub session token from Set-Cookie values, if present."""
    if not values:
        return None
    for raw in values:
        pair = str(raw or "").split(";", 1)[0].strip()
        if "=" not in pair:
            continue
        value = pair.split("=", 1)[1].strip().strip('"')
        if is_hub_session_token(value):
            return value
    return None


def reset_hub_session_cache() -> None:
    _EXCHANGE_CACHE.clear()


def invalidate_hub_session_token(
    base_url: str,
    token: str,
    *,
    provider: str | None = None,
) -> None:
    """Drop a cached session so the next call re-exchanges the provider token."""
    raw = str(token or "").strip()
    if not raw or is_hub_session_token(raw):
        return
    base = str(base_url or "").strip().rstrip("/")
    prov = str(provider or "").strip().lower()
    _EXCHANGE_CACHE.pop((base, raw, prov), None)


def _cookie_values_from_headers(headers: Any) -> list[str]:
    if headers is None:
        return []
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        values = get_all("Set-Cookie") or get_all("set-cookie") or []
        return [str(item) for item in values]
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return []
    raw = getter("Set-Cookie") or getter("set-cookie")
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(item) for item in raw]
    return [str(raw)]


def session_token_from_response_headers(headers: Any) -> str | None:
    return session_token_from_set_cookie(_cookie_values_from_headers(headers))


def _session_token_from_payload(payload: Any) -> str:
    data = payload.get("data") if isinstance(payload, dict) else None
    token = data.get("token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not is_hub_session_token(token.strip()):
        raise HubSessionAuthError("Hub token exchange response missing session token")
    return token.strip()


def _cached_session(cache_key: tuple[str, str, str]) -> str | None:
    cached = _EXCHANGE_CACHE.get(cache_key)
    if cached is None:
        return None
    session, stored_at = cached
    if (time.monotonic() - stored_at) >= SESSION_CACHE_TTL_SECONDS:
        _EXCHANGE_CACHE.pop(cache_key, None)
        return None
    return session


async def _exchange_provider_token(
    base: str,
    raw: str,
    *,
    provider: str,
    timeout: float,
    verify: bool,
    transport: httpx.AsyncBaseTransport | None,
) -> str:
    headers = {
        "Authorization": f"Bearer {raw}",
        "Accept": "application/json",
    }
    if provider:
        headers["X-OAuth-Provider"] = provider
    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            verify=verify,
            follow_redirects=False,
            transport=transport,
        ) as client:
            response = await client.post(f"{base}/api/v1/auth/token", headers=headers)
    except httpx.RequestError as exc:
        raise HubSessionAuthError("Hub token exchange failed") from exc

    if response.status_code in {404, 405}:
        return raw
    if response.status_code != 200:
        raise HubSessionAuthError(
            "Hub token exchange rejected",
            status_code=response.status_code,
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise HubSessionAuthError("Hub token exchange response is not JSON") from exc
    return _session_token_from_payload(payload)


async def ensure_hub_session_token(
    base_url: str,
    token: str,
    *,
    provider: str | None = None,
    timeout: float = 15.0,
    verify: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Return a Hub session bearer, exchanging a provider token when needed.

    Session tokens and Keycloak tokens are returned unchanged. Older Hub
    deployments without ``POST /api/v1/auth/token`` keep the original bearer.
    """
    raw = str(token or "").strip()
    if not raw or is_hub_session_token(raw):
        return raw
    prov = str(provider or "").strip().lower()
    if prov == "keycloak":
        return raw

    base = str(base_url or "").strip().rstrip("/")
    cache_key = (base, raw, prov)
    cached = _cached_session(cache_key)
    if cached:
        return cached

    try:
        session = await _exchange_provider_token(
            base,
            raw,
            provider=prov,
            timeout=timeout,
            verify=verify,
            transport=transport,
        )
    except HubSessionAuthError as exc:
        # Hub defaults a missing provider header to gitcode. GitHub PATs need a retry.
        if prov or exc.status_code != 401:
            raise
        session = await _exchange_provider_token(
            base,
            raw,
            provider="github",
            timeout=timeout,
            verify=verify,
            transport=transport,
        )
    if session != raw:
        _EXCHANGE_CACHE[cache_key] = (session, time.monotonic())
    return session
