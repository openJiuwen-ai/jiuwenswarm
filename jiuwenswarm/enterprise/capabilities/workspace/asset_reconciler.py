# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Stateless agent-server workspace asset Reconciler driven by sha256 desired state."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
import time
import zipfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_ASSET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ZONE_MAP: dict[str, str] = {
    "skill": "skills",
    "expert": "experts",
    "connector": "connectors",
    "plugin": "plugins",
}
_MANIFEST_NAMES: dict[str, frozenset[str]] = {
    "skill": frozenset({"SKILL.md", "skill.yaml", "skill.yml", "skill.json"}),
    "expert": frozenset({"expert.yaml", "expert.yml", "agent.yaml", "agent.yml", "expert.json"}),
    "connector": frozenset({"connector.yaml", "connector.yml", "connector.json", "mcp.json"}),
    "plugin": frozenset({"extension.yaml", "extension.yml", "plugin.yaml", "plugin.json"}),
}
_STATE_FILENAME = ".workspace-asset-reconcile.json"

ArtifactDownloader = Callable[[str, str], Awaitable[bytes]]


class ReconcileError(RuntimeError):
    """Raised when an asset artifact fails integrity or safety checks."""


@dataclass(frozen=True)
class AssetDeclaration:
    asset_type: str
    asset_id: str
    version: str
    source: str
    artifact_uri: str
    sha256: str
    enabled: bool = True

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> AssetDeclaration:
        asset_type = str(raw.get("asset_type") or "").strip().lower()
        asset_id = str(raw.get("asset_id") or "").strip()
        sha256 = str(raw.get("sha256") or "").strip().lower()
        if asset_type not in _ZONE_MAP:
            raise ReconcileError(f"unsupported asset_type: {asset_type!r}")
        if not _ASSET_ID_RE.fullmatch(asset_id):
            raise ReconcileError(f"invalid asset_id: {asset_id!r}")
        if not _SHA256_RE.fullmatch(sha256):
            raise ReconcileError(f"invalid sha256 for {asset_type}/{asset_id}")
        return cls(
            asset_type=asset_type,
            asset_id=asset_id,
            version=str(raw.get("version") or "1.0.0"),
            source=str(raw.get("source") or "personal"),
            artifact_uri=str(raw.get("artifact_uri") or ""),
            sha256=sha256,
            enabled=bool(raw.get("enabled", True)),
        )


@dataclass
class ReconcileReport:
    synced: list[str] = field(default_factory=list)
    skipped_cached: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def _normalize_zip_path(name: str) -> PurePosixPath | None:
    cleaned = name.replace("\\", "/").strip()
    if not cleaned or cleaned.endswith("/"):
        return None
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        raise ReconcileError(f"unsafe absolute zip entry: {name!r}")
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ReconcileError(f"unsafe path traversal in zip entry: {name!r}")
    if parts[0] == "__MACOSX" or parts[-1] == ".DS_Store":
        return None
    return PurePosixPath(*parts)


