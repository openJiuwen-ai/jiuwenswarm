# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""MCP connect / auth / credential RPC operations.

Thin ``execute_*`` wrappers for connect lifecycle (shared by personal
``mcp_hub`` and the enterprise facade). Catalogue/install lives in
``marketplace_ops``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from jiuwenswarm.server.runtime.mcp.sanitize import _mask_sensitive_fields

logger = logging.getLogger(__name__)


def _key_error_text(exc: KeyError) -> str:
    """Unwrap a KeyError message: ``str(KeyError)`` adds another quote layer."""
    return str(exc.args[0]) if exc.args else str(exc)


async def run_mcp_connect_flow(
    services: Any, name: str, *, rollback_on_probe_failure: bool = True
) -> dict[str, Any]:
    """Run the shared connect flow and return a frontend payload."""
    from jiuwenswarm.common.mcp_config import (
        PROBE_AUTH_REJECTED,
        classify_probe_failure,
        discard_probed_mcp,
    )
    from jiuwenswarm.server.runtime.mcp.registry import (
        connect_mcp,
        was_connect_cancelled,
    )

    item = await asyncio.to_thread(connect_mcp, name)
    if was_connect_cancelled(name):
        # User cancelled while connect_mcp was still running (slow CLI
        # install / auth step); cancel_connect already killed the pending
        # auth proc and rolled back any connecting record.
        logger.info("[mcp] connect '%s' cancelled by user", name)
        return {"type": "cancelled", "name": name}
    if isinstance(item, dict) and item.get("auth_required"):
        return {"type": "auth_required", **_mask_sensitive_fields(item)}
    if isinstance(item, dict) and item.get("credentials_required"):
        # Required-token fields are metadata, not secrets.
        return {"type": "credentials_required", **item}
    # Confirm server-bearing MCPs are actually usable before connected.
    probe_ok, probe_reason = await services.agent_manager.probe_mcp_live_connection(name)
    # Cancel may land while the probe is in flight; cancel_connect already
    # rolled the record back, so a late result must not override it.
    if was_connect_cancelled(name):
        logger.info("[mcp] connect '%s' cancelled during probe", name)
        await discard_probed_mcp(name)
        return {"type": "cancelled", "name": name}
    if not probe_ok:
        logger.warning("[mcp] probe failed for '%s': %s", name, probe_reason)
        failure = classify_probe_failure(probe_reason)
        if rollback_on_probe_failure:
            try:
                from jiuwenswarm.server.runtime.mcp.registry import (
                    rollback_failed_connect,
                )
                rollback_failed_connect(
                    name,
                    wipe_credentials=failure["code"] == PROBE_AUTH_REJECTED,
                )
            except Exception as rollback_exc:  # noqa: BLE001
                logger.warning(
                    "[mcp] rollback failed-probe entry '%s' failed: %s",
                    name, rollback_exc,
                )
        else:
            try:
                from jiuwenswarm.server.runtime.mcp.registry import (
                    settle_connecting_mcp,
                )
                settle_connecting_mcp(name, probe_ok=False)
            except Exception as settle_exc:  # noqa: BLE001
                logger.warning(
                    "[mcp] settle failed-probe entry '%s' failed: %s",
                    name, settle_exc,
                )
        return {"type": "connect_failed", **failure, "name": name}
    # Promote connecting state and sync skill-only credentials.
    try:
        from jiuwenswarm.server.runtime.mcp.state_store import (
            set_mcp_state,
        )
        set_mcp_state(name, state="connected")
    except Exception as flip_exc:  # noqa: BLE001
        logger.warning(
            "[mcp] flip connecting→connected after connect failed for '%s': %s",
            name, flip_exc,
        )
    try:
        services.agent_manager.sync_mcp_credentials()
    except Exception as sync_exc:  # noqa: BLE001
        logger.warning("[mcp] sync_mcp_credentials after connect failed: %s", sync_exc)
    return {
        "type": "connected",
        "name": name,
        "applied": True,
        "item": _mask_sensitive_fields(item),
    }


