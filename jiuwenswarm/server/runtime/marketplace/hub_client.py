# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Generic asynchronous client for Agentic Hub compatible APIs."""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote, urljoin, urlparse

import httpx

from jiuwenswarm.server.runtime.marketplace.hub_models import (
    HubArtifact,
    HubCatalogItem,
    HubPage,
    HubPayloadError,
    HubVersionDetail,
)
from jiuwenswarm.server.runtime.marketplace.hub_asset_port import (
    HubAssetDetail,
    HubAssetPort,
    HubAssetQuery,
    HubAssetSummary,
    HubDownloadRequest,
    HubResolvedDownload,
    HubSearchRequest,
    HubSearchPage,
)
from jiuwenswarm.server.runtime.marketplace.hub_asset_type_adapter import (
    HubAssetTypeConflictError,
    get_hub_asset_type_contract,
    resolve_hub_asset_kind,
)
from jiuwenswarm.server.runtime.marketplace.hub_session_auth import (
    HubSessionAuthError,
    ensure_hub_session_token,
    invalidate_hub_session_token,
    is_hub_session_token,
)

if TYPE_CHECKING:
    from jiuwenswarm.server.runtime.marketplace.asset_publish_models import PublishResult
    from jiuwenswarm.server.runtime.marketplace.hub_publish_client import (
        PublishAuth,
        PublishRequest,
    )
    from jiuwenswarm.server.runtime.marketplace.hub_publish_port import HubPublishPort


DEFAULT_HUB_BASE_URL = "https://agentichub.openjiuwen.com"
_DEFAULT_HUB_TIMEOUT = 60.0
_TRUE_VALUES = {"1", "true", "yes", "on", "enabled"}


def _allow_insecure_http() -> bool:
    return (
        os.getenv("TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP", "").strip().lower()
        in _TRUE_VALUES
    )


class HubProtocolError(RuntimeError):
    """Raised for malformed or inconsistent Hub responses."""


class HubNotFoundError(HubProtocolError):
    """Raised when an exact Hub asset cannot be found."""