def _extract_normalized_zip(
    archive_bytes: bytes,
    *,
    asset_type: str,
    target_dir: Path,
) -> None:
    expected_manifests = _MANIFEST_NAMES[asset_type]
    entries: dict[PurePosixPath, bytes] = {}
    try:
        zf = zipfile.ZipFile(io.BytesIO(archive_bytes))
    except zipfile.BadZipFile as exc:
        raise ReconcileError("corrupted asset zip archive") from exc

    with zf:
        for info in zf.infolist():
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise ReconcileError(f"symlink forbidden in asset archive: {info.filename!r}")
            rel = _normalize_zip_path(info.filename)
            if rel is None:
                continue
            entries[rel] = zf.read(info)

    # Detect package root across flat / single_dir / market_nested layouts
    manifest_matches = sorted(
        (
            (len(p.parts), p)
            for p in entries
            if p.name in expected_manifests and len(p.parts) <= 3
        ),
        key=lambda item: (item[0], str(item[1])),
    )
    prefix_parts: tuple[str, ...] = ()
    if manifest_matches:
        _, manifest_path = manifest_matches[0]
        prefix_parts = manifest_path.parts[:-1]

    stage_dir = target_dir.parent / f".{target_dir.name}.staging"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)
    try:
        for rel, content in entries.items():
            if prefix_parts:
                if rel.parts[: len(prefix_parts)] != prefix_parts:
                    continue
                inner_parts = rel.parts[len(prefix_parts) :]
            else:
                inner_parts = rel.parts
            if not inner_parts:
                continue
            dest = (stage_dir / Path(*inner_parts)).resolve()
            if os.path.commonpath([str(stage_dir.resolve()), str(dest)]) != str(
                stage_dir.resolve()
            ):
                raise ReconcileError(f"extracted path escapes target dir: {rel}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        if target_dir.exists():
            shutil.rmtree(target_dir)
        os.replace(stage_dir, target_dir)
    except BaseException:
        if stage_dir.exists():
            shutil.rmtree(stage_dir)
        raise


class WorkspaceAssetReconciler:
    """Idempotently converge a tenant's local asset cache to control-plane desired state."""

    def __init__(
        self,
        workspace_root: str | Path,
        *,
        downloader: ArtifactDownloader,
    ) -> None:
        self._root = Path(workspace_root).resolve()
        self._downloader = downloader
        self._state_path = self._root / _STATE_FILENAME

    def _load_state(self) -> dict[str, dict[str, str]]:
        if not self._state_path.is_file():
            return {}
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {
                    str(k): dict(v)
                    for k, v in raw.items()
                    if isinstance(v, dict)
                }
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def _save_state(self, state: dict[str, dict[str, str]]) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        tmp = self._state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self._state_path)

    def _target_dir(self, asset_type: str, asset_id: str) -> Path:
        zone = _ZONE_MAP[asset_type]
        return self._root / zone / asset_id

    async def reconcile(
        self, declarations: Sequence[AssetDeclaration | Mapping[str, Any]]
    ) -> ReconcileReport:
        """Synchronize local cache to match enabled declarations by sha256."""
        self._root.mkdir(parents=True, exist_ok=True)
        desired: dict[str, AssetDeclaration] = {}
        for item in declarations:
            decl = (
                item
                if isinstance(item, AssetDeclaration)
                else AssetDeclaration.from_mapping(item)
            )
            if not decl.enabled:
                continue
            desired[f"{decl.asset_type}:{decl.asset_id}"] = decl

        prev_state = self._load_state()
        next_state: dict[str, dict[str, str]] = {}
        report = ReconcileReport()

        # 1. Remove previously managed assets that are no longer desired
        for key, meta in prev_state.items():
            if key not in desired:
                asset_type = meta.get("asset_type", "")
                asset_id = meta.get("asset_id", "")
                if asset_type in _ZONE_MAP and _ASSET_ID_RE.fullmatch(asset_id):
                    target = self._target_dir(asset_type, asset_id)
                    if target.exists():
                        shutil.rmtree(target)
                report.removed.append(key)

        # 2. Sync desired assets idempotently by sha256
        for key, decl in desired.items():
            target = self._target_dir(decl.asset_type, decl.asset_id)
            prev = prev_state.get(key)
            if (
                prev is not None
                and prev.get("sha256") == decl.sha256
                and target.is_dir()
            ):
                next_state[key] = prev
                report.skipped_cached.append(key)
                continue

            archive_bytes = await self._downloader(decl.artifact_uri, decl.sha256)
            actual_sha = hashlib.sha256(archive_bytes).hexdigest()
            if actual_sha != decl.sha256:
                raise ReconcileError(
                    f"sha256 mismatch for {key}: expected {decl.sha256}, got {actual_sha}"
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            _extract_normalized_zip(
                archive_bytes,
                asset_type=decl.asset_type,
                target_dir=target,
            )
            next_state[key] = {
                "asset_type": decl.asset_type,
                "asset_id": decl.asset_id,
                "version": decl.version,
                "sha256": decl.sha256,
                "source": decl.source,
            }
            report.synced.append(key)

        self._save_state(next_state)
        return report


_DEFAULT_RECONCILE_TTL_S = 15.0
_DEFAULT_CONTROL_PLANE_TIMEOUT_S = 8.0


def _parse_float_env(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(minimum, float(str(raw).strip()))
    except ValueError:
        return default


class ControlPlaneAssetSync:
    """Stateless client that reconciles tenant workspaces directly from manager-server.

    Pulls desired-state declarations and content-addressed ZIPs from
    ``{control_plane_url}/api/v1/internal/workspace-assets/*`` with per-tenant TTL
    throttling, completely bypassing ``agent-gateway``.
    """

    def __init__(
        self,
        *,
        control_plane_url: str | None = None,
        internal_key: str | None = None,
        ttl_seconds: float | None = None,
        timeout_seconds: float | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self._explicit_url = control_plane_url
        self._explicit_key = internal_key
        self._explicit_ttl = ttl_seconds
        self._explicit_timeout = timeout_seconds
        self._client_factory = client_factory
        self._last_synced: dict[tuple[str, str, str, str], float] = {}

    def _resolve_url(self) -> str:
        raw = (
            self._explicit_url
            if self._explicit_url is not None
            else os.getenv("WORKSPACE_ASSET_CONTROL_PLANE_URL", "")
        )
        return str(raw or "").strip().rstrip("/")

    def _resolve_key(self) -> str:
        raw = (
            self._explicit_key
            if self._explicit_key is not None
            else os.getenv("WORKSPACE_ASSET_INTERNAL_KEY", "")
        )
        return str(raw or "").strip()

    def _resolve_ttl(self) -> float:
        if self._explicit_ttl is not None:
            return max(0.0, float(self._explicit_ttl))
        return _parse_float_env(
            "WORKSPACE_ASSET_RECONCILE_TTL_S", _DEFAULT_RECONCILE_TTL_S, minimum=0.0
        )

    def _resolve_timeout(self) -> float:
        if self._explicit_timeout is not None:
            return max(0.5, float(self._explicit_timeout))
        return _parse_float_env(
            "WORKSPACE_ASSET_CONTROL_PLANE_TIMEOUT_S",
            _DEFAULT_CONTROL_PLANE_TIMEOUT_S,
            minimum=0.5,
        )

    def is_enabled(self) -> bool:
        return bool(self._resolve_url() and self._resolve_key())

    def reset_cache(self) -> None:
        self._last_synced.clear()

    async def reconcile_workspace(
        self,
        workspace_root: str | Path,
        *,
        tenant_id: str,
        user_id: str,
        assistant_id: str = "default",
        force: bool = False,
    ) -> ReconcileReport | None:
        """Pull declarations from control plane and reconcile ``workspace_root`` by sha256.

        Returns ``None`` when control-plane sync is disabled, skipped by TTL, or
        temporarily unreachable (existing on-disk cache remains intact).
        """
        base_url = self._resolve_url()
        internal_key = self._resolve_key()
        if not base_url or not internal_key:
            return None

        resolved_tenant = str(tenant_id or "").strip()
        resolved_user = str(user_id or "").strip()
        resolved_assistant = str(assistant_id or "").strip() or "default"
        if not resolved_tenant or not resolved_user:
            return None
        if resolved_tenant == "default" and resolved_user == "default":
            return None

        cache_key = (
            str(Path(workspace_root).resolve()),
            resolved_tenant,
            resolved_user,
            resolved_assistant,
        )
        now = time.monotonic()
        ttl = self._resolve_ttl()
        last = self._last_synced.get(cache_key)
        if not force and last is not None and (now - last) < ttl:
            return None

        headers = {
            "X-Workspace-Asset-Internal-Key": internal_key,
            "Accept": "application/json",
        }
        client_cm = (
            self._client_factory()
            if self._client_factory is not None
            else httpx.AsyncClient(timeout=self._resolve_timeout(), trust_env=False)
        )
        try:
            async with client_cm as client:
                params: dict[str, str] = {
                    "tenant_id": resolved_tenant,
                    "user_id": resolved_user,
                }
                if resolved_assistant:
                    params["assistant_id"] = resolved_assistant
                resp = await client.get(
                    f"{base_url}/api/v1/internal/workspace-assets/declarations",
                    params=params,
                    headers=headers,
                )
                if not resp.is_success:
                    logger.warning(
                        "[WorkspaceAssetSync] declarations fetch failed status=%s tenant=%s user=%s",
                        resp.status_code,
                        resolved_tenant,
                        resolved_user,
                    )
                    return None
                payload = resp.json()
                raw_decls = (
                    payload.get("declarations", [])
                    if isinstance(payload, dict)
                    else []
                )
                if not isinstance(raw_decls, list):
                    return None

                async def _download(_uri: str, sha256: str) -> bytes:
                    art_resp = await client.get(
                        f"{base_url}/api/v1/internal/workspace-assets/artifacts/{sha256}",
                        headers={"X-Workspace-Asset-Internal-Key": internal_key},
                    )
                    if not art_resp.is_success:
                        raise ReconcileError(
                            f"artifact download failed ({art_resp.status_code}) for {sha256}"
                        )
                    return art_resp.content

                reconciler = WorkspaceAssetReconciler(
                    workspace_root, downloader=_download
                )
                report = await reconciler.reconcile(raw_decls)
                self._last_synced[cache_key] = time.monotonic()
                if report.synced or report.removed:
                    logger.info(
                        "[WorkspaceAssetSync] reconciled tenant=%s user=%s assistant=%s "
                        "synced=%d cached=%d removed=%d",
                        resolved_tenant,
                        resolved_user,
                        resolved_assistant,
                        len(report.synced),
                        len(report.skipped_cached),
                        len(report.removed),
                    )
                return report
        except (httpx.HTTPError, ValueError, ReconcileError, OSError) as exc:
            logger.warning(
                "[WorkspaceAssetSync] reconcile failed for tenant=%s user=%s: %s",
                resolved_tenant,
                resolved_user,
                exc,
            )
            return None


__all__ = [
    "ArtifactDownloader",
    "AssetDeclaration",
    "ControlPlaneAssetSync",
    "ReconcileError",
    "ReconcileReport",
    "WorkspaceAssetReconciler",
]
