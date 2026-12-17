# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Host-side orchestration for session-scoped runtime resources.

This module is intentionally vendor-neutral: it resolves the configured
provider name, derives a single-source multi-tenant ``owner_scope``, coordinates
the four AgentServer lifecycle hooks (startup, disconnect local close, explicit
session/team deletion, and graceful shutdown), and implements the host
``RuntimeResourceNoticeEmitter`` over the ``chat.system_notice`` side channel.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.runtime_resource import (
    RuntimeResourceError,
    SessionRuntimeResourceRegistry,
)
from openjiuwen.harness.tools.browser_move.playwright_runtime.config import (
    BrowserInstanceConfig,
)
from openjiuwen.harness.tools.browser_move.playwright_runtime.service import (
    BrowserService,
)

from jiuwenswarm.agents.harness.common.browser_env import (
    resolve_browser_resource_provider,
    resolve_browser_resource_provider_config,
)
from jiuwenswarm.edition import is_enterprise
from jiuwenswarm.server.runtime.tenant_context import (
    get_bound_tenant_root,
    get_bound_workspace_key,
)

logger = logging.getLogger(__name__)

_START_LOCK: asyncio.Lock | None = None
_START_LOCK_LOOP: asyncio.AbstractEventLoop | None = None
_STARTED_PROVIDERS: set[str] = set()
_HOST_EMITTER_LOCK = threading.RLock()
_HOST_NOTICE_EMITTER: _HostRuntimeResourceNoticeEmitter | None = None
_LIFECYCLE_TIMEOUT_SEC = 10.0


def _get_start_lock() -> asyncio.Lock:
    """Return an ``asyncio.Lock`` bound to the current running event loop."""
    global _START_LOCK, _START_LOCK_LOOP
    loop = asyncio.get_running_loop()
    if _START_LOCK is None or _START_LOCK_LOOP is not loop:
        _START_LOCK = asyncio.Lock()
        _START_LOCK_LOOP = loop
    return _START_LOCK


def _infer_tenant_root_from_sessions_root(
    sessions_root: str | Path | None,
) -> Path | None:
    """Infer ``<tenant_root>`` from canonical ``<tenant_root>/agent/sessions``."""
    if sessions_root is None:
        return None
    try:
        path = Path(sessions_root).expanduser()
    except (TypeError, ValueError):
        return None
    if path.name != "sessions" or path.parent.name != "agent":
        return None
    tenant_root = path.parent.parent
    if tenant_root == path.parent:
        return None
    return tenant_root


def _infer_workspace_key_from_tenant_root(tenant_root: Path | None) -> str | None:
    """Infer ``workspace_key`` from enterprise ``<root>/workspace_<key>``."""
    if tenant_root is None:
        return None
    name = tenant_root.name
    prefix = "workspace_"
    if name.startswith(prefix) and len(name) > len(prefix):
        return name.removeprefix(prefix)
    return None


def resolve_tenant_scope_namespace(
    *,
    sessions_root: str | Path | None = None,
    workspace_key: str | None = None,
    require_if_enterprise: bool = True,
) -> str:
    """Derive a stable tenant+workspace namespace prefix.

    Returns ``""`` in single-tenant mode. In enterprise/multi-tenant mode,
    returns ``f"tenant:{sha256(norm_root)[:16]}:ws:{workspace_key}"`` and fails
    closed when ``tenant_root`` is missing and ``require_if_enterprise=True``.
    """
    tenant_root = get_bound_tenant_root()
    bound_ws = get_bound_workspace_key()
    enterprise = is_enterprise()

    if tenant_root is None and enterprise and sessions_root is not None:
        tenant_root = _infer_tenant_root_from_sessions_root(sessions_root)

    if not enterprise and tenant_root is None:
        return ""

    if tenant_root is None:
        if require_if_enterprise:
            raise RuntimeResourceError(
                "Missing bound tenant_root for enterprise runtime resource scope"
            )
        return ""

    norm_root = os.path.normcase(os.path.normpath(str(tenant_root.resolve())))
    tenant_digest = hashlib.sha256(norm_root.encode("utf-8")).hexdigest()[:16]
    inferred_ws = (
        _infer_workspace_key_from_tenant_root(tenant_root) if enterprise else None
    )
    explicit_ws = (workspace_key or "").strip() or None
    ws_candidate = bound_ws or inferred_ws or explicit_ws or "default"
    ws = ws_candidate.strip() or "default"
    if "::" in ws:
        raise RuntimeResourceError(f"workspace_key must not contain '::': {ws!r}")
    return f"tenant:{tenant_digest}:ws:{ws}"


