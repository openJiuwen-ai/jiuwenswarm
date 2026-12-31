# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Trusted Gateway identity and log context for the publish RPCs."""

from __future__ import annotations

import base64
from contextvars import ContextVar, Token
import hmac
import json
import os
import re
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from jiuwenswarm.common.hub_env import hub_env

PERSONAL_KEYCLOAK_PUBLISH_KINDS = frozenset({"skill", "agent_template", "agent_group"})
SKILL_DB_ID_PREFIX = "skill-db-"
SKILL_DB_ID_PATTERN = re.compile(SKILL_DB_ID_PREFIX + r"[a-f0-9]{32}")
_publish_trace: ContextVar[str] = ContextVar("asset_publish_trace", default="")


class PublishContextError(ValueError):
    """Carry a safe publish error code."""


def publish_auth_mode() -> str:
    mode = hub_env("AGENTIC_HUB_AUTH_MODE", "gitcode").strip().lower()
    if mode not in {"gitcode", "keycloak"}:
        raise PublishContextError("AUTH_MODE_UNSUPPORTED")
    return mode


def keycloak_hub_url(value: str | None) -> str:
    url = (value or hub_env("AGENTIC_HUB_BASE_URL") or "").strip().rstrip("/")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
    except ValueError:
        raise PublishContextError("INVALID_HUB_CONFIGURATION") from None
    if parsed.scheme != "https" or not host:
        raise PublishContextError("INVALID_HUB_CONFIGURATION")
    public_hub = host.rstrip(".") in {
        "swarmskills.openjiuwen.com",
        "agentichub.openjiuwen.com",
    }
    if public_hub or any(
        (parsed.username is not None, parsed.password is not None, parsed.query, parsed.fragment)
    ):
        raise PublishContextError("INVALID_HUB_CONFIGURATION")
    return url


def publish_owner(ws: Any, params: dict, *, mode: str, trusted_ipc: bool = False) -> str | None:
    """Accept Gateway fields only on the existing authenticated internal link."""
    if mode == "gitcode":
        if "_auth_mode" in params or "_publish_owner" in params:
            raise PublishContextError("AUTH_MODE_UNSUPPORTED")
        return None

    if not trusted_ipc:
        expected = os.getenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "").strip()
        request = getattr(ws, "request", None)
        headers = (
            getattr(request, "headers", None)
            or getattr(ws, "request_headers", None)
            or getattr(ws, "headers", None)
            or {}
        )
        name = "X-Jiuwen-Gateway-Internal"
        try:
            all_values = getattr(headers, "get_all", None) or getattr(headers, "getlist", None)
            if all_values is not None and len(all_values(name)) != 1:
                raise PublishContextError("AUTH_REQUIRED")
            provided = headers.get(name, "")
        except (ValueError, KeyError):
            raise PublishContextError("AUTH_REQUIRED") from None
        if (
            not expected
            or not isinstance(provided, str)
            or not hmac.compare_digest(expected.encode(), provided.encode())
        ):
            raise PublishContextError("AUTH_REQUIRED")
    if params.get("_auth_mode") != mode:
        raise PublishContextError("AUTH_MODE_UNSUPPORTED")
    owner = params.get("_publish_owner")
    owner_id = owner.get("iam_user_id") if isinstance(owner, dict) else None
    if not isinstance(owner_id, str):
        raise PublishContextError("AUTH_REQUIRED")
    if re.fullmatch(r"fuser_[0-9a-f]{32}", owner_id):
        return owner_id
    try:
        return str(UUID(owner_id))
    except ValueError:
        raise PublishContextError("AUTH_REQUIRED") from None


def publish_token_expired(token: str) -> bool:
    """Reject clearly expired JWTs early. Gateway and Hub verify the token."""
    parts = token.split(".")
    if len(parts) != 3:
        return False
    try:
        payload = parts[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        expires_at = claims.get("exp") if isinstance(claims, dict) else None
        return type(expires_at) in (int, float) and expires_at <= time.time()
    except (TypeError, ValueError, RecursionError):
        return False


def publish_log_id(value: object) -> str:
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,96}", value):
        return value
    return ""


def set_publish_trace(metadata: object) -> Token[str]:
    traceparent = metadata.get("traceparent", "") if isinstance(metadata, dict) else ""
    if not isinstance(traceparent, str) or not re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}", traceparent):
        traceparent = ""
    return _publish_trace.set(traceparent)


def reset_publish_trace(token: Token[str]) -> None:
    _publish_trace.reset(token)


def publish_traceparent() -> str:
    return _publish_trace.get()


def publish_trace_id() -> str:
    return publish_traceparent()[3:35]
