# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Enterprise audit emit entry for jiuwenswarm.

Gateway ``emit_audit_*`` prefers ``audit_claw_log`` once this module is
registered on ``agent_gateway.common.external_providers`` domain
``audit_emit``. Personal edition and a missing managed config both return
without writing. Failures are warnings and never propagate to the caller.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

logger = logging.getLogger(__name__)


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _first(*values: Any) -> str:
    for value in values:
        text = _text(value)
        if text:
            return text
    return ""


def audit_claw_log(
    *,
    submdl: str,
    proc: str,
    success: bool,
    uid: str | None = None,
    session_id: str | None = None,
    request_id: str | None = None,
    rspcd: str | None = None,
    desc: str | None = None,
    message: str | None = None,
    level: str | None = None,
    caller: str | None = None,
    extra: dict[str, Any] | None = None,
    **details: Any,
) -> None:
    """Emit one UA/EVT through ``foundation.audit.log_event``.

    Explicit ``uid`` / ``session_id`` / ``request_id`` win. Missing values
    fall back to the request ContextVar, then the session routing table.
    ``agent_pod`` is always attached from ``HOSTNAME``.
    """
    try:
        from jiuwenswarm.enterprise import is_enterprise

        if not is_enterprise():
            return
        from agent_gateway.enterprise.capabilities.audit.audit_gate import (
            is_audit_config_enabled,
        )

        if not is_audit_config_enabled():
            return
        from openjiuwen_runtime.foundation.audit import (
            audit_context_snapshot,
            log_event,
            lookup_routing,
        )

        snapshot = audit_context_snapshot()
        sid_hint = _first(session_id, snapshot.get("session_id"))
        routing = lookup_routing(sid_hint) if sid_hint else {}
        resolved_uid = _first(uid, snapshot.get("user_id"), routing.get("user_id"))
        resolved_sid = _first(session_id, snapshot.get("session_id"), routing.get("session_id"))
        resolved_rid = _first(
            request_id, snapshot.get("request_id"), routing.get("request_id"),
        )
        merged_extra: dict[str, Any] = {"agent_pod": os.environ.get("HOSTNAME", "")}
        if isinstance(extra, dict):
            merged_extra.update(extra)
        if caller:
            merged_extra["caller"] = caller
        for key, value in details.items():
            if value is not None:
                merged_extra[str(key)] = value
        log_event(
            submdl=str(submdl),
            proc=str(proc),
            success=bool(success),
            uid=resolved_uid or None,
            session_id=resolved_sid,
            request_id=resolved_rid,
            user_id=resolved_uid,
            group_id=_first(snapshot.get("group_id"), routing.get("group_id")),
            bot_id=_first(snapshot.get("bot_id"), routing.get("bot_id")),
            rspcd=None if rspcd is None else str(rspcd),
            desc=None if desc is None else str(desc),
            message="" if message is None else str(message),
            level=None if level is None else str(level),
            extra=merged_extra,
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "audit_claw_log failed submdl=%s proc=%s", submdl, proc, exc_info=True,
        )


def bind_audit_routing(request: Any) -> None:
    """Store the agent request route for later audit events. Personal edition no-ops."""
    try:
        from jiuwenswarm.enterprise import is_enterprise

        if not is_enterprise():
            return
        from openjiuwen_runtime.foundation.audit import bind_routing

        metadata = getattr(request, "metadata", None)
        if not isinstance(metadata, dict):
            metadata = {}
        params = getattr(request, "params", None)
        if not isinstance(params, dict):
            params = {}

        def _pick(*names: str) -> str:
            for source in (metadata, params):
                for name in names:
                    text = _text(source.get(name))
                    if text:
                        return text
            return ""

        bind_routing(
            session_id=_text(getattr(request, "session_id", None)),
            user_id=_text(getattr(request, "user_id", None)) or _pick("user_id"),
            request_id=_text(getattr(request, "request_id", None)),
            group_id=_pick("group_id"),
            bot_id=_pick("bot_id"),
            channel_id=_text(getattr(request, "channel_id", None)) or _pick("channel_id"),
        )
    except Exception:  # noqa: BLE001
        logger.debug("bind_audit_routing skipped", exc_info=True)


def install_audit_emit_provider() -> None:
    """Register this module as the gateway ``audit_emit`` implementation.

    A missing gateway package or a registration error must not block startup.
    Unregistered processes keep the foundation ``log_audit`` fallback.
    """
    try:
        from agent_gateway.common.external_providers import (
            AUDIT_EMIT_DOMAIN,
            register,
        )

        register(AUDIT_EMIT_DOMAIN, sys.modules[__name__])
    except Exception:  # noqa: BLE001
        logger.warning("audit emit provider registration skipped", exc_info=True)