def build_session_resource_owner_scope(
    session_id: str,
    *,
    scope_namespace: str = "",
) -> str:
    """Compose canonical ``owner_scope`` shared by assembly, cleanup and delete."""
    sid = (session_id or "").strip()
    if not sid:
        return ""
    ns = (scope_namespace or "").strip()
    return f"{ns}::{sid}" if ns else sid


def parse_owner_scope_session_id(owner_scope: str) -> tuple[str, str]:
    """Split ``owner_scope`` back into ``(scope_namespace, root_session_id)``."""
    raw = (owner_scope or "").strip()
    if "::" in raw:
        ns, sid = raw.split("::", 1)
        return ns.strip(), sid.strip()
    return "", raw


def build_configured_browser_instance(
    config_base: dict[str, Any] | None = None,
    *,
    parent_session_id: str = "",
    slot_key: str = "",
) -> BrowserInstanceConfig | None:
    """Build ``BrowserInstanceConfig`` when an external provider is enabled."""
    provider_name = resolve_browser_resource_provider(config_base)
    if not provider_name:
        return None
    ns = resolve_tenant_scope_namespace()
    pid = (parent_session_id or "").strip()
    owner_scope = (
        build_session_resource_owner_scope(pid, scope_namespace=ns) if pid else ""
    )
    raw_slot = (slot_key or "").strip()
    if raw_slot:
        resolved_key = (
            build_session_resource_owner_scope(raw_slot, scope_namespace=ns)
            if (ns and not raw_slot.startswith(f"{ns}::"))
            else raw_slot
        )
    else:
        resolved_key = owner_scope
    return BrowserInstanceConfig(
        key=resolved_key,
        resource_provider=provider_name,
        scope_namespace=ns,
        owner_scope=owner_scope,
    )