class HubTransport(Protocol):
    async def get_data(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        ...


_SHARED_HTTP_CLIENTS: dict[
    tuple[str, float, bool, asyncio.AbstractEventLoop], httpx.AsyncClient
] = {}
_MAX_SHARED_CLIENTS = 8


class HttpHubTransport:
    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout: float | None = None,
        token: str | None = None,
        system_token: str | None = None,
        verify: bool = True,
        oauth_provider: str | None = None,
    ) -> None:
        configured = (
            base_url or os.getenv("TEAM_SKILLS_HUB_BASE_URL") or DEFAULT_HUB_BASE_URL
        )
        self.base_url = configured.strip().rstrip("/")
        parsed = urlparse(self.base_url)
        host = (parsed.hostname or "").lower()
        if not host or parsed.scheme not in {"http", "https"}:
            raise ValueError("Hub base_url must be an absolute HTTP(S) URL")
        if (
            parsed.scheme == "http"
            and host not in {"localhost", "127.0.0.1", "::1"}
            and not _allow_insecure_http()
        ):
            raise ValueError("Hub base_url must use HTTPS outside loopback development")
        self.timeout = timeout or float(
            os.getenv("TEAM_SKILLS_HUB_TIMEOUT", _DEFAULT_HUB_TIMEOUT)
        )
        self.token = (token or "").strip()
        self._raw_user_token = self.token
        self.system_token = (system_token or "").strip()
        self.oauth_provider = (oauth_provider or "").strip() or None
        self._session_ready = False
        self._session_retried = False
        # Default True keeps existing callers (Skill plaza / MCP / publish) unchanged.
        # Connector SPI may pass SourceConfig.verify_ssl explicitly.
        self.verify = bool(verify)

    def _headers(self) -> dict[str, str] | None:
        if self.system_token:
            return {"X-System-Token": self.system_token}
        if self.token:
            return {"Authorization": f"Bearer {self.token}"}
        return None

    def _client_key(
        self, loop: asyncio.AbstractEventLoop
    ) -> tuple[str, float, bool, asyncio.AbstractEventLoop]:
        return (self.base_url, self.timeout, self.verify, loop)

    async def aclose(self) -> None:
        key = self._client_key(asyncio.get_running_loop())
        client = _SHARED_HTTP_CLIENTS.pop(key, None)
        if client is not None and not client.is_closed:
            await client.aclose()

    def _http_client(self) -> httpx.AsyncClient:
        """Reuse one client per endpoint and event loop so TLS stays warm.

        A fresh client costs a full handshake (hundreds of milliseconds here), and asset
        pages issue several Hub calls in a row. The loop object itself is the key so a
        recycled ``id()`` can never hit a client bound to a closed loop.
        """
        loop = asyncio.get_running_loop()
        key = self._client_key(loop)
        client = _SHARED_HTTP_CLIENTS.get(key)
        if client is not None and not client.is_closed and not loop.is_closed():
            return client
        client = httpx.AsyncClient(
            timeout=self.timeout,
            follow_redirects=False,
            verify=self.verify,
        )
        _SHARED_HTTP_CLIENTS[key] = client
        while len(_SHARED_HTTP_CLIENTS) > _MAX_SHARED_CLIENTS:
            old_key = next(iter(_SHARED_HTTP_CLIENTS))
            old_client = _SHARED_HTTP_CLIENTS.pop(old_key)
            if not old_client.is_closed:
                asyncio.get_running_loop().create_task(old_client.aclose())
        return client

    async def _ensure_session_token(self) -> None:
        if self._session_ready or self.system_token or not self.token:
            self._session_ready = True
            return
        try:
            self.token = await ensure_hub_session_token(
                self.base_url,
                self._raw_user_token,
                provider=self.oauth_provider,
                timeout=self.timeout,
                verify=self.verify,
            )
        except HubSessionAuthError as exc:
            error = HubProtocolError("Agentic Hub 登录凭证无效，请重新登录")
            error.status_code = exc.status_code or 401
            raise error from exc
        self._session_ready = True

    def _can_retry_session(self) -> bool:
        if self._session_retried or self.system_token or not self._raw_user_token:
            return False
        return not is_hub_session_token(self._raw_user_token)

    def _reset_session_for_retry(self) -> None:
        invalidate_hub_session_token(
            self.base_url,
            self._raw_user_token,
            provider=self.oauth_provider,
        )
        self.token = self._raw_user_token
        self._session_ready = False
        self._session_retried = True

    async def get_data(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        relative = path if path.startswith("/") else f"/{path}"
        await self._ensure_session_token()
        try:
            response = await self._http_client().get(
                f"{self.base_url}{relative}",
                params=params,
                headers=self._headers(),
            )
        except httpx.TimeoutException as exc:
            raise HubProtocolError("Hub 响应超时，请稍后重试") from exc
        except Exception as exc:
            raise HubProtocolError(f"无法连接 Agentic Hub（{type(exc).__name__}），请检查网络后重试") from exc
        if response.status_code == 404:
            raise HubNotFoundError("SkillHub 资源不存在")
        if response.status_code == 401 and self._can_retry_session():
            self._reset_session_for_retry()
            return await self.get_data(path, params=params)
        if not response.is_success:
            error = HubProtocolError(f"Agentic Hub API 错误 HTTP {response.status_code}")
            error.status_code = response.status_code
            error.retry_after = response.headers.get("Retry-After")
            raise error
        try:
            payload = response.json()
        except Exception as exc:
            raise HubProtocolError("Agentic Hub API 响应不是合法 JSON") from exc
        if not isinstance(payload, dict):
            raise HubProtocolError("Agentic Hub API 响应格式错误")
        try:
            code = int(payload.get("code", 200))
        except (TypeError, ValueError) as exc:
            raise HubProtocolError("Agentic Hub API 响应 code 格式错误") from exc
        if code != 200:
            raise HubProtocolError("Agentic Hub API 返回失败")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise HubProtocolError("Agentic Hub API 响应 data 格式错误")
        return data


class HubClient(HubAssetPort):
    def __init__(
        self,
        *,
        transport: HubTransport | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        token: str | None = None,
        system_token: str | None = None,
        publisher: HubPublishPort | None = None,
        verify: bool = True,
    ) -> None:
        self._publisher = publisher
        self.transport = transport or HttpHubTransport(
            base_url=base_url,
            timeout=timeout,
            token=token,
            system_token=system_token,
            verify=verify,
        )
        configured_base_url = (
            base_url
            or getattr(self.transport, "base_url", None)
            or os.getenv("TEAM_SKILLS_HUB_BASE_URL")
            or DEFAULT_HUB_BASE_URL
        )
        self.base_url = str(configured_base_url).strip().rstrip("/")

    async def publish(self, request: PublishRequest, *, auth: PublishAuth) -> PublishResult:
        """Publishing always uses caller credentials, never the read client's system token."""
        if self._publisher is None:
            from jiuwenswarm.server.runtime.marketplace.hub_publish_client import (
                HubPublishClient,
            )

            self._publisher = HubPublishClient(base_url=self.base_url)
        return await self._publisher.publish(request, auth=auth)

    def _normalize_icon_uri(self, icon_uri: str) -> str:
        icon = str(icon_uri or "").strip()
        if not icon:
            return ""
        parsed = urlparse(icon)
        if parsed.scheme or parsed.netloc:
            return icon
        return urljoin(f"{self.base_url}/", icon)

    async def list_plugins(
        self,
        plugin_type: str,
        *,
        page: int = 1,
        page_size: int = 100,
        search_keyword: str = "",
        category_id: str = "",
        order_by: str = "",
        desc: bool = True,
    ) -> HubPage:
        normalized_type = str(plugin_type or "").strip()
        if not normalized_type:
            raise ValueError("plugin_type is required")
        params: dict[str, Any] = {
            "plugin_type": normalized_type,
            "page": max(1, int(page)),
            "page_size": max(1, min(int(page_size), 100)),
        }
        normalized_query = str(search_keyword or "").strip()
        if normalized_query:
            params["search_keyword"] = normalized_query
        normalized_category = str(category_id or "").strip()
        if normalized_category:
            params["category_id"] = normalized_category
        normalized_order = str(order_by or "").strip()
        if normalized_order:
            params["order_by"] = normalized_order
            params["desc"] = "true" if desc else "false"
        payload = await self.transport.get_data("/api/v1/plugins", params=params)
        try:
            return HubPage.from_payload(payload)
        except (HubPayloadError, TypeError, ValueError) as exc:
            raise HubProtocolError(str(exc)) from exc

    async def get_plugin(
        self, asset_id: str, *, plugin_type: str = ""
    ) -> HubCatalogItem:
        wanted = str(asset_id or "").strip()
        if not wanted:
            raise ValueError("asset_id is required")
        params: dict[str, Any] = {
            "asset_id": wanted,
            "page": 1,
            "page_size": 100,
        }
        normalized_type = str(plugin_type or "").strip()
        if normalized_type:
            params["plugin_type"] = normalized_type
        payload = await self.transport.get_data(
            "/api/v1/plugins",
            params=params,
        )
        try:
            page = HubPage.from_payload(payload)
        except (HubPayloadError, TypeError, ValueError) as exc:
            raise HubProtocolError(str(exc)) from exc
        for item in page.items:
            if item.asset_id == wanted:
                return item
        raise HubNotFoundError(f"SkillHub asset not found: {wanted}")

    async def get_version(self, asset_id: str, version: str) -> HubVersionDetail:
        wanted = str(asset_id or "").strip()
        wanted_version = str(version or "").strip()
        if not wanted or not wanted_version:
            raise ValueError("asset_id and version are required")
        payload = await self.transport.get_data(
            f"/api/v1/plugins/{quote(wanted, safe='')}/versions/"
            f"{quote(wanted_version, safe='')}"
        )
        try:
            detail = HubVersionDetail.from_payload(payload)
        except (HubPayloadError, TypeError, ValueError) as exc:
            raise HubProtocolError(str(exc)) from exc
        if detail.asset_id != wanted or detail.version != wanted_version:
            raise HubProtocolError("Hub version identity mismatch")
        return detail

    async def read_public_readme(self, asset_id: str, version: str) -> str:
        """Return the package README text, or an empty string.

        Detail pages fall back to this when the Hub metadata has no description, which
        happens for packages imported from outside the app. Uses the version files
        endpoint so the archive is never downloaded; any failure keeps the page usable.
        """
        wanted = str(asset_id or "").strip()
        wanted_version = str(version or "").strip()
        if not wanted or not wanted_version:
            return ""
        files_path = (
            f"/api/v1/plugins/{quote(wanted, safe='')}/versions/"
            f"{quote(wanted_version, safe='')}/files"
        )
        try:
            listing = await self.transport.get_data(files_path)
            entries = listing.get("files")
            if not isinstance(entries, list):
                return ""
            # Prefer the package-root README; nested ones (docs/README.md, skills/x/README.md)
            # describe a sub-asset and must not stand in for the package description.
            readmes: list[str] = []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                path = entry.get("path")
                if isinstance(path, str) and path.rsplit("/", 1)[-1].lower() == "readme.md":
                    readmes.append(path)
            readmes.sort(key=lambda item: (item.count("/"), len(item)))
            target = readmes[0] if readmes else None
            if not target:
                return ""
            payload = await self.transport.get_data(files_path, params={"with_content": target})
        except (HubProtocolError, HubNotFoundError, ValueError, TypeError):
            return ""
        content = payload.get("content") if isinstance(payload, dict) else None
        return content[:20000] if isinstance(content, str) else ""

    async def list_version_files(
        self, asset_id: str, version: str, *, with_content: str | None = None
    ) -> dict[str, Any]:
        """Return one version's file listing, optionally with a file's text content.

        Uses the same version files endpoint as ``read_public_readme``, so previews
        never download the package archive.
        """
        wanted = str(asset_id or "").strip()
        wanted_version = str(version or "").strip()
        if not wanted or not wanted_version:
            raise ValueError("asset_id and version are required")
        files_path = (
            f"/api/v1/plugins/{quote(wanted, safe='')}/versions/"
            f"{quote(wanted_version, safe='')}/files"
        )
        params = {"with_content": with_content} if with_content else None
        payload = await self.transport.get_data(files_path, params=params)
        if not isinstance(payload, dict) or not isinstance(payload.get("files"), list):
            raise HubProtocolError("Hub file listing is malformed")
        return payload

    async def get_artifact(
        self, asset_id: str, *, version: str | None = None, is_cli_download: bool = False
    ) -> HubArtifact:
        wanted = str(asset_id or "").strip()
        if not wanted:
            raise ValueError("asset_id is required")
        wanted_version = str(version or "").strip()
        params: dict[str, Any] = {"is_cli_download": is_cli_download}
        if wanted_version:
            params["version"] = wanted_version
        payload = await self.transport.get_data(
            f"/api/v1/artifacts/{quote(wanted, safe='')}", params=params
        )
        try:
            artifact = HubArtifact.from_payload(payload)
        except (HubPayloadError, TypeError, ValueError) as exc:
            raise HubProtocolError(str(exc)) from exc
        if artifact.asset_id != wanted:
            raise HubProtocolError("Hub artifact asset_id mismatch")
        if wanted_version and artifact.version != wanted_version:
            raise HubProtocolError("Hub artifact version mismatch")
        return artifact

    @staticmethod
    def _require_request_kind(
        requested_kind: str, plugin_type: str, asset_type: str
    ) -> None:
        try:
            actual_kind = resolve_hub_asset_kind(plugin_type, asset_type)
        except HubAssetTypeConflictError as exc:
            raise HubProtocolError(str(exc)) from exc
        if actual_kind != requested_kind:
            raise HubProtocolError("Hub asset type mismatch")

    async def search_assets(self, request: HubSearchRequest) -> HubSearchPage:
        contract = get_hub_asset_type_contract(request.kind)
        page = await self.list_plugins(
            contract.hub_plugin_type,
            page=request.page,
            page_size=request.page_size,
            search_keyword=request.query,
            category_id=request.category_id,
            order_by=request.order_by,
            desc=request.desc,
        )
        items: list[HubAssetSummary] = []
        for item in page.items:
            self._require_request_kind(
                request.kind, item.plugin_type, item.asset_type
            )
            items.append(
                HubAssetSummary(
                    kind=request.kind,
                    asset_id=item.asset_id,
                    display_name=item.display_name,
                    short_description=item.short_description,
                    public_latest_version=item.public_latest_version,
                    icon_uri=self._normalize_icon_uri(item.icon_uri),
                    tags=item.tags,
                    package_name=item.name,
                    category_name=item.category_name,
                    category_id=item.category_id,
                    update_time=item.update_time,
                    publisher_name=item.publisher_name,
                    install_count=item.install_count,
                    view_count=item.view_count,
                    like_count=item.like_count,
                    star_count=item.star_count,
                    hot_score=item.hot_score,
                )
            )
        return HubSearchPage(
            items=tuple(items),
            total=page.total,
            page=page.page,
            page_size=page.page_size,
        )

    async def query_asset(self, request: HubAssetQuery) -> HubAssetDetail:
        contract = get_hub_asset_type_contract(request.kind)
        item = await self.get_plugin(
            request.asset_id, plugin_type=contract.hub_plugin_type
        )
        self._require_request_kind(request.kind, item.plugin_type, item.asset_type)
        version = (request.version or "").strip() or item.public_latest_version
        if not version:
            raise HubProtocolError(f"Hub asset has no public version: {request.asset_id}")
        detail = await self.get_version(item.asset_id, version)
        self._require_request_kind(
            request.kind, detail.plugin_type, detail.asset_type
        )
        return HubAssetDetail(
            kind=request.kind,
            asset_id=item.asset_id,
            version=detail.version,
            display_name=detail.display_name,
            short_description=detail.short_description,
            detail_description=detail.detail_description,
            icon_uri=self._normalize_icon_uri(detail.icon_uri or item.icon_uri),
            tags=detail.tags,
            package_name=detail.name or item.name,
            category_name=item.category_name,
            preview_url=self._normalize_icon_uri(detail.preview_url),
            package_profile=detail.package_profile,
            versions=item.all_versions,
            file_size=detail.file_size,
            source_size=detail.source_size,
            requires_project=detail.requires_project,
            permissions=detail.permissions,
            has_server_script=detail.has_server_script,
            checksum_sha256=detail.checksum_sha256,
            update_time=detail.update_time or item.update_time,
            publisher_name=detail.publisher_name or item.publisher_name,
            install_count=detail.install_count or item.install_count,
            view_count=detail.view_count or item.view_count,
            like_count=detail.like_count or item.like_count,
            star_count=detail.star_count or item.star_count,
            hot_score=detail.hot_score or item.hot_score,
        )

    async def resolve_download(
        self, request: HubDownloadRequest
    ) -> HubResolvedDownload:
        # Apps are distributed as the original market-wrapped ZIP. raw.zip must
        # never be requested for an app: it is not generated for this type.
        is_cli_download = request.kind == "app"
        artifact = await self.get_artifact(
            request.asset_id,
            version=request.version,
            is_cli_download=is_cli_download,
        )
        self._require_request_kind(
            request.kind, artifact.plugin_type, artifact.asset_type
        )
        if request.kind == "app":
            if artifact.file_size is None or artifact.file_size <= 0:
                raise HubProtocolError("Hub app artifact is missing file_size")
        return HubResolvedDownload(
            kind=request.kind,
            asset_id=artifact.asset_id,
            version=artifact.version,
            download_url=artifact.download_url,
            checksum_sha256=artifact.checksum_sha256,
            package_name=artifact.name,
            file_size=artifact.file_size,
        )
