# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Web publishing boundary: server-resolved resources and credential-bound history."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import shutil
from pathlib import Path
import re
import sqlite3
from typing import Callable
from urllib.parse import urlsplit

import yaml
from sqlalchemy.exc import SQLAlchemyError

from openjiuwen.core.extension.versions import parse_version

from jiuwenswarm.common.config_persistence import atomic_write
from jiuwenswarm.common.paths import get_app_market_dir
from jiuwenswarm.common.workspace_secrets import WorkspaceSecret
from jiuwenswarm.enterprise.edition import is_enterprise
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.extensions.app_market.app_market.models import AppManifest
from jiuwenswarm.extensions.app_market.app_market.storage import MarketStorage
from jiuwenswarm.extensions.app_market.instructions import (
    claim_pack,
    pack_binding,
    read_instructions,
)

from .asset_package_builder import PackageBuildError
from .asset_publish_adapters import PublishValidationError
from .asset_publish_context import (
    PERSONAL_KEYCLOAK_PUBLISH_KINDS,
    SKILL_DB_ID_PATTERN,
    keycloak_hub_url,
    publish_token_expired,
)
from .asset_publish_models import PublishIdentity
from .asset_publish_service import AssetPublishService, resolve_store
from .asset_publish_store import PublishStore, PublishStoreError
from .hub_client import HubClient, HubProtocolError
from .hub_publish_client import PublishAuth

logger = logging.getLogger(__name__)
_KIND_METHODS = frozenset({"describe", "prepare", "records", "local_status"})
_PUBLISH_KINDS = {
    "skill",
    "skillpack",
    "agent_template",
    "agent_group",
    "plugin",
    "mcp",
    "system_plugin",
    "app",
}


class PublishAPIError(ValueError):
    def __init__(self, code: str, field: str = ""):
        self.code, self.field = code, field
        super().__init__(code)