class _HostRuntimeResourceNoticeEmitter:
    """Write runtime notices idempotently to user-visible history and push."""

    def __init__(self, *, sessions_root: str | Path | None = None) -> None:
        self._sessions_root = sessions_root
        self._lock = threading.RLock()
        self._emitted_notices: dict[str, set[str]] = {}

    def clear_owner_scope(self, owner_scope: str) -> None:
        """Forget dedup entries for a deleted ``owner_scope``."""
        key = (owner_scope or "").strip()
        if not key:
            return
        with self._lock:
            self._emitted_notices.pop(key, None)

    def clear_all(self) -> None:
        """Clear all in-process dedup entries (shutdown / tests)."""
        with self._lock:
            self._emitted_notices.clear()

    async def emit_notice(
        self,
        owner_scope: str,
        slot_key: str,
        notice_id: str,
        message: str,
    ) -> bool:
        """Persist ``chat.system_notice`` and push online; True only if persisted."""
        owner_norm = (owner_scope or "").strip()
        slot_norm = (slot_key or "").strip()
        msg = (message or "").strip()
        if not owner_norm or not slot_norm or not msg:
            return False

        scope_ns, root_session_id = parse_owner_scope_session_id(owner_norm)
        if not root_session_id:
            return False

        current_ns = resolve_tenant_scope_namespace(
            sessions_root=self._sessions_root,
            require_if_enterprise=False,
        )
        if is_enterprise() and not current_ns:
            return False
        if current_ns != scope_ns:
            return False

        nid = str(notice_id or "").strip()
        if nid:
            with self._lock:
                if nid in self._emitted_notices.get(owner_norm, ()):
                    return True

        member_name = ""
        prefix = f"{owner_norm}::"
        if slot_norm != owner_norm and slot_norm.startswith(prefix):
            member_name = slot_norm.removeprefix(prefix).strip()
        rendered_message = f"[{member_name}] {msg}" if member_name else msg
        request_id = f"runtime_notice:{nid or uuid.uuid4().hex[:12]}"
        extra: dict[str, Any] = {"notice_id": nid}
        if member_name:
            extra["member_name"] = member_name

        sessions_root_path = (
            Path(self._sessions_root) if self._sessions_root is not None else None
        )
        sessions_root_str = (
            str(sessions_root_path) if sessions_root_path is not None else None
        )

        def _validate_and_persist_sync() -> tuple[dict[str, Any] | None, bool]:
            from jiuwenswarm.server.runtime.session.session_history import (
                append_history_record,
                flush_session_history,
                load_history_records,
                resolve_session_dir,
            )
            from jiuwenswarm.server.runtime.session.session_metadata import (
                build_server_push_message,
                get_session_delivery_context,
                get_session_metadata,
            )

            session_dir, invalid_reason = resolve_session_dir(
                root_session_id,
                create=False,
                sessions_root=sessions_root_path,
            )
            if invalid_reason or session_dir is None or not session_dir.exists():
                return None, False

            if nid:
                existing = load_history_records(
                    root_session_id,
                    sessions_root=sessions_root_str,
                )
                for rec in reversed(existing):
                    if rec.get("event_type") != "chat.system_notice":
                        continue
                    same_notice = (
                        rec.get("request_id") == request_id
                        or rec.get("notice_id") == nid
                    )
                    if same_notice:
                        with self._lock:
                            self._emitted_notices.setdefault(owner_norm, set()).add(nid)
                        return None, True

            delivery_ctx = (
                get_session_delivery_context(
                    root_session_id,
                    sessions_root=sessions_root_path,
                )
                or {}
            )
            metadata = get_session_metadata(
                root_session_id,
                enable_writeback=False,
                sessions_root=sessions_root_path,
            )
            channel_id = (
                str(
                    delivery_ctx.get("channel_id")
                    or metadata.get("channel_id")
                    or "web"
                ).strip()
                or "web"
            )
            raw_mode = str(metadata.get("mode") or "").strip().lower()
            mode = (
                "team"
                if (raw_mode == "team" or bool(member_name))
                else (raw_mode or None)
            )
            append_history_record(
                session_id=root_session_id,
                request_id=request_id,
                channel_id=channel_id,
                role="assistant",
                content=rendered_message,
                timestamp=time.time(),
                event_type="chat.system_notice",
                extra=extra,
                mode=mode,
                sessions_root=sessions_root_str,
            )
            flush_session_history(root_session_id, sessions_root=sessions_root_str)
            if nid:
                with self._lock:
                    self._emitted_notices.setdefault(owner_norm, set()).add(nid)
            payload: dict[str, Any] = {
                "event_type": "chat.system_notice",
                "content": rendered_message,
                "notice_id": nid,
            }
            if member_name:
                payload["member_name"] = member_name
            return (
                build_server_push_message(
                    session_id=root_session_id,
                    request_id=request_id,
                    payload=payload,
                    fallback_channel_id=channel_id,
                    sessions_root=sessions_root_path,
                ),
                False,
            )

        try:
            push_msg, already_persisted = await asyncio.to_thread(
                _validate_and_persist_sync
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[RuntimeResource] persist chat.system_notice failed: "
                "session_id=%s error_type=%s",
                root_session_id,
                type(exc).__name__,
            )
            return False

        if already_persisted:
            return True
        if push_msg is None:
            return False

        try:
            from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

            server = AgentWebSocketServer.current_instance()
            if server is not None:
                await server.send_push(push_msg)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[RuntimeResource] push chat.system_notice failed: "
                "session_id=%s error_type=%s",
                root_session_id,
                type(exc).__name__,
            )
        return True


def get_host_runtime_resource_notice_emitter() -> _HostRuntimeResourceNoticeEmitter:
    """Return the process-level host notice emitter singleton."""
    global _HOST_NOTICE_EMITTER
    with _HOST_EMITTER_LOCK:
        if _HOST_NOTICE_EMITTER is None:
            _HOST_NOTICE_EMITTER = _HostRuntimeResourceNoticeEmitter()
        return _HOST_NOTICE_EMITTER


