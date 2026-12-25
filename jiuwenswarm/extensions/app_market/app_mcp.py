"""App-scoped service declarations and access checks."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
from pathlib import Path
from typing import Any

import psutil

from jiuwenswarm.enterprise.edition import is_enterprise

from .app_market.models import AppInstance, AppManifest
from .app_market.storage import MarketStorage


def service_path(app: AppManifest) -> str:
    """Read only a root-relative path from the registered HTML head."""
    from .hub_install import _HtmlMeta

    if not app.work_dir:
        return ""
    try:
        root = Path(app.work_dir).resolve()
        entry = (root / (app.page_entry_path or "index.html")).resolve()
        if not entry.is_relative_to(root) or not entry.is_file():
            return ""
        parser = _HtmlMeta()
        with entry.open("rb") as source:
            parser.feed(source.read(65536).decode("utf-8", errors="replace"))
    except (OSError, RuntimeError, ValueError, AssertionError):
        return ""
    path = parser.values.get("application-mcp", "")
    if not re.fullmatch(r"/[a-zA-Z0-9._~/-]*", path) or "//" in path or set(path.split("/")) & {".", ".."}:
        return ""
    return path


def _live(instance: AppInstance) -> bool:
    return instance.state == "running" and bool(instance.pid) and psutil.pid_exists(instance.pid)


def _running_caller(
    storage: MarketStorage, owner: str, instance_id: str, tenant: str,
) -> tuple[AppInstance, AppManifest]:
    if is_enterprise() and (not owner or not tenant):
        raise PermissionError
    if not isinstance(instance_id, str) or not re.fullmatch("[a-zA-Z0-9_-]+", instance_id):
        raise PermissionError
    instance = storage.load_instance(instance_id)
    if not instance or instance.instance_id != instance_id or instance.owner_id != owner:
        raise PermissionError
    if not _live(instance):
        raise PermissionError
    app = storage.load_manifest(instance.app_id)
    if not app or app.owner_id != owner or app.app_id != instance.app_id:
        raise PermissionError
    if instance.work_dir != app.work_dir or app.access_tenant != tenant:
        raise PermissionError
    return instance, app


def caller_app(
    storage: MarketStorage, owner: str, instance_id: str, token: str, tenant: str = "",
) -> AppManifest:
    """Authenticate the running process using its market-issued instance credential."""
    instance, app = _running_caller(storage, owner, instance_id, tenant)
    if not isinstance(token, str) or not token or not token.isascii():
        raise PermissionError
    digest = hashlib.sha256(token.encode()).hexdigest()
    if not hmac.compare_digest(instance.instance_token_digest, digest):
        raise PermissionError
    return app


def _storage() -> MarketStorage:
    from jiuwenswarm.common.paths import get_app_market_dir

    return MarketStorage(str(get_app_market_dir()))


def _role_tenant() -> str:
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    return (TenantContext.current_tenant_key() or "") if is_enterprise() else ""


def bind_role(owner: str, context: dict[str, str] | None) -> list[str]:
    """Verify at creation. Only the instance reference survives in immutable role metadata."""
    if not isinstance(context, dict):
        raise ValueError("Application instance required")
    instance_id = context.get("instance_id", "")
    try:
        app = caller_app(_storage(), owner, instance_id, context.get("instance_token", ""), _role_tenant())
    except PermissionError:
        raise ValueError("Invalid application instance") from None
    return [instance_id, owner, app.app_id]


def role_defaults(owner: str, context: dict[str, str]) -> dict[str, list[str]]:
    """Only a verified application instance may inherit the user's application settings."""
    if is_enterprise():
        return {}
    binding = bind_role(owner, context)
    _, app = _running_caller(_storage(), owner, binding[0], "")
    if not app.selected_mcp:
        return {}
    return {"mcp": list(app.selected_mcp), "app_instance": binding, "inherited_mcp": [app.app_id]}


def allowed_defaults(binding: list[str]) -> set[str]:
    """Recheck the caller's current settings before using a saved selection."""
    instance, owner, app_id = binding
    _, app = _running_caller(_storage(), owner, instance, _role_tenant())
    if app.app_id != app_id:
        raise PermissionError
    return set(app.selected_mcp)