async def finalize_cli_auth(
    services: Any, name: str, item: dict[str, Any]
) -> dict[str, Any]:
    """Run the post-auth side-effects for a CLI MCP connect.

    Auth is done; skills were installed during registry ``_finalize_cli``.
    Syncs MCP tokens into os.environ so bundled skill scripts (BashTool
    inherits os.environ) see their token env vars, then promotes
    connecting → connected. The MCP is NOT loaded into the agent here —
    session-level enable is driven by the ``mcp`` field on chat.send (see
    reconcile_session_mcp). Returns a payload dict for the push signal.
    """
    try:
        from jiuwenswarm.server.runtime.mcp.state_store import (
            set_mcp_state,
        )
        set_mcp_state(name, state="connected")
    except Exception as flip_exc:  # noqa: BLE001
        logger.warning(
            "[mcp] flip connecting→connected after CLI auth failed for '%s': %s",
            name, flip_exc,
        )
    try:
        services.agent_manager.sync_mcp_credentials()
    except Exception as sync_exc:  # noqa: BLE001
        logger.warning("[mcp] sync_mcp_credentials after CLI auth failed: %s", sync_exc)
    return {
        "type": "connected",
        "name": name,
        "applied": True,
        "item": _mask_sensitive_fields(item),
    }


async def await_cli_auth(
    services: Any,
    name: str,
    step_index: int,
    *,
    max_attempts: int = 200,
    delay: float = 3.0,
) -> dict[str, Any]:
    """Poll a CLI MCP's auth status until authenticated, returning the result.

    Holds the RPC open — the frontend shows a "connecting…" spinner — and
    loops :func:`complete_cli_auth` until the user finishes OAuth, then runs
    the post-auth side-effects and returns a ``connected`` payload (or
    ``auth_failed`` on timeout/error).

    Multi-step CLIs (e.g. feishu: config init → auth login): when a step
    completes and the next needs user action, ``complete_cli_auth`` returns
    ``auth_required=True`` with the new ``step_index``; we adopt it as
    ``cur_step`` so the next poll queries the new step.
    """
    from jiuwenswarm.server.runtime.mcp.registry import (
        CliConnectError,
        complete_cli_auth,
        was_connect_cancelled,
    )

    cur_step = max(0, int(step_index))
    last_output = ""
    try:
        for attempt in range(max_attempts):
            if was_connect_cancelled(name):
                logger.info("[mcp] await_cli_auth '%s' cancelled by user", name)
                return {"type": "cancelled", "name": name}
            item = await asyncio.to_thread(complete_cli_auth, name, cur_step)
            if not isinstance(item, dict):
                raise ValueError(f"complete_cli_auth returned non-dict: {item!r}")
            if item.get("auth_required"):
                new_step = item.get("step_index")
                if isinstance(new_step, (int, float)):
                    cur_step = max(cur_step, int(new_step))
                last_output = str(item.get("output") or item.get("matched") or "")[:300]
                logger.debug(
                    "[mcp] await_cli_auth '%s' still pending (attempt %d/%d, step %d): %s",
                    name, attempt + 1, max_attempts, cur_step, last_output[:200],
                )
                await asyncio.sleep(delay)
                continue
            if was_connect_cancelled(name):
                logger.info(
                    "[mcp] await_cli_auth '%s' cancelled after auth completed", name,
                )
                return {"type": "cancelled", "name": name}
            return await finalize_cli_auth(services, name, item)
        logger.warning(
            "[mcp] await_cli_auth '%s' timed out after %d attempts (~%.0f min). "
            "last status output: %s",
            name, max_attempts, max_attempts * delay / 60, last_output,
        )
        timeout_error = "Authorization timed out. Retry connect."
        if last_output:
            timeout_error = f"{timeout_error} (last status: {last_output})"
        return {"type": "auth_failed", "name": name, "error": timeout_error}
    except CliConnectError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] await_cli_auth '%s' failed: %s", name, exc)
        return {"type": "auth_failed", "name": name, "error": str(exc)}


