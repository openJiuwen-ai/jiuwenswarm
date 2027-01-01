# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Settings binding for agent-memory Portal; no memory CRUD or model proxy."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    build_jiuwen_memory_provider,
    get_jiuwen_builtin_config,
    get_jiuwen_builtin_mode,
    is_jiuwen_builtin_memory,
    local_memory_install_id,
    memory_portal_configuration,
    memory_provider_identity,
)
from jiuwenswarm.agents.harness.common.memory.portal_registry import (
    ProviderRecord,
    ProviderRegistry,
    provider_registry,
)

from jiuwenswarm.common.memory_config import bundled_memory_enabled, external_memory_enabled, is_memory_portal_enabled
from jiuwenswarm.common.memory_portal_endpoint import PortalEndpoint, publish_portal_endpoint
from jiuwenswarm.enterprise import is_enterprise

logger = logging.getLogger(__name__)

_CONFIGURE_LOCK_WAIT_SECONDS = 1.0


def portal_enabled(config: dict[str, Any]) -> bool:
    return (
        is_memory_portal_enabled(config)
        and is_jiuwen_builtin_memory(config)
    )


class MemoryPortalService:
    """Stable selection; only providers created here are owned here.

    All operations on this service run on the AgentServer event loop. Borrowed
    providers are called on the loop that successfully initialized them.
    """

    def __init__(
        self, registry: ProviderRegistry = provider_registry,
        factory: Callable[[dict[str, Any], str], Any] | None = None,
        *, managed_open: Callable[[dict[str, Any]], Awaitable[tuple[str, str]]] | None = None,
    ) -> None:
        self._registry = registry
        self._factory = factory or build_jiuwen_memory_provider
        self._managed_open = managed_open
        self._lock = asyncio.Lock()
        self._binding: ProviderRecord | None = None
        self._owned: Any = None
        self._portal_endpoint: PortalEndpoint | None = None
        self._configuration = ""

    async def _release_owned(self) -> None:
        provider = self._owned
        self._binding = None
        endpoint = self._portal_endpoint
        self._portal_endpoint = None
        if endpoint is not None:
            try:
                await asyncio.to_thread(endpoint.remove)
            except OSError as exc:
                logger.warning(
                    "Memory Portal endpoint withdrawal failed (%s)",
                    type(exc).__name__,
                )
        if provider is not None:
            await provider.shutdown()
            self._owned = None

    async def configure(self, config: dict[str, Any]) -> None:
        if memory_portal_configuration(config) == self._configuration:
            return
        # A slow Portal open must not hold configuration saves behind initialization.
        # If admission times out, the next open reconciles the latest saved config.
        await asyncio.wait_for(self._lock.acquire(), timeout=_CONFIGURE_LOCK_WAIT_SECONDS)
        try:
            await self._configure(config)
        finally:
            self._lock.release()

    async def _configure(self, config: dict[str, Any]) -> None:
        configuration = "managed-http" if self._uses_managed_http(config) else memory_portal_configuration(config)
        if configuration != self._configuration:
            await self._release_owned()
            self._configuration = configuration

    def _uses_managed_http(self, config: dict[str, Any]) -> bool:
        if self._managed_open is None:
            return False
        if external_memory_enabled():
            return True
        mode = get_jiuwen_builtin_mode(config)
        return mode != "local" and not (
            mode == "http" and get_jiuwen_builtin_config(config).get("base_url")
        )

    async def close(self) -> None:
        async with self._lock:
            await self._release_owned()

    async def _select(self, config: dict[str, Any]) -> ProviderRecord:
        if self._binding is not None and self._registry.contains(self._binding):
            return self._binding
        await self._release_owned()
        default_agent = memory_provider_identity(config)["agent_id"]
        self._binding = self._registry.select(self._configuration, default_agent)
        if self._binding is not None:
            return self._binding
        provider = await asyncio.to_thread(self._factory, config, default_agent)
        self._owned = provider
        try:
            await provider.initialize(**memory_provider_identity(config, default_agent))
            if not provider.is_initialized:
                raise RuntimeError("memory initialization did not complete")
            self._binding = self._registry.register(provider, self._configuration, default_agent)
            return self._binding
        except BaseException:
            await self._release_owned()
            raise

    async def open(self, config: dict[str, Any]) -> dict[str, Any]:
        managed_open = self._managed_open if self._uses_managed_http(config) else None
        result: dict[str, Any] = {"mode": "http" if managed_open else get_jiuwen_builtin_mode(config)}
        try:
            async with asyncio.timeout(30):
                async with self._lock:
                    await self._configure(config)
                    if not portal_enabled(config):
                        logger.info("Memory Portal open refused: portal or builtin memory disabled")
                        return {**result, "status": "disabled", "code": "not_enabled"}
                    local_operator = (
                        get_jiuwen_builtin_mode(config) == "local" and not is_enterprise()
                        and not external_memory_enabled()
                    )
                    if self._managed_open is not None and (local_operator or managed_open is not None):
                        if not await asyncio.to_thread(bundled_memory_enabled):
                            return {**result, "status": "disabled", "code": "not_enabled"}
                    if local_operator:
                        from jiuwen_memory_entry.local.portal_agents import operator_url
                        from .memory_local_service import resolve_local_memory_home

                        agent_id = memory_provider_identity(config)["agent_id"]
                        settings = get_jiuwen_builtin_config(config)
                        if self._managed_open is not None and settings.get("managed") is True:
                            from .memory_service import bundled_memory_service

                            settings = await bundled_memory_service.prepare(config) or settings
                        install_id = local_memory_install_id(settings)
                        if not install_id:
                            logger.warning(
                                "Memory Portal open unavailable: no local memory install id configured"
                            )
                            return {**result, "status": "unavailable", "code": "portal_unavailable"}
                        home = resolve_local_memory_home(settings)
                        result["agent"] = agent_id
                        url = await asyncio.to_thread(
                            operator_url, home,
                            target_install_id=install_id,
                            agent=agent_id,
                        )
                    elif managed_open is not None:
                        result["agent"], url = await managed_open(config)
                    else:
                        record = await self._select(config)
                        result["agent"] = record.agent
                        url = await record.open_portal()
                    if not url:
                        logger.warning(
                            "Memory Portal open unavailable: resolved no portal URL for agent %s",
                            result.get("agent") or "<none>",
                        )
                        return {**result, "status": "unavailable", "code": "portal_unavailable"}
                    parsed = urlsplit(url)
                    has_credentials = bool(parsed.username or parsed.password)
                    if parsed.scheme not in ("http", "https") or not parsed.hostname or has_credentials:
                        raise ValueError("invalid portal URL")
                    if local_operator:
                        local_origin = (
                            parsed.scheme == "http"
                            and parsed.hostname in {"127.0.0.1", "localhost"}
                            and parsed.port is not None
                        )
                        if not local_origin or parsed.path != "/portal/":
                            raise ValueError("invalid local Portal URL")
                        endpoint = self._portal_endpoint
                        reusable = (
                            endpoint is not None
                            and endpoint.port == parsed.port
                            and await asyncio.to_thread(endpoint.is_current)
                        )
                        if not reusable:
                            self._portal_endpoint = await asyncio.to_thread(
                                publish_portal_endpoint, parsed.port,
                            )
                            if endpoint is not None:
                                try:
                                    await asyncio.to_thread(endpoint.remove)
                                except OSError as exc:
                                    logger.warning(
                                        "Memory Portal endpoint withdrawal failed (%s)",
                                        type(exc).__name__,
                                    )
                        query = urlencode([
                            (key, value)
                            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                            if key != "tab"
                        ])
                        url = parsed._replace(scheme="", netloc="", query=query).geturl()
                    elif managed_open is not None:
                        if parsed.path != "/portal/" or parsed.query:
                            raise ValueError("invalid managed Portal path")
                        # Only the loopback listener is proxied by the Web process.
                        if not external_memory_enabled():
                            url = parsed._replace(scheme="", netloc="").geturl()
                    return {**result, "status": "ready", "url": url}
        except (ImportError, AttributeError):
            logger.warning("Memory Portal open unavailable: memory portal dependencies missing")
            return {**result, "status": "unavailable", "code": "dependency_unavailable"}
        except TimeoutError:
            return {**result, "status": "unavailable", "code": "timeout"}
        except ValueError as exc:
            # Subsystem ValueErrors carry fixed, secret-free messages that name
            # the refused precondition (listener not running, endpoint changed,
            # malformed URLs); logging them turns silent refusals diagnosable.
            logger.warning("Memory Portal open refused (%s)", exc)
            return {**result, "status": "unavailable", "code": "portal_unavailable"}
        except Exception as exc:
            # URLs, launch tokens and model/service keys must not enter logs or errors.
            logger.warning("Memory Portal request failed (%s)", type(exc).__name__)
            return {**result, "status": "unavailable", "code": "portal_unavailable"}


_services: dict[str, MemoryPortalService] = {}


def get_memory_portal_service() -> MemoryPortalService:
    from jiuwenswarm.common.paths import get_user_workspace_dir
    from jiuwenswarm.server.runtime.managed_memory_http import open_bundled_memory_portal

    home = str(get_user_workspace_dir())
    if home not in _services:
        _services[home] = MemoryPortalService(managed_open=None if is_enterprise() else open_bundled_memory_portal)
    return _services[home]


async def close_memory_portal_services() -> None:
    services = list(_services.items())
    results = await asyncio.gather(
        *(service.close() for _, service in services), return_exceptions=True,
    )
    for (home, service), result in zip(services, results):
        if isinstance(result, BaseException):
            logger.warning("Memory Portal close failed (%s)", type(result).__name__)
        elif _services.get(home) is service:
            _services.pop(home)
