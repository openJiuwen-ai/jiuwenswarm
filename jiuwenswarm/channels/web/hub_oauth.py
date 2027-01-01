# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Local handoff for SkillHub-hosted OAuth; no provider secret is stored here."""

from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener, urlopen

_PROVIDERS = frozenset({"gitcode", "github"})
_ATTEMPT_TTL = 10 * 60
_TRUE_VALUES = {"1", "true", "yes", "on", "enabled"}
_lock = threading.Lock()
_attempts: dict[str, dict] = {}


def _allow_insecure_http() -> bool:
    return (
        os.getenv("TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP", "").strip().lower()
        in _TRUE_VALUES
    )


def _hub_base() -> str:
    base = (
        os.getenv("SKILLHUB_OAUTH_BASE_URL")
        or os.getenv("TEAM_SKILLS_HUB_BASE_URL")
        or "https://swarmskills.openjiuwen.com"
    ).rstrip("/")
    parsed = urlsplit(base)
    if parsed.scheme == "https" and parsed.netloc and not parsed.path:
        return base
    if parsed.scheme == "http" and parsed.netloc and not parsed.path:
        # A loopback mock is useful for local integration tests only.
        if parsed.hostname == "127.0.0.1" and parsed.port:
            return base
        # Explicitly configured HTTP test deployments follow the same switch as
        # the Hub API and download client.
        if _allow_insecure_http():
            return base
    # The published SkillHub test deployment uses HTTP; keep this exception exact.
    if base == "http://119.8.233.112:8080":
        return base
    raise ValueError("invalid SkillHub OAuth base URL")


def _prune() -> None:
    now = time.monotonic()
    for flow, attempt in list(_attempts.items()):
        if now - attempt["created"] > _ATTEMPT_TTL:
            del _attempts[flow]


def _validate_callback_url(raw: str) -> str:
    parsed = urlsplit(raw.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("invalid callback URL")
    if parsed.username or parsed.password:
        raise ValueError("invalid callback URL")
    if parsed.query or parsed.fragment:
        raise ValueError("invalid callback URL")
    if (
        parsed.scheme == "http"
        and parsed.hostname not in {"127.0.0.1", "localhost"}
        and not _allow_insecure_http()
    ):
        raise ValueError("insecure callback URL requires TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP")
    path = parsed.path.rstrip("/") or "/oauth/hub/callback"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def start(
    provider: str,
    host: str = "",
    *,
    owner: str = "",
    callback_url: str | None = None,
) -> tuple[int, dict]:
    if os.getenv("TEAM_SKILLS_HUB_AUTH_MODE", "gitcode").strip().lower() != "gitcode":
        return 403, {"error": "AUTH_MODE_UNSUPPORTED"}
    if provider not in _PROVIDERS:
        return 400, {"error": "invalid_provider"}
    try:
        if callback_url is not None:
            callback_base = _validate_callback_url(callback_url)
        else:
            address = urlsplit(f"http://{host}")
            if address.hostname not in {"127.0.0.1", "localhost"} or not address.port or address.path:
                raise ValueError("invalid host")
            callback_base = f"http://127.0.0.1:{address.port}/oauth/hub/callback"
        base = _hub_base()
    except ValueError:
        return 400, {"error": "invalid_configuration"}
    flow, claim = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    redirect_to = f"{callback_base}?{urlencode({'flow': flow})}"
    with _lock:
        _prune()
        _attempts[flow] = {
            "provider": provider,
            "claim": claim,
            "owner": owner,
            "created": time.monotonic(),
            "status": "pending",
        }
    authorize_url = f"{base}/api/v1/auth/oauth/{provider}/start?{urlencode({'redirect_to': redirect_to})}"
    return 200, {"authorize_url": authorize_url, "flow": flow, "claim": claim}


def complete(query: dict[str, str]) -> tuple[int, dict]:
    flow = query.get("flow", "")
    provider = query.get("oauth_provider", "")
    with _lock:
        _prune()
        attempt = _attempts.get(flow)
        if not attempt:
            return 404, {"error": "unknown_flow"}
        if attempt["status"] != "pending" or (provider and provider != attempt["provider"]):
            return 400, {"error": "invalid_callback"}
        provider = attempt["provider"]
        attempt["status"] = "processing"

    error = query.get("oauth_error") or query.get("oauth_error_code")
    if error:
        outcome = {"status": "failed", "error": str(error)[:300]}
    else:
        session = query.get("oauth_session", "")
        if not 8 <= len(session) <= 256:
            outcome = {"status": "failed", "error": "missing_session"}
        else:
            try:
                hub_base = _hub_base()
                request = Request(
                    f"{hub_base}/api/v1/auth/oauth/{provider}/session",
                    data=json.dumps({"session": session}).encode(),
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                )
                # This one HTTP test deployment is directly reachable even when a global proxy is configured.
                open_request = (
                    build_opener(ProxyHandler({})).open
                    if hub_base == "http://119.8.233.112:8080"
                    else urlopen
                )
                with open_request(request, timeout=15) as response:
                    body = json.loads(response.read(65536))
                data = body.get("data") if isinstance(body, dict) else None
                token = data.get("access_token") if isinstance(data, dict) else None
                if not isinstance(token, str) or not token:
                    raise ValueError("invalid session response")
                outcome = {
                    "status": "complete", "provider": provider,
                    "access_token": token, "user": data.get("user"),
                }
            except (OSError, ValueError):
                outcome = {"status": "failed", "error": "session_exchange_failed"}
    with _lock:
        attempt.update(outcome)
    return 200, {"status": outcome["status"]}


def result(flow: str, claim: str, *, owner: str = "") -> tuple[int, dict]:
    if os.getenv("TEAM_SKILLS_HUB_AUTH_MODE", "gitcode").strip().lower() != "gitcode":
        return 403, {"error": "AUTH_MODE_UNSUPPORTED"}
    with _lock:
        _prune()
        attempt = _attempts.get(flow)
        if not attempt or not hmac.compare_digest(str(attempt.get("owner", "")), owner):
            return 404, {"error": "unknown_flow"}
        if not claim or not hmac.compare_digest(attempt["claim"], claim):
            return 404, {"error": "unknown_flow"}
        if attempt["status"] in {"pending", "processing"}:
            return 200, {"status": "pending"}
        del _attempts[flow]
        return 200, {
            key: attempt[key]
            for key in ("status", "provider", "access_token", "user", "error")
            if key in attempt
        }