async def start_configured_runtime_resources(
    config_base: dict[str, Any] | None = None,
) -> bool:
    """Start the configured runtime resource provider once per AgentServer process.

    Registration != activation: when ``browser.resource_provider`` is empty no
    provider is started. Errors are logged without secrets and never block
    AgentServer startup.
    """
    SessionRuntimeResourceRegistry.register_notice_emitter(
        get_host_runtime_resource_notice_emitter()
    )
    provider_name = resolve_browser_resource_provider(config_base)
    if not provider_name:
        return False

    async with _get_start_lock():
        if provider_name in _STARTED_PROVIDERS:
            return True
        provider = SessionRuntimeResourceRegistry.get(provider_name)
        if provider is None:
            logger.error(
                "[RuntimeResource] configured provider=%s is not registered; "
                "external resource tasks will fail closed",
                provider_name,
            )
            return False

        opaque_cfg = resolve_browser_resource_provider_config(
            provider_name, config_base
        )
        try:
            await asyncio.wait_for(
                provider.start(opaque_cfg),
                timeout=_LIFECYCLE_TIMEOUT_SEC,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "[RuntimeResource] provider=%s start failed "
                "(AgentServer continues): error_type=%s",
                provider_name,
                type(exc).__name__,
            )
            return False

        _STARTED_PROVIDERS.add(provider_name)
        logger.info("[RuntimeResource] provider=%s started", provider_name)
        return True


async def close_local_runtime_resources_for_session(
    session_id: str,
    *,
    sessions_root: str | Path | None = None,
    workspace_key: str | None = None,
) -> int:
    """Close only local MCP bindings for ``session_id`` (disconnect / adapter eviction).

    Never calls ``release_owner_scope_all`` and never stops remote instances.
    """
    sid = (session_id or "").strip()
    if not sid:
        return 0
    ns = resolve_tenant_scope_namespace(
        sessions_root=sessions_root,
        workspace_key=workspace_key,
        require_if_enterprise=False,
    )
    if is_enterprise() and not ns:
        logger.warning(
            "[RuntimeResource] skip local close without tenant_root "
            "in enterprise mode: session_id=%s",
            sid,
        )
        return 0
    owner_scope = build_session_resource_owner_scope(sid, scope_namespace=ns)
    if not owner_scope:
        return 0
    try:
        return await BrowserService.close_mcp_bindings_for_owner(owner_scope)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[RuntimeResource] close_local failed: session_id=%s error_type=%s",
            sid,
            type(exc).__name__,
        )
        return 0


async def release_runtime_resources_for_session(
    session_id: str,
    *,
    reason: str = "session_delete",
    sessions_root: str | Path | None = None,
    workspace_key: str | None = None,
) -> None:
    """Explicitly reclaim local & remote runtime resources for a deleted session."""
    sid = (session_id or "").strip()
    if not sid:
        return
    ns = resolve_tenant_scope_namespace(
        sessions_root=sessions_root,
        workspace_key=workspace_key,
        require_if_enterprise=False,
    )
    if is_enterprise() and not ns:
        logger.warning(
            "[RuntimeResource] skip release without tenant_root "
            "in enterprise mode: session_id=%s",
            sid,
        )
        return
    owner_scope = build_session_resource_owner_scope(sid, scope_namespace=ns)
    if not owner_scope:
        return

    async def _close_local() -> None:
        await BrowserService.close_mcp_bindings_for_owner(owner_scope)

    try:
        await asyncio.wait_for(
            SessionRuntimeResourceRegistry.release_owner_scope_all(
                owner_scope,
                reason=reason,
                on_close_local=_close_local,
            ),
            timeout=_LIFECYCLE_TIMEOUT_SEC,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[RuntimeResource] release_owner_scope_all failed: "
            "session_id=%s error_type=%s",
            sid,
            type(exc).__name__,
        )
    finally:
        get_host_runtime_resource_notice_emitter().clear_owner_scope(owner_scope)


async def shutdown_runtime_resources() -> None:
    """Idempotently shut down all runtime resource providers on process exit."""
    try:
        await asyncio.wait_for(
            SessionRuntimeResourceRegistry.shutdown_all(),
            timeout=_LIFECYCLE_TIMEOUT_SEC,
        )
    except TimeoutError:
        logger.warning(
            "[RuntimeResource] shutdown_all timed out after %.1fs",
            _LIFECYCLE_TIMEOUT_SEC,
        )
    finally:
        _STARTED_PROVIDERS.clear()
        SessionRuntimeResourceRegistry.register_notice_emitter(None)
        if _HOST_NOTICE_EMITTER is not None:
            _HOST_NOTICE_EMITTER.clear_all()


__all__ = [
    "build_configured_browser_instance",
    "build_session_resource_owner_scope",
    "close_local_runtime_resources_for_session",
    "get_host_runtime_resource_notice_emitter",
    "parse_owner_scope_session_id",
    "release_runtime_resources_for_session",
    "resolve_tenant_scope_namespace",
    "shutdown_runtime_resources",
    "start_configured_runtime_resources",
]