async def role_service(
    binding: list[str], service_id: str, tool: str | None = None, arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    storage = _storage()
    if not isinstance(binding, list) or len(binding) != 3:
        raise PermissionError
    instance_id, owner, app_id = binding
    _, caller = await asyncio.to_thread(_running_caller, storage, owner, instance_id, _role_tenant())
    if caller.app_id != app_id:
        raise PermissionError
    return await invoke_service(storage, caller, service_id, tool, arguments, instance_id=instance_id, role=True)


def shared_path(caller: AppManifest, provider: AppManifest) -> str:
    if provider.owner_id != caller.owner_id or provider.access_tenant != caller.access_tenant:
        return ""
    if provider.app_id == caller.app_id or provider.allow_mcp_access is not True:
        return ""
    return service_path(provider)


def discover(storage: MarketStorage, caller: AppManifest) -> list[dict[str, str]]:
    if caller.allow_app_list is not True:
        raise PermissionError
    return [
        {"service_id": f"app:{app.app_id}", "name": app.name, "description": app.description}
        for app in storage.list_apps() if shared_path(caller, app)
    ]


def service_endpoint(storage: MarketStorage, caller: AppManifest, service_id: str) -> tuple[str, str]:
    """Resolve a stable service ID to a live local instance without starting it."""
    if not isinstance(service_id, str) or not re.fullmatch(r"app:[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", service_id):
        raise PermissionError
    app_id = service_id[4:]
    provider = storage.load_manifest(app_id)
    if not provider or provider.app_id != app_id:
        raise PermissionError
    path = shared_path(caller, provider)
    if not path:
        raise PermissionError
    return _live_endpoint(storage, provider, path)


def _live_endpoint(storage: MarketStorage, provider: AppManifest, path: str) -> tuple[str, str]:
    for instance in storage.list_instances(provider.app_id):
        if instance.owner_id != provider.owner_id or instance.work_dir != provider.work_dir:
            continue
        if not _live(instance) or isinstance(instance.port, bool):
            continue
        if isinstance(instance.port, int) and 0 < instance.port <= 65535:
            return instance.instance_id, f"http://127.0.0.1:{instance.port}{path}"
    raise ConnectionError("Application is not running")


def chat_name(app_id: str) -> str:
    """Short, stable, model-safe name independent of the ephemeral port."""
    return "jwapp_" + hashlib.sha256(app_id.encode()).hexdigest()[:16]


def chat_services(name_filter: str | None = None) -> list[tuple[AppManifest, dict[str, str]]]:
    """Personal Web picker inventory. Never persist a runtime URL or start an app."""
    if is_enterprise():
        return []
    storage = _storage()
    services = []
    for app in storage.list_apps():
        if name_filter is not None and chat_name(app.app_id) != name_filter:
            continue
        # The process-wide chat picker has no caller identity. Only expose the local anonymous owner.
        if app.owner_id or app.access_tenant or app.allow_mcp_access is not True:
            continue
        path = service_path(app)
        if not path:
            continue
        try:
            instance, url = _live_endpoint(storage, app, path)
        except ConnectionError:
            continue
        name = chat_name(app.app_id)
        services.append((app, {
            "name": name, "url": url, "transport": "streamable-http",
            "server_id": f"{name}-{instance}",
        }))
    return services


def chat_entry(name: str) -> dict[str, str] | None:
    return next((entry for _, entry in chat_services(name)), None)


async def invoke_service(
    storage: MarketStorage,
    caller: AppManifest,
    service_id: str,
    tool: str | None = None,
    arguments: dict[str, Any] | None = None,
    *,
    instance_id: str,
    role: bool = False,
) -> dict[str, Any]:
    """Use an isolated SDK session so app endpoints never enter the global tool registry."""
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    from jiuwenswarm.server.runtime.mcp.apps import is_app_tool, is_role_tool

    endpoint = await asyncio.to_thread(service_endpoint, storage, caller, service_id)
    visible = is_role_tool if role else is_app_tool
    try:
        async with asyncio.timeout(60), httpx.AsyncClient(trust_env=False, timeout=30) as http:
            async with streamable_http_client(endpoint[1], http_client=http) as (reader, writer, _):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    tools = []
                    cursor = None
                    while True:
                        page = await session.list_tools(cursor=cursor)
                        tools.extend(
                            item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in page.tools
                        )
                        cursor = page.nextCursor
                        if not cursor:
                            break
                    allowed = [item for item in tools if visible(item)]
                    _, current = await asyncio.to_thread(
                        _running_caller, storage, caller.owner_id, instance_id, caller.access_tenant,
                    )
                    if current.app_id != caller.app_id or current.work_dir != caller.work_dir:
                        raise PermissionError
                    if await asyncio.to_thread(service_endpoint, storage, current, service_id) != endpoint:
                        raise PermissionError
                    if tool is None:
                        return {"tools": allowed}
                    if not any(item["name"] == tool for item in allowed):
                        raise PermissionError
                    result = await session.call_tool(tool, arguments=arguments or {})
                    data = result.model_dump(mode="json", by_alias=True, exclude_none=True)
                    return {key: data[key] for key in ("content", "structuredContent", "isError") if key in data}
    except ExceptionGroup as errors:
        # SDK task groups wrap denials raised inside the session on exit.
        denied, remaining = errors.split(PermissionError)
        if denied and remaining is None:
            raise PermissionError from errors
        raise