async def execute_connect(
    services: Any, params: dict[str, Any] | None
) -> tuple[bool, dict[str, Any]]:
    """Connect an installed MCP. Returns ``(ok, payload)``."""
    from jiuwenswarm.server.runtime.mcp.control import mcp_change_guard
    from jiuwenswarm.server.runtime.mcp.registry import CliConnectError

    name = ""
    try:
        params = params or {}
        name = str(params.get("name", "")).strip()
        if not name:
            raise ValueError("mcp name is required")
        async with mcp_change_guard(services.agent_manager, name):
            payload = await run_mcp_connect_flow(services, name)
        if payload.get("type") == "connect_failed":
            return False, payload
        return True, payload
    except KeyError as exc:
        return False, {
            "type": "connect_failed",
            "error": _key_error_text(exc),
            "code": "MCP_NOT_FOUND",
        }
    except CliConnectError as exc:
        return False, {
            "type": "connect_failed",
            "error": str(exc),
            "code": exc.code,
            "runtime": exc.runtime,
            "install_cmd": exc.install_cmd,
            "name": name,
        }
    except ValueError as exc:
        return False, {
            "type": "bad_request",
            "error": str(exc),
            "code": "MCP_BAD_REQUEST",
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] connect failed: %s", exc)
        return False, {
            "type": "internal_error",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


async def execute_cancel_connect(
    params: dict[str, Any] | None,
) -> tuple[bool, dict[str, Any]]:
    """Abort an in-flight connect/auth flow. Returns ``(ok, payload)``."""
    from jiuwenswarm.server.runtime.mcp.registry import cancel_connect

    try:
        params = params or {}
        name = str(params.get("name", "")).strip()
        if not name:
            raise ValueError("mcp name is required")
        payload = await asyncio.to_thread(cancel_connect, name)
        return True, payload
    except ValueError as exc:
        return False, {
            "type": "bad_request",
            "error": str(exc),
            "code": "MCP_BAD_REQUEST",
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] cancel_connect failed: %s", exc)
        return False, {
            "type": "internal_error",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


async def execute_wait_auth(
    services: Any, params: dict[str, Any] | None
) -> tuple[bool, dict[str, Any]]:
    """Hold-open poll for CLI OAuth completion. Returns ``(ok, payload)``."""
    from jiuwenswarm.server.runtime.mcp.registry import (
        CliConnectError,
        validate_mcp_name_path,
    )

    name = ""
    try:
        params = params or {}
        name = validate_mcp_name_path(str(params.get("name", "")))
        step_index = int(params.get("step_index", 0) or 0)
        result = await await_cli_auth(services, name, step_index)
        if result.get("type") == "auth_failed":
            return False, {
                "type": "connect_failed",
                "name": name,
                "error": str(result.get("error", "")),
                "code": "MCP_AUTH_FAILED",
            }
        return True, result
    except CliConnectError as exc:
        return False, {
            "type": "connect_failed",
            "error": str(exc),
            "code": exc.code,
            "runtime": exc.runtime,
            "install_cmd": exc.install_cmd,
            "name": name,
        }
    except ValueError as exc:
        return False, {
            "type": "bad_request",
            "error": str(exc),
            "code": "MCP_BAD_REQUEST",
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] wait_auth failed: %s", exc)
        return False, {
            "type": "internal_error",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


async def execute_disconnect(
    services: Any, params: dict[str, Any] | None
) -> tuple[bool, dict[str, Any]]:
    """Disconnect an MCP. Returns ``(ok, payload)``."""
    try:
        from jiuwenswarm.server.runtime.mcp.control import mcp_change_guard
        from jiuwenswarm.server.runtime.mcp.registry import disconnect_mcp

        params = params or {}
        name = str(params.get("name", "")).strip()
        if not name:
            raise ValueError("mcp name is required")
        async with mcp_change_guard(services.agent_manager, name):
            removed = await asyncio.to_thread(disconnect_mcp, name)
            applied = True
            error_message = ""
            try:
                # Phase-2: targeted unregister (no full reload). SSE/HTTP MCP
                # removal can raise "Attempted to exit cancel scope in a
                # different task" (openjiuwen closes the client TaskGroup from
                # the wrong task) — that propagates as CancelledError and tears
                # down this handler before it can reply. Shield + timeout so the
                # state.json change (already done above) still lands and the
                # frontend gets a response; the MCP server process is torn down
                # by the agent's next reload even if this call fails.
                await asyncio.wait_for(
                    asyncio.shield(
                        services.agent_manager.apply_mcp_change(name, "remove")
                    ),
                    timeout=15.0,
                )
            except asyncio.TimeoutError:
                applied = False
                error_message = (
                    "MCP unregister timed out (state updated; server will clear on next reload)"
                )
                logger.warning(
                    "[mcp] apply_mcp_change after disconnect timed out for '%s'", name
                )
            except asyncio.CancelledError:
                # apply_mcp_change runs inside asyncio.shield, so an inner
                # SSE cancel-scope error cannot surface here as a
                # CancelledError (shield absorbs it). The only way this
                # except fires is the *outer* request being cancelled (ws
                # disconnect) — propagate it so the request unwinds cleanly
                # instead of dragging through clear/refresh and sending a
                # response to a dead socket.
                logger.warning(
                    "[mcp] apply_mcp_change after disconnect CancelledError for '%s'",
                    name,
                )
                raise
            except Exception as reload_exc:  # noqa: BLE001
                applied = False
                error_message = str(reload_exc)
                logger.warning(
                    "[mcp] apply_mcp_change after disconnect failed: %s", reload_exc
                )
            # Clear this MCP's token env vars from the agent process so a
            # disconnected skill-only MCP's token doesn't linger.
            try:
                services.agent_manager.clear_mcp_credentials(name)
            except Exception as clear_exc:  # noqa: BLE001
                logger.warning(
                    "[mcp] clear_mcp_credentials after disconnect failed: %s",
                    clear_exc,
                )
            # disconnect uninstalled the bundled skills + unregistered the dir;
            # reload SkillUseRail so the agent stops seeing those skills.
            try:
                await services.agent_manager.refresh_skill_rails()
            except Exception as skill_exc:  # noqa: BLE001
                logger.warning(
                    "[mcp] refresh_skill_rails after disconnect failed: %s", skill_exc
                )
        payload: dict[str, Any] = {
            "type": "disconnected",
            "name": name,
            "applied": applied,
            "item": _mask_sensitive_fields(removed),
        }
        if error_message:
            payload["error"] = error_message
        return True, payload
    except KeyError as exc:
        return False, {
            "type": "disconnect_failed",
            "error": _key_error_text(exc),
            "code": "MCP_NOT_FOUND",
        }
    except ValueError as exc:
        return False, {
            "type": "bad_request",
            "error": str(exc),
            "code": "MCP_BAD_REQUEST",
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] disconnect failed: %s", exc)
        return False, {
            "type": "internal_error",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


async def execute_register_custom(
    services: Any,
    params: dict[str, Any] | None,
    *,
    request: Any | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Persist a user-defined MCP config. Returns ``(ok, payload)``."""
    from jiuwenswarm.server.runtime.mcp.registry import McpRegistryError

    name = ""
    try:
        from jiuwenswarm.server.runtime.mcp.marketplace import (
            reject_enterprise_preset_name_conflict,
        )
        from jiuwenswarm.server.runtime.mcp.registry import register_custom_mcp

        params = params or {}
        name = str(params.get("name", "")).strip()
        if not name:
            raise ValueError("mcp name is required")
        await reject_enterprise_preset_name_conflict(name, request)
        config = {k: v for k, v in params.items() if k != "name"}
        entry = await asyncio.to_thread(register_custom_mcp, name, config)
        was_connected = bool(entry.pop("was_connected", False))
        if was_connected:
            try:
                await services.agent_manager.apply_mcp_change(name, "remove")
            except Exception as reload_exc:  # noqa: BLE001
                logger.warning(
                    "[mcp] remove old instance after register_custom '%s' failed: %s",
                    name, reload_exc,
                )
        return True, {
            "type": "registered",
            "name": name,
            "item": _mask_sensitive_fields(entry),
        }
    except McpRegistryError as exc:
        return False, {
            "type": "bad_request",
            "error": str(exc),
            "code": exc.code,
            "name": name,
        }
    except ValueError as exc:
        return False, {
            "type": "bad_request",
            "error": str(exc),
            "code": "MCP_BAD_REQUEST",
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] register_custom failed: %s", exc)
        return False, {
            "type": "internal_error",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


async def execute_delete_custom(
    services: Any, params: dict[str, Any] | None
) -> tuple[bool, dict[str, Any]]:
    """Terminal teardown of a custom MCP. Returns ``(ok, payload)``."""
    try:
        from jiuwenswarm.server.runtime.mcp.registry import delete_custom_mcp

        params = params or {}
        name = str(params.get("name", "")).strip()
        if not name:
            raise ValueError("mcp name is required")
        try:
            services.agent_manager.clear_mcp_credentials(name)
        except Exception as clear_exc:  # noqa: BLE001
            logger.warning(
                "[mcp] clear_mcp_credentials before delete failed: %s", clear_exc
            )
        removed = await asyncio.to_thread(delete_custom_mcp, name)
        was_connected = bool(removed.get("was_connected", False))
        applied = True
        error_message = ""
        if was_connected:
            try:
                await asyncio.wait_for(
                    asyncio.shield(
                        services.agent_manager.apply_mcp_change(name, "remove")
                    ),
                    timeout=15.0,
                )
            except asyncio.TimeoutError:
                applied = False
                error_message = (
                    "MCP unregister timed out "
                    "(state deleted; server will clear on next reload)"
                )
                logger.warning(
                    "[mcp] apply_mcp_change after delete timed out for '%s'", name
                )
            except asyncio.CancelledError:
                logger.warning(
                    "[mcp] apply_mcp_change after delete CancelledError for '%s'", name
                )
                raise
            except Exception as reload_exc:  # noqa: BLE001
                applied = False
                error_message = str(reload_exc)
                logger.warning(
                    "[mcp] apply_mcp_change after delete failed: %s", reload_exc
                )
        try:
            await services.agent_manager.refresh_skill_rails()
        except Exception as skill_exc:  # noqa: BLE001
            logger.warning(
                "[mcp] refresh_skill_rails after delete failed: %s", skill_exc
            )
        payload: dict[str, Any] = {
            "type": "deleted",
            "name": name,
            "applied": applied,
            "item": _mask_sensitive_fields(removed),
        }
        if error_message:
            payload["error"] = error_message
        return True, payload
    except KeyError as exc:
        return False, {
            "type": "delete_failed",
            "error": _key_error_text(exc),
            "code": "MCP_NOT_FOUND",
        }
    except ValueError as exc:
        return False, {
            "type": "bad_request",
            "error": str(exc),
            "code": "MCP_BAD_REQUEST",
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] delete_custom failed: %s", exc)
        return False, {
            "type": "internal_error",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


async def execute_save_credentials(
    params: dict[str, Any] | None,
) -> tuple[bool, dict[str, Any]]:
    """Persist user-supplied tokens. Returns ``(ok, payload)``."""
    try:
        from jiuwenswarm.server.runtime.mcp.registry import save_mcp_credentials

        params = params or {}
        name = str(params.get("name", "")).strip()
        if not name:
            raise ValueError("mcp name is required")
        tokens = params.get("tokens") or {}
        if not isinstance(tokens, dict) or not tokens:
            raise ValueError("tokens (non-empty dict) is required")
        result = await asyncio.to_thread(save_mcp_credentials, name, tokens)
        return True, {
            "type": "credentials_saved",
            "name": name,
            "saved_keys": result.get("saved_keys", []),
        }
    except ValueError as exc:
        return False, {
            "type": "bad_request",
            "error": str(exc),
            "code": "MCP_BAD_REQUEST",
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("[mcp] save_credentials failed: %s", exc)
        return False, {
            "type": "internal_error",
            "error": str(exc),
            "code": "MCP_INTERNAL",
        }


__all__ = [
    "await_cli_auth",
    "execute_cancel_connect",
    "execute_connect",
    "execute_delete_custom",
    "execute_disconnect",
    "execute_register_custom",
    "execute_save_credentials",
    "execute_wait_auth",
    "finalize_cli_auth",
    "run_mcp_connect_flow",
]
