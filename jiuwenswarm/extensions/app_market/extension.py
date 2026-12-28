"""App Market extension — register as ApplicationPluginExtension."""
from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from contextlib import aclosing
from functools import partial
from pathlib import Path
from typing import Any

from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions.sdk import (
    ApplicationPluginExtension,
    ApplicationPluginServices,
)
from jiuwenswarm.common.paths import get_app_market_dir

from jiuwenswarm.extensions.app_market.manager import (
    AppMarketError,
    AppMarketManager,
    RunConsentRequired,
)
from jiuwenswarm.extensions.app_market.editor_sessions import CoreRequest, EditorSessionError

logger = logging.getLogger(__name__)


def _invalid_app_id(app_id: Any) -> bool:
    """app_id 必须是非空且不含路径分隔符的单段标识。"""
    if not isinstance(app_id, str) or not app_id:
        return True
    return "/" in app_id or "\\" in app_id or app_id in {".", ".."}


def _register_market_http_routes() -> None:
    """Contribute the market flow before Gateway builds its authenticated REST router."""
    from agent_gateway.channel_manager.web.http_routes import mapped

    # The pinned Gateway reads this table at listener startup, after plugin binding.
    # Do not register another handler or derive the owner from a request body.
    actions = (
        "list",
        "instances",
        "mcp_tools",
        "mcp_call",
        "discover",
        "set_access",
        "market_list",
        "market_detail",
        "install_dir_default",
        "pack",
        "install",
        "install_status",
        "check_env",
        "install_cancel",
    )
    existing = {route.rpc_method for route in mapped.MAPPED_ROUTES}
    additions = tuple(
        mapped.WebHttpMappedRoute(
            "POST", f"/app-market/{action.replace('_', '-')}", f"app_market.{action}",
            "app-market", f"App Market {action}", accept_body=True,
        )
        for action in actions if f"app_market.{action}" not in existing
    )
    if additions:
        routes = mapped.MAPPED_ROUTES + additions
        mapped.validate_mapped_routes(routes)
        mapped.MAPPED_ROUTES = routes


