# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Async HTTP REST client for Huawei Cloud AgentArts Browser data plane.

Only speaks the three REST endpoints (``sessions-start``, ``sessions-get``,
``sessions-stop``). Strictly prohibited from opening or probing the CDP
WebSocket endpoint from Python.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from .config import (
    AGENTARTS_SESSION_TIMEOUT_S,
    DEFAULT_REQUEST_TIMEOUT_S,
    AgentArtsBrowserConfig,
    build_tls_verify,
)

logger = logging.getLogger(__name__)

_SESSION_ID_HEADER = "X-Hw-Agentarts-Browser-Session-Id"
_TERMINAL_SESSION_STATUSES = frozenset(
    {"TERMINATED", "STOPPED", "EXPIRED", "DELETED", "CLOSED"}
)
_TAKEOVER_ERROR_CODE = "AgentArts.04020003"
_NOT_FOUND_ERROR_CODE = "AgentArts.04020004"
_NAME_SANITIZE_RE = re.compile(r"[^A-Za-z0-9_-]+")


class AgentArtsClientError(RuntimeError):
    """Base error for AgentArts REST client."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


class AgentArtsAuthError(AgentArtsClientError):
    """401/403 authentication or authorization failure (non-retryable)."""


class AgentArtsQuotaError(AgentArtsClientError):
    """429 quota or concurrency limit reached (non-retryable)."""


class AgentArtsTakeoverError(AgentArtsClientError):
    """Manual takeover disabled the automation stream (preserve binding)."""


class AgentArtsCreateTimeoutError(AgentArtsClientError):
    """Create request timed out or lost response (cloud outcome unknown)."""


class AgentArtsIncompleteCreateError(AgentArtsClientError):
    """HTTP 200 returned ``session_id`` without a usable automation stream."""

    def __init__(self, message: str, *, session_id: str) -> None:
        super().__init__(message, status_code=200)
        self.session_id = session_id


class AgentArtsTransientError(AgentArtsClientError):
    """5xx / network / transient error (do not unbind or invalidate)."""


@dataclass(frozen=True)
class CloudSessionInfo:
    """Result of ``PUT sessions-start`` (redacted repr)."""

    session_id: str
    stream_endpoint: str
    stream_status: str = "enabled"

    def __repr__(self) -> str:
        return (
            f"CloudSessionInfo(session_id={redact_session_id(self.session_id)!r}, "
            f"stream_status={self.stream_status!r})"
        )

    __str__ = __repr__


@dataclass(frozen=True)
class CloudSessionStatus:
    """Result of ``GET sessions-get`` for a live session (redacted repr)."""

    session_id: str
    status: str
    stream_endpoint: str
    stream_status: str = "enabled"

    def __repr__(self) -> str:
        return (
            f"CloudSessionStatus(session_id={redact_session_id(self.session_id)!r}, "
            f"status={self.status!r}, stream_status={self.stream_status!r})"
        )

    __str__ = __repr__


def redact_session_id(session_id: str) -> str:
    """Return a short non-sensitive prefix of a cloud session id for logs."""
    raw = str(session_id or "").strip()
    if len(raw) <= 8:
        return raw
    return f"{raw[:8]}..."


def build_cloud_session_name(hint: str) -> str:
    """Build console label ``jws-{short}-{sha256_8}`` (<=128 safe chars)."""
    raw = str(hint or "session").strip() or "session"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    sanitized = _NAME_SANITIZE_RE.sub("-", raw).strip("-")[:32] or "slot"
    return f"jws-{sanitized}-{digest}"


def _extract_error_meta(response: httpx.Response) -> tuple[str, str]:
    try:
        body = response.json()
    except Exception:  # noqa: BLE001
        return "", ""
    if not isinstance(body, dict):
        return "", ""
    code = str(body.get("error_code") or body.get("code") or "").strip()
    msg = str(body.get("error_msg") or body.get("message") or "").strip()
    return code, msg


def _is_confirmed_session_not_found(response: httpx.Response) -> bool:
    if response.status_code != 404:
        return False
    code, msg = _extract_error_meta(response)
    if code == _NOT_FOUND_ERROR_CODE:
        return True
    lowered_msg = msg.lower()
    has_missing_phrase = (
        "not found" in lowered_msg
        or "does not exist" in lowered_msg
        or "not exist" in lowered_msg
    )
    if "session" in lowered_msg and has_missing_phrase:
        return True
    if code.startswith("AgentArts.") and has_missing_phrase:
        return True
    return False


def _extract_automation_stream(payload: dict[str, Any]) -> tuple[str, str]:
    streams = payload.get("streams")
    if not isinstance(streams, dict):
        return "", ""
    auto = streams.get("automation_stream")
    if not isinstance(auto, dict):
        return "", ""
    endpoint = str(auto.get("stream_endpoint") or "").strip()
    status = str(auto.get("stream_status") or "enabled").strip().lower() or "enabled"
    return endpoint, status


class AgentArtsClient:
    """Async REST client for AgentArts cloud browser sessions."""

    def __init__(
        self,
        config: AgentArtsBrowserConfig,
        *,
        request_timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S,
        transport: httpx.AsyncBaseTransport | None = None,
        async_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._request_timeout_s = float(request_timeout_s)
        self._base_url = f"https://{config.endpoint}/v1/browsers/{config.browser_name}/"
        self._owns_client = async_client is None
        if async_client is not None:
            self._client = async_client
        else:
            client_kwargs: dict[str, Any] = {
                "base_url": self._base_url,
                "verify": build_tls_verify(config),
                "timeout": httpx.Timeout(self._request_timeout_s),
            }
            if transport is not None:
                client_kwargs["transport"] = transport
            self._client = httpx.AsyncClient(**client_kwargs)

    @property
    def base_url(self) -> str:
        return self._base_url

    def _auth_headers(self, *, session_id: str | None = None) -> dict[str, str]:
        headers = {"Authorization": self._config.build_auth_header_value()}
        if session_id:
            headers[_SESSION_ID_HEADER] = session_id
        return headers

    def _raise_for_error_response(
        self,
        method: str,
        response: httpx.Response,
        *,
        session_id: str = "",
    ) -> None:
        status = response.status_code
        code, msg = _extract_error_meta(response)
        redacted_sid = redact_session_id(session_id) if session_id else "-"
        logger.warning(
            "[AgentArtsClient] %s failed: status=%d error_code=%s session=%s",
            method,
            status,
            code or "-",
            redacted_sid,
        )
        if status == 401:
            raise AgentArtsAuthError(
                f"AgentArts {method} authentication failed (status=401, code={code})",
                status_code=status,
                error_code=code,
            )
        if status == 403:
            if code == _TAKEOVER_ERROR_CODE or "takeover" in msg.lower():
                raise AgentArtsTakeoverError(
                    f"AgentArts {method} rejected: manual takeover (code={code})",
                    status_code=status,
                    error_code=code,
                )
            raise AgentArtsAuthError(
                f"AgentArts {method} authorization failed (status=403, code={code})",
                status_code=status,
                error_code=code,
            )
        if status == 429:
            raise AgentArtsQuotaError(
                f"AgentArts {method} quota exceeded (status=429, code={code})",
                status_code=status,
                error_code=code,
            )
        raise AgentArtsTransientError(
            f"AgentArts {method} failed with HTTP {status} (code={code})",
            status_code=status,
            error_code=code,
        )

    async def start_session(
        self,
        name: str,
        session_timeout: int = AGENTARTS_SESSION_TIMEOUT_S,
        *,
        timeout_s: float | None = None,
    ) -> CloudSessionInfo:
        """Create a new cloud browser session via ``PUT sessions-start``."""
        effective_timeout = (
            self._request_timeout_s if timeout_s is None else float(timeout_s)
        )
        try:
            response = await self._client.put(
                "sessions-start",
                headers=self._auth_headers(),
                json={
                    "name": name,
                    "session_timeout": int(session_timeout),
                },
                timeout=effective_timeout,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            logger.warning(
                "[AgentArtsClient] PUT sessions-start unsent error: %s",
                type(exc).__name__,
            )
            raise AgentArtsTransientError(
                f"AgentArts sessions-start unsent error: {type(exc).__name__}"
            ) from exc
        except (
            httpx.WriteTimeout,
            httpx.ReadTimeout,
            httpx.ReadError,
            httpx.RemoteProtocolError,
            httpx.TimeoutException,
        ) as exc:
            logger.warning(
                "[AgentArtsClient] PUT sessions-start outcome unknown: %s",
                type(exc).__name__,
            )
            raise AgentArtsCreateTimeoutError(
                f"AgentArts sessions-start interrupted: {type(exc).__name__}"
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning(
                "[AgentArtsClient] PUT sessions-start http error: %s",
                type(exc).__name__,
            )
            raise AgentArtsTransientError(
                f"AgentArts sessions-start transport error: {type(exc).__name__}"
            ) from exc

        if response.status_code != 200:
            self._raise_for_error_response("sessions-start", response)

        try:
            body = response.json()
        except Exception as exc:  # noqa: BLE001
            raise AgentArtsCreateTimeoutError(
                "AgentArts sessions-start returned invalid JSON"
            ) from exc
        if not isinstance(body, dict):
            raise AgentArtsCreateTimeoutError(
                "AgentArts sessions-start returned non-object payload"
            )
        session_id = str(body.get("session_id") or "").strip()
        if not session_id:
            raise AgentArtsCreateTimeoutError(
                "AgentArts sessions-start missing session_id"
            )
        stream_endpoint, stream_status = _extract_automation_stream(body)
        if not stream_endpoint:
            raise AgentArtsIncompleteCreateError(
                "AgentArts sessions-start missing stream_endpoint",
                session_id=session_id,
            )
        return CloudSessionInfo(
            session_id=session_id,
            stream_endpoint=stream_endpoint,
            stream_status=stream_status,
        )

    async def show_session(
        self,
        session_id: str,
        *,
        timeout_s: float | None = None,
    ) -> CloudSessionStatus | None:
        """Query cloud session status via ``GET sessions-get``.

        Returns ``None`` ONLY when the target session is confirmed terminated
        or non-existent. Network/5xx errors raise ``AgentArtsTransientError``.
        """
        effective_timeout = (
            self._request_timeout_s if timeout_s is None else float(timeout_s)
        )
        try:
            response = await self._client.get(
                "sessions-get",
                headers=self._auth_headers(session_id=session_id),
                timeout=effective_timeout,
            )
        except (httpx.TimeoutException, httpx.HTTPError) as exc:
            logger.warning(
                "[AgentArtsClient] GET sessions-get transient error: session=%s err=%s",
                redact_session_id(session_id),
                type(exc).__name__,
            )
            raise AgentArtsTransientError(
                f"AgentArts sessions-get transport error: {type(exc).__name__}"
            ) from exc

        if _is_confirmed_session_not_found(response):
            return None
        if response.status_code != 200:
            self._raise_for_error_response(
                "sessions-get",
                response,
                session_id=session_id,
            )

        try:
            body = response.json()
        except Exception as exc:  # noqa: BLE001
            raise AgentArtsTransientError(
                "AgentArts sessions-get returned invalid JSON"
            ) from exc
        if not isinstance(body, dict):
            raise AgentArtsTransientError(
                "AgentArts sessions-get returned non-object payload"
            )

        raw_status = str(body.get("status") or "RUNNING").strip()
        if raw_status.upper() in _TERMINAL_SESSION_STATUSES:
            return None

        stream_endpoint, stream_status = _extract_automation_stream(body)
        return CloudSessionStatus(
            session_id=session_id,
            status=raw_status,
            stream_endpoint=stream_endpoint,
            stream_status=stream_status,
        )

    async def stop_session(
        self,
        session_id: str,
        *,
        timeout_s: float | None = None,
    ) -> bool:
        """Stop a cloud browser session via ``PUT sessions-stop``.

        Returns ``True`` if stopped (204/200) or confirmed already gone (404).
        On timeout with remaining budget, runs one quick ``show_session`` check.
        """
        effective_timeout = (
            self._request_timeout_s if timeout_s is None else float(timeout_s)
        )
        deadline = time.monotonic() + effective_timeout
        try:
            response = await self._client.put(
                "sessions-stop",
                headers=self._auth_headers(session_id=session_id),
                timeout=effective_timeout,
            )
        except httpx.TimeoutException:
            logger.warning(
                "[AgentArtsClient] PUT sessions-stop timed out: session=%s",
                redact_session_id(session_id),
            )
            remaining = deadline - time.monotonic()
            # Allow a quick verification probe if budget remains (or default probe
            # when caller did not constrain to an already-exhausted sub-second budget).
            probe_timeout = max(0.2, min(5.0, remaining if remaining > 0.2 else 2.0))
            if timeout_s is not None and remaining <= 0.05:
                return False
            try:
                status = await self.show_session(session_id, timeout_s=probe_timeout)
                return status is None
            except AgentArtsClientError:
                return False
        except httpx.HTTPError as exc:
            logger.warning(
                "[AgentArtsClient] PUT sessions-stop error: session=%s err=%s",
                redact_session_id(session_id),
                type(exc).__name__,
            )
            return False

        if response.status_code in {200, 204} or _is_confirmed_session_not_found(
            response
        ):
            return True

        code, _ = _extract_error_meta(response)
        logger.warning(
            "[AgentArtsClient] PUT sessions-stop status=%d code=%s session=%s",
            response.status_code,
            code or "-",
            redact_session_id(session_id),
        )
        return False

    async def aclose(self) -> None:
        """Close the owned ``httpx.AsyncClient``."""
        if self._owns_client:
            await self._client.aclose()


__all__ = [
    "AgentArtsAuthError",
    "AgentArtsClient",
    "AgentArtsClientError",
    "AgentArtsCreateTimeoutError",
    "AgentArtsIncompleteCreateError",
    "AgentArtsQuotaError",
    "AgentArtsTakeoverError",
    "AgentArtsTransientError",
    "CloudSessionInfo",
    "CloudSessionStatus",
    "build_cloud_session_name",
    "redact_session_id",
]