def _safe_id(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise PublishAPIError("RESOURCE_NOT_FOUND")
    if len(value) > 256 or value in {".", ".."} or any(c in value for c in "/\\\0"):
        raise PublishAPIError("RESOURCE_NOT_FOUND")
    return value


def resolve_local_asset(kind: str, local_id: str):
    """Only installed roots of this AgentServer; no request path or workspace override."""
    from jiuwenswarm.common.paths import (
        get_agent_skills_dir,
        get_workspace_dir,
    )

    local_id = _safe_id(local_id)
    if kind in {"skill", "skillpack"}:
        root = get_agent_skills_dir()
        candidate = root / local_id
        if (
            candidate.is_symlink()
            or not candidate.is_dir()
            or not (candidate / "SKILL.md").is_file()
        ):
            raise PublishAPIError("RESOURCE_NOT_FOUND")
        return candidate
    if kind in {"agent_template", "agent_group", "plugin"}:
        from jiuwenswarm.server.runtime import extension_package_manager as packages

        if kind == "agent_group":
            runtime_id = packages.resolve_equipment_runtime_id("agent_groups", local_id)
            resolver = packages.resolve_agent_group_publish_dir
        else:
            runtime_id = packages.resolve_equipment_runtime_id(
                "agent_templates" if kind == "agent_template" else "plugin_packages",
                local_id,
            )
            resolver = (
                packages.resolve_agent_template_dir
                if kind == "agent_template"
                else packages.resolve_plugin_dir
            )
        try:
            return resolver(runtime_id)
        except (ValueError, OSError):
            raise PublishAPIError("RESOURCE_NOT_FOUND") from None
    if kind == "mcp":
        from jiuwenswarm.server.runtime.mcp import registry
        from jiuwenswarm.server.runtime.mcp.state_store import get_mcp_record
        from .hub_install_state import HubInstallStateStore
        from .asset_mcp_publish_converter import CustomMcpSource

        from jiuwenswarm.server.runtime.mcp.paths import resolve_mcp_workspace_dir

        record = HubInstallStateStore(
            resolve_mcp_workspace_dir(get_workspace_dir) / "mcp"
        ).get(local_id)
        package_id = record.package_id if record and record.kind == "mcp" else local_id
        package = registry.resolve_package(package_id)
        if package is not None:
            return package.root
        custom = get_mcp_record(package_id)
        if isinstance(custom, dict):
            return CustomMcpSource(config=dict(custom))
        raise PublishAPIError("RESOURCE_NOT_FOUND")
    if kind == "system_plugin":
        from jiuwenswarm.common.extension_config import resolve_install_dir
        from jiuwenswarm.server.runtime.marketplace.extension_install_state import (
            ExtensionInstallState,
        )

        root = resolve_install_dir()
        package_dir = root / local_id
        if package_dir.is_symlink() or not package_dir.is_dir():
            raise PublishAPIError("RESOURCE_NOT_FOUND")
        candidates = [
            path
            for path in package_dir.iterdir()
            if path.is_dir()
            and not path.is_symlink()
            and (path / "manifest.json").is_file()
        ]
        if not candidates:
            raise PublishAPIError("RESOURCE_NOT_FOUND")
        state = ExtensionInstallState.for_install_dir(root)
        record = state.get(local_id)
        preferred = (
            record.version
            if record is not None
            else _active_bundle_version(state, local_id)
        )
        chosen = next(
            (path for path in candidates if preferred and path.name == preferred),
            None,
        ) or max(candidates, key=_version_key)
        if not chosen.resolve().is_relative_to(root.resolve()):
            raise PublishAPIError("RESOURCE_NOT_FOUND")
        return chosen
    raise PublishAPIError("INVALID_KIND")


def _active_bundle_version(state, bundle_id: str) -> str:
    """Prefer the loaded bundle version; fall back to the newest installed one."""

    records = [record for record in state.bundles() if record.bundle_id == bundle_id]
    if not records:
        return ""
    active = next((record for record in records if record.active), None)
    return (active or records[0]).version


def _version_key(path: Path) -> tuple[int, int, int, str]:
    try:
        version = parse_version(path.name)
    except (TypeError, ValueError):
        return (0, 0, 0, path.name)
    return (version.major, version.minor, version.patch, path.name)


def _resolve_local_app(local_id: str, owner_id: str) -> AppManifest:
    if not owner_id and is_enterprise():
        raise PublishAPIError("RESOURCE_NOT_FOUND")
    storage = MarketStorage(str(get_app_market_dir()))
    manifest = storage.load_manifest(local_id)
    if manifest is None or manifest.app_id != local_id or manifest.owner_id != owner_id:
        raise PublishAPIError("RESOURCE_NOT_FOUND")
    if (
        manifest.source != "local"
        or not manifest.work_dir
        or not Path(manifest.work_dir).is_dir()
    ):
        raise PublishAPIError("RESOURCE_NOT_FOUND")
    if storage.contains_hub_install(Path(manifest.work_dir)):
        raise PublishAPIError("APP_CONVERT_REQUIRED")
    return manifest


def _app_defaults(app: AppManifest) -> dict:
    from jiuwenswarm.extensions.app_market.hub_install import (
        AppInstallError,
        validate_package_name,
    )
    from jiuwenswarm.extensions.app_market.manager import get_app_description

    try:
        name = validate_package_name(app.name)
    except AppInstallError:
        name = re.sub(r"[^a-z0-9]+", "-", app.name.lower()).strip("-")[:64].rstrip("-")
        try:
            name = validate_package_name(name)
        except AppInstallError:
            name = f"app-{hashlib.sha256(app.app_id.encode()).hexdigest()[:12]}"
    return {
        "asset_name": name,
        "version": app.version if isinstance(app.version, str) else "",
        "display_name": app.name,
        "description": get_app_description(app),
        "tags": [],
        "visibility": "public",
    }


def _defaults(kind: str, local_id: str, source) -> dict:
    if isinstance(source, AppManifest):
        return _app_defaults(source)
    if isinstance(source, Path):
        if source.is_symlink():
            raise PublishAPIError("UNSAFE_PATH")
        path = source / (
            "SKILL.md" if kind in {"skill", "skillpack"} else "manifest.json"
        )
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 1024 * 1024:
            raise PublishAPIError("INVALID_PACKAGE")
        text = path.read_text(encoding="utf-8")
        if kind in {"skill", "skillpack"}:
            match = re.match(r"\s*---\s*\n(.*?)\n---(?:\s*\n|$)", text, re.S)
            data = yaml.safe_load(match.group(1)) if match else {}
        else:
            data = json.loads(text)
        if not isinstance(data, dict):
            raise PublishAPIError("INVALID_PACKAGE")
    else:
        # Never return a custom connection record or its credential-bearing fields.
        data = {"name": local_id, "id": local_id, "description": "", "version": "1.0.0"}

    def label(value):
        if isinstance(value, dict):
            value = value.get("zh") or value.get("en") or ""
        return value if isinstance(value, str) else ""

    if kind == "system_plugin":
        package = data.get("package") if isinstance(data.get("package"), dict) else {}
        display = data.get("display") if isinstance(data.get("display"), dict) else {}
        name = label(package.get("id")) or local_id
        tags = display.get("tags")
        return {
            "asset_name": name,
            "version": label(package.get("version")) or "1.0.0",
            "display_name": label(display.get("name")) or name,
            "description": label(display.get("description")),
            "tags": [tag for tag in (label(item) for item in tags) if tag]
            if isinstance(tags, list)
            else [],
            "visibility": "public",
        }

    manifest_name = label(data.get("name"))
    if kind in {"agent_template", "agent_group"} and isinstance(source, Path):
        # Agent manifests use ``name`` as a user-facing label, while the
        # resolved package directory is the canonical Hub package identity.
        # This also avoids publishing a Hub asset UUID when ``local_id`` is
        # the remote identity rather than the installed package name.
        name = source.name
        display_name = label(data.get("display_name")) or manifest_name or name
    else:
        name = (
            label(data.get("id" if kind in {"plugin", "mcp"} else "name")) or local_id
        )
        display_name = label(data.get("display_name")) or name
    version = label(data.get("version")) or "1.0.0"
    if not re.fullmatch(r"(?:\d+\.\d+\.\d+|[0-9a-f]{7})", version):
        version = "1.0.0"
    tags = (
        data.get("tags") or (data.get("metadata") or {}).get("tags", [])
        if isinstance(data.get("metadata", {}), dict)
        else []
    )
    return {
        "asset_name": name,
        "version": version,
        "display_name": display_name,
        "description": label(data.get("description"))
        or label(data.get("display_description")),
        "tags": [t for t in tags if isinstance(t, str)]
        if isinstance(tags, list)
        else [],
        "visibility": "public",
    }


def _load_scope_key(path: Path) -> bytes:
    """Keep the original HMAC key when migrating an existing publishing history."""
    try:
        secret = WorkspaceSecret(path, "marketplace_scope_key")
        with secret.lock():
            if path.is_symlink():
                raise PublishAPIError("INVALID_STATE")
            try:
                raw = path.read_bytes()
            except FileNotFoundError:
                raw = None
            reference = secret.reference.encode()
            legacy = raw is not None and raw != reference
            if legacy and (len(raw) != 32 or raw.startswith((b"sg://", b"dpapi://"))):
                raise PublishAPIError("INVALID_STATE")
            stored = secret.read()
            if stored is not None:
                key = base64.b64decode(stored, validate=True)
                if len(key) != 32 or (legacy and not hmac.compare_digest(key, raw)):
                    raise PublishAPIError("INVALID_STATE")
            elif raw == reference:
                raise PublishAPIError("INVALID_STATE")
            else:
                key = raw if legacy else os.urandom(32)
                secret.write(base64.b64encode(key))
            if raw != reference:
                atomic_write(path, reference)
            return key
    except PublishAPIError:
        raise
    except Exception as exc:
        raise PublishAPIError("INVALID_STATE") from exc


class AssetPublishAPI:
    def __init__(
        self,
        state_root: Path,
        *,
        publisher=None,
        resolver: Callable = resolve_local_asset,
        hub_url: str | None = None,
        skillpack_hub=None,
        auth_mode: str = "gitcode",
    ):
        from .hub_client import HttpHubTransport

        self._enterprise = is_enterprise()
        if self._enterprise and auth_mode != "keycloak":
            raise PublishAPIError("AUTH_MODE_UNSUPPORTED")
        self.auth_mode = auth_mode
        if auth_mode == "keycloak":
            hub_url = keycloak_hub_url(hub_url)
        # Same configured destination as the publisher; the browser cannot override it.
        self.hub_url = HttpHubTransport(base_url=hub_url).base_url
        destination = urlsplit(self.hub_url)
        if any(
            (
                destination.username,
                destination.password,
                destination.query,
                destination.fragment,
            )
        ):
            raise PublishAPIError("INVALID_HUB_CONFIGURATION")
        self._publisher = publisher
        self._resolver = resolver
        self._skillpack_hub = skillpack_hub
        self._shared_service = None
        self.service = None
        if not self._enterprise:
            self.root = (
                Path(state_root) / "keycloak"
                if auth_mode == "keycloak"
                else Path(state_root)
            )
            self._init_local()

    def _new_service(self, store, root: Path | None) -> AssetPublishService:
        from .hub_catalog_cache import invalidate_hub_catalog

        return AssetPublishService(
            store,
            self._publisher or HubClient(base_url=self.hub_url),
            lambda scope, kind, local_id: self._resolver(kind, local_id),
            root,
            on_published=lambda request, result: (
                invalidate_hub_catalog(
                    "skill"
                    if request.identity.kind == "skillpack"
                    else request.identity.kind
                ),
                invalidate_hub_catalog("agent_template")
                if request.identity.kind == "agent_group"
                else None,
            ),
        )

    def _init_local(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.root.chmod(0o700)
        self._secret = _load_scope_key(self.root / "scope.key")
        self.store = PublishStore(self.root / "publish.sqlite")
        self.service = self._new_service(self.store, self.root / "packages")
        from .skillpack_publish_hub import SkillPackPublishHub
        from .skillpack_publish_service import SkillPackPublishService

        self.skillpack_hub = self._skillpack_hub or SkillPackPublishHub(self.hub_url)
        self.skillpacks = SkillPackPublishService(
            self.root / "skillpacks",
            self.service,
            self.store,
            self._resolver,
            self.skillpack_hub,
        )

    @staticmethod
    def _validate_enterprise_request(method: str, params: dict) -> None:
        """Reject unsupported types and old local IDs before opening any store."""
        by_id = method in {"commit", "status"}
        if not by_id and method not in _KIND_METHODS:
            raise PublishAPIError("UNKNOWN_METHOD")
        if params.get("kind", "skill" if by_id else None) != "skill":
            raise PublishAPIError("INVALID_KIND")
        if not by_id:
            return
        identifier = params.get("draft_id" if method == "commit" else "operation_id")
        if not isinstance(identifier, str):
            raise PublishAPIError("invalid_identifier")
        if not SKILL_DB_ID_PATTERN.fullmatch(identifier):
            raise PublishAPIError("not_found")

    async def _skill_backend(self, owner: str):
        from .asset_publish_mariadb_store import MariaDBPublishStore, SkillScope

        try:
            scope = SkillScope(TenantContext.current_tenant_key(), owner, self.hub_url)
            if self._shared_service is None:
                self._shared_service = self._new_service(MariaDBPublishStore(), None)
            await self._shared_service.start()
            return self._shared_service, scope
        except PublishStoreError as exc:
            raise PublishAPIError(exc.code) from None
        except Exception as exc:
            logger.error(
                "Skill publish MariaDB initialization failed (%s)", type(exc).__name__
            )
            raise PublishAPIError("PUBLISH_UNAVAILABLE") from None

    def scope(self, gateway_user: str, auth_data: dict) -> str:
        auth = self._auth(auth_data)
        value = json.dumps(
            [
                str(self.root.resolve()),
                self.hub_url,
                gateway_user,
                auth.oauth_provider,
                auth.access_token,
            ],
            ensure_ascii=False,
        ).encode()
        return hmac.new(self._secret, value, hashlib.sha256).hexdigest()

    @staticmethod
    def _auth(value: object, *, auth_mode: str = "gitcode") -> PublishAuth:
        error_code = (
            "PUBLISH_CREDENTIAL_REQUIRED"
            if auth_mode == "keycloak"
            else "AUTH_REQUIRED"
        )
        if not isinstance(value, dict):
            raise PublishAPIError(error_code)
        if (
            not isinstance(value.get("access_token"), str)
            or not value["access_token"]
            or len(value["access_token"]) > 8192
        ):
            raise PublishAPIError(error_code)
        providers = ("keycloak",) if auth_mode == "keycloak" else ("gitcode", "github")
        if value.get("oauth_provider") not in providers or (
            auth_mode == "keycloak" and publish_token_expired(value["access_token"])
        ):
            raise PublishAPIError(error_code)
        try:
            return PublishAuth(value["access_token"], value["oauth_provider"])
        except ValueError:
            raise PublishAPIError(error_code) from None

    async def start(self):
        if self.service is not None:
            try:
                await self.service.start()
            except PublishStoreError as exc:
                raise PublishAPIError(exc.code) from None
            except (sqlite3.Error, OSError) as exc:
                logger.error(
                    "Local publish storage initialization failed (%s)",
                    type(exc).__name__,
                )
                raise PublishAPIError("PUBLISH_UNAVAILABLE") from None

    async def close(self):
        if self._shared_service is not None:
            await self._shared_service.close()
        if self.service is not None:
            await self.skillpacks.close()
            await self.service.close()
            self.store.close()

    def _resolve(self, kind: str, local_id: str, gateway_user: str):
        if kind == "app":
            return _resolve_local_app(local_id, str(gateway_user or ""))
        return self._resolver(kind, local_id)

    def _iam_scope(self, owner: str) -> str:
        value = json.dumps(
            [
                "iam",
                str(self.root.resolve()),
                self.hub_url,
                TenantContext.current_tenant_key(),
                owner,
            ]
        ).encode()
        return hmac.new(self._secret, value, hashlib.sha256).hexdigest()

    async def call(
        self,
        method: str,
        params: dict,
        *,
        gateway_user: str,
        iam_owner: str | None = None,
    ) -> dict:
        forbidden_fields = (
            "path",
            "scope",
            "workspace",
            "hub_url",
            "market_url",
            "publisher_id",
            "user_id",
            "tenant_key",
            "iam_user_id",
            "workspace_id",
            "owner_hash",
            "auth_mode",
        )
        if not isinstance(params, dict) or any(k in params for k in forbidden_fields):
            raise PublishAPIError("INVALID_PARAMETERS")
        keycloak = self.auth_mode == "keycloak"
        if keycloak and not iam_owner:
            raise PublishAPIError("AUTH_REQUIRED")
        if self._enterprise:
            self._validate_enterprise_request(method, params)
            service, owner_scope = await self._skill_backend(iam_owner)
        else:
            if keycloak and method in _KIND_METHODS:
                kind = params.get("kind")
                if (
                    not isinstance(kind, str)
                    or kind not in PERSONAL_KEYCLOAK_PUBLISH_KINDS
                ):
                    raise PublishAPIError("INVALID_KIND")
            await self.start()
            service = self.service
            owner_scope = self._iam_scope(iam_owner) if keycloak else None
        try:
            if method == "local_status":
                kind, local_id = params.get("kind"), _safe_id(params.get("local_id"))
                if not isinstance(kind, str) or kind not in _PUBLISH_KINDS:
                    raise PublishAPIError("INVALID_KIND")
                # Workspace access remains enforced by the Web/Gateway route and local
                # resolver. This read-only summary never grants Hub account access.
                self._resolve(kind, local_id, gateway_user)
                return {
                    "state": await resolve_store(
                        service.local_status(kind, local_id, scope=owner_scope)
                    )
                }
            # Local defaults use workspace access; account records still require Hub auth.
            auth_data = params.get("auth")
            local_describe = (
                not keycloak
                and method == "describe"
                and (
                    auth_data is None
                    or (
                        isinstance(auth_data, dict)
                        and auth_data.get("access_token") in (None, "")
                    )
                )
            )
            if keycloak:
                auth = (
                    self._auth(auth_data, auth_mode=self.auth_mode)
                    if method == "commit"
                    else None
                )
                scope = owner_scope
            else:
                auth = None if local_describe else self._auth(auth_data)
                scope = (
                    None
                    if local_describe
                    else self.scope(str(gateway_user or ""), auth_data)
                )
            member_record_scope = scope
            pack_request = not self._enterprise and (
                params.get("kind") == "skillpack"
                or self.skillpacks.owns(
                    params.get("draft_id") or params.get("operation_id")
                )
            )
            if keycloak and pack_request:
                raise PublishAPIError("INVALID_KIND")
            publisher_id = None
            identity_errors = []
            if pack_request and auth is not None:
                try:
                    publisher_id = await self.skillpack_hub.publisher_id(auth)
                except HubProtocolError as exc:
                    if method != "describe":
                        raise
                    # Local defaults remain readable; account history must not
                    # fall back to an unverified identity or another scope.
                    local_describe = True
                    scope = None
                    code = "SKILLPACK_HUB_CHECK_FAILED"
                    if getattr(exc, "status_code", None) in {401, 403}:
                        code = "AUTH_REQUIRED"
                    identity_errors = [{"code": code}]
                else:
                    identity_scope = json.dumps(
                        [
                            str(self.root.resolve()),
                            self.hub_url,
                            str(gateway_user or ""),
                            auth.oauth_provider,
                            publisher_id,
                        ]
                    ).encode()
                    scope = hmac.new(
                        self._secret, identity_scope, hashlib.sha256
                    ).hexdigest()
            if pack_request and method == "commit":
                return await self.skillpacks.commit(
                    scope,
                    params.get("draft_id"),
                    params.get("request_id"),
                    auth=auth,
                )
            if pack_request and method == "status":
                operation_id = params.get("operation_id")
                self.skillpacks.resume(scope, operation_id, auth)
                return self.skillpacks.status(scope, operation_id)
            if method in {"describe", "prepare", "records"}:
                kind, local_id = params.get("kind"), _safe_id(params.get("local_id"))
                if not isinstance(kind, str) or kind not in _PUBLISH_KINDS:
                    raise PublishAPIError("INVALID_KIND")
                if method == "records":
                    if kind == "app":
                        self._resolve(kind, local_id, gateway_user)
                    return {
                        "records": (
                            self.skillpacks.records(scope, local_id)
                            if pack_request
                            else await resolve_store(
                                service.records(scope, kind, local_id)
                            )
                        ),
                        "identity_verified": keycloak,
                    }
                source = self._resolve(kind, local_id, gateway_user)
                if method == "describe":
                    capability_errors = list(identity_errors)
                    if pack_request:
                        from .skillpack_publish_config import skillpack_publish_profile

                        try:
                            skillpack_publish_profile()
                        except PublishValidationError as exc:
                            capability_errors.append({"code": exc.code})
                    return {
                        "kind": kind,
                        "local_id": local_id,
                        "defaults": _defaults(kind, local_id, source),
                        "can_publish": not capability_errors,
                        "hub_url": self.hub_url,
                        "errors": capability_errors,
                        "records": []
                        if local_describe
                        else (
                            self.skillpacks.records(scope, local_id)
                            if pack_request
                            else await resolve_store(
                                service.records(scope, kind, local_id)
                            )
                        ),
                        "identity_verified": keycloak,
                    }
                metadata = params.get("metadata")
                if not isinstance(metadata, dict):
                    raise PublishAPIError("INVALID_METADATA")
                allowed_fields = {
                    "asset_name",
                    "version",
                    "display_name",
                    "description",
                    "tags",
                    "version_desc",
                    "visibility",
                    "dependency_sources",
                }
                if kind == "app":
                    # Accept the flag sent by older publishers. The package always requires a project.
                    allowed_fields.update({"requires_project", "pack_job_id"})
                if set(metadata) - allowed_fields:
                    raise PublishAPIError("INVALID_METADATA")
                version = metadata.get("version", "")
                if isinstance(source, AppManifest):
                    # An app is published under the locally registered version.
                    # The entry page declaration is aligned to it while packaging,
                    # so the form value cannot change the distributed version.
                    version = source.version
                identity = PublishIdentity(
                    kind,
                    metadata.get("asset_name", ""),
                    version,
                    params.get("target_asset_id") or None,
                )
                force = params.get("force", False)
                if pack_request:
                    pack_metadata = dict(metadata)
                    pack_metadata.pop("asset_name", None)
                    pack_metadata.pop("version", None)
                    pack_metadata["force"] = force
                    return await self.skillpacks.prepare(
                        scope,
                        publisher_id,
                        local_id,
                        identity,
                        pack_metadata,
                        auth=auth,
                        member_record_scope=member_record_scope,
                    )
                package_metadata = {
                    k: v
                    for k, v in metadata.items()
                    if k not in {"asset_name", "version"}
                }
                package_metadata["force"] = force
                if isinstance(source, AppManifest):
                    instructions = read_instructions(Path(source.work_dir), "PACK.md")
                    job_id = package_metadata.pop("pack_job_id", None)
                    root = Path(source.work_dir)
                    if job_id is not None:
                        if not instructions:
                            raise PublishAPIError("INVALID_PACKAGE")
                        binding = pack_binding(
                            local_id, source.owner_id, root, instructions["digest"]
                        )
                        root = claim_pack(get_app_market_dir(), job_id, binding)
                    elif instructions is not None:
                        return {"pack_instructions": instructions}
                    package_metadata["app_entry"] = (
                        source.page_entry_path or "index.html"
                    )
                    package_metadata["app_permissions"] = source.permissions
                    try:
                        prepared = await service.prepare_snapshot(
                            scope,
                            local_id,
                            identity,
                            package_metadata,
                            root,
                        )
                    finally:
                        if job_id is not None:
                            await asyncio.to_thread(
                                shutil.rmtree, root.parent, ignore_errors=True
                            )
                else:
                    prepared = await service.prepare(
                        scope, local_id, identity, package_metadata
                    )
                version_conflict = not force and any(
                    record.get("package_name") == identity.package_name
                    and record.get("version") == identity.version
                    and record.get("execution_status") != "failed"
                    for record in await resolve_store(
                        service.records(scope, kind, local_id)
                    )
                )
                return {
                    **prepared,
                    "artifact_sha256": prepared["checksum_sha256"],
                    "can_submit": not version_conflict,
                    "warnings": [],
                    "errors": (
                        [{"code": "VERSION_CONFLICT", "field": "version"}]
                        if version_conflict
                        else []
                    ),
                }
            if method == "commit":
                return await service.commit(
                    scope, params.get("draft_id"), params.get("request_id"), auth=auth
                )
            if method == "status":
                return await resolve_store(
                    service.status(scope, params.get("operation_id"))
                )
            raise PublishAPIError("UNKNOWN_METHOD")
        except PublishAPIError:
            raise
        except SQLAlchemyError as exc:
            logger.error("Skill publish storage query failed (%s)", type(exc).__name__)
            raise PublishAPIError("PUBLISH_UNAVAILABLE") from None
        except HubProtocolError as exc:
            if getattr(exc, "status_code", None) in {401, 403}:
                raise PublishAPIError("AUTH_REQUIRED") from None
            raise PublishAPIError("SKILLPACK_HUB_CHECK_FAILED") from None
        except (PublishStoreError, PackageBuildError) as exc:
            raise PublishAPIError(exc.code) from None
        except PublishValidationError as exc:
            raise PublishAPIError(exc.code, exc.field) from None
        except (ValueError, TypeError, OSError, KeyError, yaml.YAMLError):
            raise PublishAPIError("INVALID_PACKAGE") from None