class AppMarketPlugin(ApplicationPluginExtension):
    plugin_id = "app_market"

    def is_enabled(self) -> bool:
        return True

    def _market_data_dir(self) -> Path:
        """Resolve the data root at use time, like the other workspace paths."""
        data_dir = getattr(self, "_data_dir", None)
        if data_dir is None:
            data_dir = get_app_market_dir()
        self._data_dir = data_dir
        data_dir.mkdir(parents=True, exist_ok=True)
        return data_dir

    async def initialize(self, config: Any) -> None:
        del config
        self._market_data_dir()
        self._manager: AppMarketManager | None = None

    async def shutdown(self) -> None:
        if self._manager is not None:
            await self._manager.shutdown()

    def bind_web_channel(
        self,
        channel: Any,
        services: ApplicationPluginServices,
    ) -> None:
        self._manager = AppMarketManager(str(self._market_data_dir()), getattr(channel, "is_session_busy", None))
        self._manager.configure_gateway(
            gateway_port=os.environ.get("GATEWAY_PORT", "19001"),
            web_port=channel.config.port,
            # Resolve the same configuration defaults as GatewayServerConfig.
            # Applications still receive an explicit address from the market.
            gateway_host=os.environ.get("GATEWAY_HOST", "127.0.0.1"),
            app_host=channel.config.host,
        )

        def owner(ws):
            from agent_gateway.channel_manager.web.web_connect import WebChannel
            return WebChannel.connection_user_id(ws) or ""

        def access_tenant(ws) -> str:
            from agent_gateway.common.tenant_key import build_tenant_key
            from jiuwenswarm.enterprise.edition import is_enterprise

            if not is_enterprise():
                return ""
            routing = getattr(ws, "_web_routing", None) or {}
            return build_tenant_key(routing.get("group_id"), routing.get("bot_id"), owner(ws))

        def routed_request(user_id: str, label: str) -> CoreRequest:
            from agent_gateway.common.request_method import parse_request_method
            from agent_gateway.routing.e2a_proxy import fetch_agent_unary

            async def request(method: ReqMethod, payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
                gateway_method = parse_request_method(method.value)
                if gateway_method is None:
                    return False, {"code": "METHOD_NOT_FOUND", "error": f"Unknown Gateway method: {method.value}"}
                if method == ReqMethod.CHAT_SEND:
                    from agent_gateway.southbound.client import is_failed_agent_chunk
                    from e2a.gateway_normalize import e2a_from_agent_fields

                    envelope = e2a_from_agent_fields(
                        request_id=uuid.uuid4().hex, channel_id=channel.channel_id,
                        session_id=payload["session_id"], req_method=gateway_method, params=payload,
                        is_stream=True, timestamp=time.time(), user_id=user_id or None,
                    )
                    final = None
                    completed = False
                    async with aclosing(services.agent_client.send_request_stream(envelope)) as stream:
                        async for chunk in stream:
                            data = chunk.payload or {}
                            event = data.get("event_type")
                            if event in {"chat.ask_user_question", "chat.ask_user", "chat.interrupt"}:
                                if data.get("source") == "permission_interrupt":
                                    return False, {"code": "instruction_approval_required"}
                                return False, {"code": "instruction_interrupted"}
                            if is_failed_agent_chunk(chunk) or event in {"chat.error", "chat.cancelled"}:
                                return False, {}
                            if event == "chat.final":
                                final = data
                            if chunk.is_complete:
                                if data.get("completion_state", "completed") != "completed":
                                    return False, {}
                                completed = final is not None
                    return (True, final) if completed and final is not None else (False, {})
                return await fetch_agent_unary(
                    agent_client=services.agent_client,
                    req_method=gateway_method,
                    params=payload,
                    session_id=payload.get("session_id") if method == ReqMethod.CHAT_CANCEL else None,
                    user_id=user_id or None,
                    channel_id=channel.channel_id,
                    label=label,
                    timeout_seconds=60,
                )

            return request

        async def handle_publish(ws, req_id, params, session_id):  # noqa: ANN001
            if not isinstance(params, dict):
                params = {}
            entry_path = params.get("entry_path")
            source_session = params.get("source_session") or session_id
            if not isinstance(entry_path, str) or not entry_path.strip():
                await channel.send_response(
                    ws, req_id, ok=False, error="entry_path is required", code="BAD_REQUEST"
                )
                return
            if not isinstance(source_session, str) or not source_session.strip():
                await channel.send_response(
                    ws, req_id, ok=False, error="source_session is required", code="BAD_REQUEST"
                )
                return
            version = params.get("version")
            if version is not None and not isinstance(version, str):
                await channel.send_response(
                    ws, req_id, ok=False, error="version must be a string", code="BAD_REQUEST"
                )
                return
            try:
                result = await self._manager.publish_app(entry_path, source_session, owner(ws), version)
            except (ValueError, OSError) as exc:
                await channel.send_response(
                    ws, req_id, ok=False, error=str(exc), code="PUBLISH_FAILED"
                )
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_list(ws, req_id, params, session_id):  # noqa: ANN001
            del session_id
            result = self._manager.list_apps(owner(ws))
            from jiuwenswarm.enterprise.edition import is_enterprise
            if not is_enterprise() and (params or {}).get("include_mcp") is not False:
                from jiuwenswarm.runtime.mcp_references import McpReferenceInventoryError, selectable_mcp_names
                try:
                    result["mcp_names"] = await asyncio.to_thread(selectable_mcp_names)
                except McpReferenceInventoryError:
                    logger.warning("Unable to load MCP inventory")
                    result["mcp_names"] = []
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_editor_app(ws, req_id, params, session_id):
            del session_id
            editor_session_id = params.get("editor_session_id") if isinstance(params, dict) else None
            if not isinstance(editor_session_id, str) or not editor_session_id.strip():
                await channel.send_response(
                    ws, req_id, ok=False, error="editor_session_id is required", code="BAD_REQUEST",
                )
                return
            app = self._manager.get_editor_app(editor_session_id.strip(), owner(ws))
            await channel.send_response(ws, req_id, ok=True, payload={"app": app})

        async def handle_instances(ws, req_id, params, session_id):  # noqa: ANN001
            del params, session_id
            result = self._manager.list_instances(owner(ws))
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_resources(ws, req_id, params, session_id):
            del params, session_id
            result = await self._manager.resources(owner(ws))
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def send_market_error(ws, req_id, exc: Exception) -> None:  # noqa: ANN001
            payload = (
                {"artifact_sha256": exc.artifact_sha256}
                if isinstance(exc, RunConsentRequired)
                else None
            )
            if getattr(exc, "detail_key", None):
                payload = {"detail_key": exc.detail_key}
            code = getattr(exc, "code", "APP_MARKET_FAILED")
            await channel.send_response(
                ws, req_id, ok=False, error=str(exc), code=code, payload=payload
            )

        async def handle_discover(ws, req_id, params, session_id):
            from .app_mcp import caller_app, discover

            params = params if isinstance(params, dict) else {}
            storage = self._manager.storage
            try:
                caller = caller_app(
                    storage, owner(ws), params.get("instance_id"), params.get("instance_token"), access_tenant(ws),
                )
                services = await asyncio.to_thread(discover, storage, caller)
            except PermissionError:
                await channel.send_response(ws, req_id, ok=False, code="PERMISSION_DENIED", error="Access denied")
                return
            await channel.send_response(ws, req_id, ok=True, payload={"services": services})

        async def handle_mcp(ws, req_id, params, session_id, *, call: bool):
            from .app_mcp import caller_app, invoke_service

            params = params if isinstance(params, dict) else {}
            storage = self._manager.storage
            tool = params.get("tool") if call else None
            arguments = params.get("arguments", {})
            valid_tool = isinstance(tool, str) and bool(tool.strip())
            if call and (not valid_tool or not isinstance(arguments, dict)):
                await channel.send_response(ws, req_id, ok=False, code="BAD_REQUEST", error="Invalid tool request")
                return
            try:
                caller = caller_app(
                    storage, owner(ws), params.get("instance_id"), params.get("instance_token"), access_tenant(ws),
                )
                result = await invoke_service(
                    storage, caller, params.get("service_id"), tool, arguments, instance_id=params["instance_id"],
                )
            except PermissionError:
                await channel.send_response(ws, req_id, ok=False, code="PERMISSION_DENIED", error="Access denied")
                return
            except Exception:
                await channel.send_response(ws, req_id, ok=False, code="MCP_UNAVAILABLE", error="Service unavailable")
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_access(ws, req_id, params, session_id):
            params = params if isinstance(params, dict) else {}
            if _invalid_app_id(params.get("app_id")):
                await channel.send_response(ws, req_id, ok=False, code="BAD_REQUEST", error="Invalid app")
                return
            try:
                result = await self._manager.set_app_access(
                    params["app_id"], owner(ws), params.get("key"),
                    params.get("selected_mcp") if params.get("key") == "selected_mcp" else params.get("enabled"),
                    access_tenant(ws),
                )
            except (AppMarketError, OSError) as exc:
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_pin(ws, req_id, params, session_id):  # noqa: ANN001
            del session_id
            params = params if isinstance(params, dict) else {}
            app_id = params.get("app_id")
            if _invalid_app_id(app_id):
                await channel.send_response(ws, req_id, ok=False, error="app_id is required", code="BAD_REQUEST")
                return
            pinned = params.get("pinned")
            if not isinstance(pinned, bool):
                await channel.send_response(ws, req_id, ok=False, error="pinned must be boolean", code="BAD_REQUEST")
                return
            try:
                result = self._manager.set_app_pinned(app_id, owner(ws), pinned)
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_ai_roles(ws, req_id, params, session_id):
            del session_id
            app_id = params.get("app_id") if isinstance(params, dict) else None
            if _invalid_app_id(app_id):
                await channel.send_response(ws, req_id, ok=False, error="app_id is required", code="BAD_REQUEST")
                return
            try:
                groups = await self._manager.get_ai_role_groups(app_id, owner(ws))
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=True, payload={"session_groups": groups})

        async def handle_start(ws, req_id, params, session_id):  # noqa: ANN001
            del session_id
            params = params if isinstance(params, dict) else {}
            app_id = params.get("app_id", "")
            if _invalid_app_id(app_id):
                await channel.send_response(
                    ws, req_id, ok=False, error="app_id is required", code="BAD_REQUEST"
                )
                return
            run_consent = params.get("run_consent")
            owner_id = owner(ws)
            try:
                result = await self._manager.start_app(
                    app_id,
                    owner_id,
                    run_consent if isinstance(run_consent, dict) else None,
                    project_request=routed_request(owner_id, "app_market.start"),
                    access_tenant=access_tenant(ws),
                )
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            if result is None:
                await channel.send_response(
                    ws, req_id, ok=False, error=self._manager.start_error(app_id), code="START_FAILED"
                )
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_stop(ws, req_id, params, session_id):  # noqa: ANN001
            del session_id
            instance_id = params.get("instance_id", "") if isinstance(params, dict) else ""
            if not instance_id:
                await channel.send_response(
                    ws, req_id, ok=False, error="instance_id is required", code="BAD_REQUEST"
                )
                return
            try:
                ok = await self._manager.stop_app(instance_id, owner(ws))
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=ok, payload={"stopped": ok})

        async def handle_delete(ws, req_id, params, session_id):  # noqa: ANN001
            del session_id
            params = params if isinstance(params, dict) else {}
            app_id = params.get("app_id", "")
            if _invalid_app_id(app_id):
                await channel.send_response(
                    ws, req_id, ok=False, error="app_id is required", code="BAD_REQUEST"
                )
                return
            try:
                confirm_work_dir = params.get("confirm_work_dir")
                result = await self._manager.delete_app(
                    app_id,
                    owner(ws),
                    remove_files=params.get("remove_files") is True,
                    confirm_work_dir=confirm_work_dir if isinstance(confirm_work_dir, str) else "",
                    project_request=routed_request(owner(ws), "app_market.delete"),
                )
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=bool(result.get("deleted")), payload=result)

        async def handle_market_list(ws, req_id, params, session_id):  # noqa: ANN001
            del session_id
            params = params if isinstance(params, dict) else {}
            try:
                result = await self._manager.market_list(
                    query=str(params.get("query") or ""),
                    page=int(params.get("page") or 1),
                    page_size=int(params.get("page_size") or 20),
                    owner_id=owner(ws),
                )
            except Exception as exc:  # noqa: BLE001 - upstream errors stay user-facing
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_market_detail(ws, req_id, params, session_id):  # noqa: ANN001
            del session_id
            params = params if isinstance(params, dict) else {}
            asset_id = params.get("asset_id")
            if not isinstance(asset_id, str) or not asset_id.strip():
                await channel.send_response(
                    ws, req_id, ok=False, error="asset_id is required", code="BAD_REQUEST"
                )
                return
            try:
                result = await self._manager.market_detail(
                    asset_id=asset_id.strip(),
                    version=str(params.get("version") or ""),
                    owner_id=owner(ws),
                )
            except Exception as exc:  # noqa: BLE001 - upstream errors stay user-facing
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_install_dir_default(ws, req_id, params, session_id):  # noqa: ANN001
            del params, session_id
            result = await self._manager.install_dir_default()
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_install(ws, req_id, params, session_id):  # noqa: ANN001
            del session_id
            params = params if isinstance(params, dict) else {}
            asset_id = params.get("asset_id")
            if not isinstance(asset_id, str) or not asset_id.strip():
                await channel.send_response(
                    ws, req_id, ok=False, error="asset_id is required", code="BAD_REQUEST"
                )
                return
            owner_id = owner(ws)
            try:
                result = await self._manager.start_install(
                    asset_id=asset_id.strip(),
                    version=str(params.get("version") or ""),
                    install_dir=str(params.get("install_dir") or ""),
                    owner_id=owner_id,
                    expected_sha256=str(params.get("expected_sha256") or ""),
                    project_request=routed_request(owner_id, "app_market.install"),
                )
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_pack(ws, req_id, params, session_id):
            params = params if isinstance(params, dict) else {}
            user = owner(ws)
            if _invalid_app_id(params.get("app_id")):
                await channel.send_response(ws, req_id, ok=False, code="BAD_REQUEST", error="Invalid app")
                return
            try:
                result = self._manager.start_pack(
                    params["app_id"], user, params.get("digest"), routed_request(user, "app_market.pack"),
                )
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_install_status(ws, req_id, params, session_id):  # noqa: ANN001
            del session_id
            params = params if isinstance(params, dict) else {}
            try:
                result = self._manager.install_status(
                    str(params.get("job_id") or ""), owner(ws)
                )
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_check_env(ws, req_id, params, session_id):
            params = params if isinstance(params, dict) else {}
            app_id = params.get("app_id")
            if _invalid_app_id(app_id):
                await channel.send_response(ws, req_id, ok=False, error="app_id is required", code="BAD_REQUEST")
                return
            owner_id = owner(ws)
            options = {key: params[key] for key in ("title", "model_name", "model_selection") if key in params}
            try:
                result = await self._manager.check_env(
                    app_id, owner_id, routed_request(owner_id, "app_market.check_env"), options, access_tenant(ws),
                )
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            except OSError:
                await send_market_error(ws, req_id, AppMarketError("app_env_check_failed", "Cannot open session"))
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_install_cancel(ws, req_id, params, session_id):  # noqa: ANN001
            del session_id
            params = params if isinstance(params, dict) else {}
            try:
                result = self._manager.cancel_install(
                    str(params.get("job_id") or ""), owner(ws)
                )
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_update(ws, req_id, params, session_id):  # noqa: ANN001
            del session_id
            params = params if isinstance(params, dict) else {}
            app_id = params.get("app_id")
            if not isinstance(app_id, str) or not app_id.strip():
                await channel.send_response(
                    ws, req_id, ok=False, error="app_id is required", code="BAD_REQUEST"
                )
                return
            try:
                result = await self._manager.start_update(
                    app_id=app_id.strip(),
                    owner_id=owner(ws),
                    version=str(params.get("version") or ""),
                    expected_sha256=str(params.get("expected_sha256") or ""),
                    editor_is_busy=getattr(channel, "is_session_busy", None),
                )
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_uninstall(ws, req_id, params, session_id):  # noqa: ANN001
            del session_id
            params = params if isinstance(params, dict) else {}
            app_id = params.get("app_id")
            if not isinstance(app_id, str) or not app_id.strip():
                await channel.send_response(
                    ws, req_id, ok=False, error="app_id is required", code="BAD_REQUEST"
                )
                return
            try:
                result = await self._manager.uninstall_app(
                    app_id.strip(),
                    owner(ws),
                    params.get("remove_files") is True,
                    project_request=routed_request(owner(ws), "app_market.uninstall"),
                )
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_convert_to_local(ws, req_id, params, session_id):
            del session_id
            app_id = params.get("app_id") if isinstance(params, dict) else None
            if _invalid_app_id(app_id):
                await channel.send_response(ws, req_id, ok=False, error="app_id is required", code="BAD_REQUEST")
                return

            try:
                result = await self._manager.convert_to_local(
                    app_id,
                    owner(ws),
                    project_request=routed_request(owner(ws), "app_market.convert_to_local"),
                )
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        async def handle_edit_session(ws, req_id, params, session_id):
            del session_id
            params = params if isinstance(params, dict) else {}
            app_id = params.get("app_id")
            if _invalid_app_id(app_id):
                await channel.send_response(ws, req_id, ok=False, error="app_id is required", code="BAD_REQUEST")
                return

            options = {
                key: params[key]
                for key in ("title", "model_name", "model_selection", "edit_token")
                if key in params
            }
            owner_id = owner(ws)
            request = routed_request(owner_id, "app_market.edit_session")
            try:
                result = await self._manager.edit_session(app_id, owner_id, request, options)
            except AppMarketError as exc:
                await send_market_error(ws, req_id, exc)
                return
            except EditorSessionError as exc:
                await channel.send_response(ws, req_id, ok=False, error=str(exc), code=exc.code)
                return
            except OSError:
                logger.exception("Failed to persist application editor session")
                await channel.send_response(
                    ws, req_id, ok=False, error="Cannot save editor session", code="EDIT_SESSION_FAILED"
                )
                return
            await channel.send_response(ws, req_id, ok=True, payload=result)

        _register_market_http_routes()
        channel.register_method("app_market.edit_session", handle_edit_session)
        channel.register_method("app_market.editor_app", handle_editor_app)
        channel.register_method("app_market.convert_to_local", handle_convert_to_local)
        channel.register_method("app_market.publish", handle_publish)
        channel.register_method("app_market.list", handle_list)
        channel.register_method("app_market.ai_roles", handle_ai_roles)
        channel.register_method("app_market.mcp_tools", partial(handle_mcp, call=False))
        channel.register_method("app_market.mcp_call", partial(handle_mcp, call=True))
        channel.register_method("app_market.discover", handle_discover)
        channel.register_method("app_market.set_access", handle_access)
        channel.register_method("app_market.pin", handle_pin)
        channel.register_method("app_market.instances", handle_instances)
        channel.register_method("app_market.resources", handle_resources)
        channel.register_method("app_market.start", handle_start)
        channel.register_method("app_market.stop", handle_stop)
        channel.register_method("app_market.delete", handle_delete)
        channel.register_method("app_market.market_list", handle_market_list)
        channel.register_method("app_market.market_detail", handle_market_detail)
        channel.register_method("app_market.install_dir_default", handle_install_dir_default)
        channel.register_method("app_market.pack", handle_pack)
        channel.register_method("app_market.install", handle_install)
        channel.register_method("app_market.install_status", handle_install_status)
        channel.register_method("app_market.check_env", handle_check_env)
        channel.register_method("app_market.install_cancel", handle_install_cancel)
        channel.register_method("app_market.update", handle_update)
        channel.register_method("app_market.uninstall", handle_uninstall)


async def register_extensions(registry):
    plugin = AppMarketPlugin()
    registry.register_application_plugin(plugin)
    return [plugin]
