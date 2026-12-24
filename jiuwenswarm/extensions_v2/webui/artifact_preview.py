# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Artifact previewer manifest validation, matching and scoped read-only file references."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from openjiuwen.core.extension import ActivePackageRecord

from jiuwenswarm.common.file_download_token import validate_file_download_token
from jiuwenswarm.extensions_v2.webui.constants import (
    CODE_FILE_TOO_LARGE,
    CODE_FILE_UNAVAILABLE,
    CODE_FILE_VERSION_MISMATCH,
    CODE_PERMISSION_DENIED,
    CODE_PLUGIN_INACTIVE,
    CODE_REF_EXPIRED,
    CODE_REF_INVALID,
    CODE_REF_REVOKED,
    CODE_SESSION_MISMATCH,
    SlotScope,
    slot_spec,
)

if TYPE_CHECKING:
    from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService

logger = logging.getLogger(__name__)

ARTIFACT_PREVIEWER_TYPE: Final[str] = "web.artifact.previewer"
DEFAULT_PREVIEWER_SLOT: Final[str] = "conversation.panel.right"
DEFAULT_REF_TTL_SECONDS: Final[float] = 180.0
MAX_REF_TTL_SECONDS: Final[float] = 600.0
DEFAULT_MAX_PREVIEW_BYTES: Final[int] = 20 * 1024 * 1024  # 20 MiB
DEFAULT_PREVIEW_TIMEOUT_SECONDS: Final[float] = 15.0
MAX_ACTIVE_REFS: Final[int] = 2048

_HANDLER_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
_EXT_RE = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,31}$")
_MIME_RE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,63}/[a-z0-9][a-z0-9!#$&^_.+-]{0,127}$")
_GENERIC_MIME_TYPES = frozenset({"", "application/octet-stream", "binary/octet-stream"})
_HASH_CHUNK_BYTES = 64 * 1024


class ArtifactPreviewError(Exception):
    """Structured error raised during artifact preview ref issuance or reading."""

    def __init__(self, code: str, message: str, *, status: str = "error") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True, slots=True)
class ArtifactPreviewerDeclaration:
    """Validated manifest declaration for a plugin artifact previewer."""

    package_id: str
    handler_id: str
    display_name: str | Mapping[str, str]
    extensions: tuple[str, ...]
    mime_types: tuple[str, ...]
    target_slot: str = DEFAULT_PREVIEWER_SLOT
    target_panel: str = ""
    order: int = 0
    plugin_name: str | Mapping[str, str] = ""
    plugin_source: str = "system-plugin"

    def to_public_payload(self) -> dict[str, Any]:
        """Public metadata exposed to the browser; never includes filesystem paths."""
        return {
            "package_id": self.package_id,
            "handler_id": self.handler_id,
            "display_name": (
                dict(self.display_name)
                if isinstance(self.display_name, Mapping)
                else self.display_name
            ),
            "extensions": list(self.extensions),
            "mime_types": list(self.mime_types),
            "target_slot": self.target_slot,
            "target_panel": self.target_panel,
            "order": self.order,
            "plugin_name": (
                dict(self.plugin_name)
                if isinstance(self.plugin_name, Mapping)
                else (self.plugin_name or self.package_id)
            ),
            "plugin_source": self.plugin_source,
        }


def _parse_text_or_localized(value: object, field_name: str) -> str | dict[str, str]:
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned or len(cleaned.encode("utf-8")) > 256:
            raise ValueError(f"artifact previewer {field_name} must be a nonempty string <= 256 bytes")
        return cleaned
    if isinstance(value, Mapping):
        keys = set(value.keys())
        if not keys or not keys <= {"zh", "en"} or not ({"zh", "en"} & keys):
            raise ValueError(f"artifact previewer {field_name} localized mapping must contain zh/en keys")
        out: dict[str, str] = {}
        for lang, text in value.items():
            if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > 256:
                raise ValueError(f"artifact previewer {field_name}.{lang} must be a nonempty string <= 256 bytes")
            out[str(lang)] = text.strip()
        return out
    raise ValueError(f"artifact previewer {field_name} must be a string or localized zh/en mapping")


def normalize_extension(raw: str) -> str:
    """Normalize a file extension to lowercase without leading dots."""
    cleaned = raw.strip().lstrip(".").lower()
    if not cleaned or not _EXT_RE.fullmatch(cleaned):
        raise ValueError(f"invalid artifact previewer extension: {raw!r}")
    return cleaned


def normalize_mime_type(raw: str) -> str:
    """Normalize a MIME type to lowercase without parameters."""
    cleaned = raw.split(";", 1)[0].strip().lower()
    if not cleaned or not _MIME_RE.fullmatch(cleaned):
        raise ValueError(f"invalid artifact previewer MIME type: {raw!r}")
    return cleaned


def extract_filename_extension(filename: str) -> str:
    """Extract lowercase extension from a filename without leading dot, or empty string."""
    base = Path(str(filename or "").strip()).name
    if not base or "." not in base:
        return ""
    if base.startswith(".") and base.count(".") == 1:
        return ""
    ext = base.rsplit(".", 1)[-1].strip().lower()
    return ext if _EXT_RE.fullmatch(ext) else ""


def extract_effective_mime(mime_type: str | None) -> str:
    """Return normalized MIME type, or empty string when missing or generic octet-stream."""
    if not mime_type or not isinstance(mime_type, str):
        return ""
    cleaned = mime_type.split(";", 1)[0].strip().lower()
    if cleaned in _GENERIC_MIME_TYPES:
        return ""
    return cleaned if _MIME_RE.fullmatch(cleaned) else ""


def _package_plugin_name(record: ActivePackageRecord, manifest: Mapping[str, Any]) -> str | dict[str, str]:
    pkg_meta = manifest.get("package") if isinstance(manifest.get("package"), Mapping) else {}
    raw_name = (
        manifest.get("displayName") or manifest.get("display_name") or manifest.get("name")
        or pkg_meta.get("displayName") or pkg_meta.get("display_name") or pkg_meta.get("name")
    )
    if isinstance(raw_name, str) and raw_name.strip():
        return raw_name.strip()[:256]
    if isinstance(raw_name, Mapping):
        localized = {
            str(k): v.strip()[:256]
            for k, v in raw_name.items()
            if k in ("zh", "en") and isinstance(v, str) and v.strip()
        }
        if localized:
            return localized
    return record.package_id


def _package_plugin_source(manifest: Mapping[str, Any]) -> str:
    pkg_meta = manifest.get("package") if isinstance(manifest.get("package"), Mapping) else {}
    for key in ("source", "publisher", "author", "origin"):
        value = manifest.get(key) if key in manifest else pkg_meta.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:128]
        if isinstance(value, Mapping):
            name = value.get("name")
            if isinstance(name, str) and name.strip():
                return name.strip()[:128]
    return "system-plugin"


def parse_artifact_previewer(
    record: ActivePackageRecord,
    manifest: Mapping[str, Any],
    raw: Mapping[str, Any],
) -> ArtifactPreviewerDeclaration:
    """Validate one web.artifact.previewer declaration from a package manifest."""
    if raw.get("type") != ARTIFACT_PREVIEWER_TYPE:
        raise ValueError(f"expected {ARTIFACT_PREVIEWER_TYPE}")
    handler_id = raw.get("id")
    if not isinstance(handler_id, str) or not _HANDLER_ID_RE.fullmatch(handler_id.strip()):
        raise ValueError(f"invalid artifact previewer id: {handler_id!r}")
    handler_id = handler_id.strip()

    raw_display = raw.get("displayName") if "displayName" in raw else raw.get("display_name")
    display_name = _parse_text_or_localized(raw_display, "displayName")

    raw_exts = raw.get("extensions", [])
    if raw_exts is None:
        raw_exts = []
    if not isinstance(raw_exts, list) or any(not isinstance(item, str) for item in raw_exts):
        raise ValueError("artifact previewer extensions must be a list of strings")
    extensions = tuple(sorted({normalize_extension(item) for item in raw_exts}))

    raw_mimes = raw.get("mimeTypes") if "mimeTypes" in raw else raw.get("mime_types", [])
    if raw_mimes is None:
        raw_mimes = []
    if not isinstance(raw_mimes, list) or any(not isinstance(item, str) for item in raw_mimes):
        raise ValueError("artifact previewer mimeTypes must be a list of strings")
    mime_types = tuple(sorted({normalize_mime_type(item) for item in raw_mimes}))

    if not extensions and not mime_types:
        raise ValueError("artifact previewer must declare at least one extension or MIME type")

    raw_slot = raw.get("targetSlot") if "targetSlot" in raw else raw.get("target_slot", DEFAULT_PREVIEWER_SLOT)
    if not isinstance(raw_slot, str) or not raw_slot.strip():
        raise ValueError("artifact previewer targetSlot must be a nonempty string")
    target_slot = raw_slot.strip()
    spec = slot_spec(target_slot)
    if spec is None or spec.scope is not SlotScope.SESSION:
        raise ValueError(f"artifact previewer targetSlot must be an allowed session slot: {target_slot!r}")

    raw_panel = raw.get("targetPanel") if "targetPanel" in raw else raw.get("target_panel", handler_id)
    if not isinstance(raw_panel, str) or not _HANDLER_ID_RE.fullmatch(raw_panel.strip()):
        raise ValueError(f"invalid artifact previewer targetPanel: {raw_panel!r}")
    target_panel = raw_panel.strip()

    order = raw.get("order", 0)
    if not isinstance(order, int) or isinstance(order, bool):
        raise ValueError(f"artifact previewer order must be an integer: {order!r}")

    return ArtifactPreviewerDeclaration(
        package_id=record.package_id,
        handler_id=handler_id,
        display_name=display_name,
        extensions=extensions,
        mime_types=mime_types,
        target_slot=target_slot,
        target_panel=target_panel,
        order=order,
        plugin_name=_package_plugin_name(record, manifest),
        plugin_source=_package_plugin_source(manifest),
    )


def _sort_label(value: str | Mapping[str, str]) -> str:
    if isinstance(value, str):
        return value.lower()
    return str(value.get("en") or value.get("zh") or "").lower()


def match_artifact_previewers(
    previewers: Sequence[ArtifactPreviewerDeclaration],
    *,
    filename: str,
    mime_type: str | None = None,
) -> tuple[ArtifactPreviewerDeclaration, ...]:
    """Match enabled previewers deterministically, independent of installation order."""
    ext = extract_filename_extension(filename)
    mime = extract_effective_mime(mime_type)
    if not ext and not mime:
        return ()

    matched = [
        item
        for item in previewers
        if (ext and ext in item.extensions) or (mime and mime in item.mime_types)
    ]
    matched.sort(
        key=lambda item: (
            item.order,
            _sort_label(item.display_name),
            item.package_id,
            item.handler_id,
        )
    )
    return tuple(matched)


@dataclass(frozen=True, slots=True)
class ArtifactPreviewFileRef:
    """Public, short-lived, read-only file reference delivered to a previewer plugin."""

    ref_id: str
    token: str
    name: str
    mime_type: str
    size: int
    file_hash: str
    file_version: str
    expires_at: float
    package_id: str
    handler_id: str
    read_only: bool = True

    def to_public_payload(self) -> dict[str, Any]:
        return {
            "ref_id": self.ref_id,
            "token": self.token,
            "name": self.name,
            "mime_type": self.mime_type,
            "size": self.size,
            "file_hash": self.file_hash,
            "file_version": self.file_version,
            "expires_at": self.expires_at,
            "package_id": self.package_id,
            "handler_id": self.handler_id,
            "read_only": True,
        }


@dataclass(frozen=True, slots=True)
class ArtifactPreviewReadResult:
    """Read-only file payload returned to an authorized previewer plugin."""

    data: bytes
    name: str
    mime_type: str
    size: int
    file_hash: str
    file_version: str


@dataclass(slots=True)
class _IssuedFileRef:
    ref_id: str
    user_id: str
    session_id: str
    package_id: str
    package_generation: int
    handler_id: str
    file_path: Path
    file_name: str
    mime_type: str
    size: int
    file_hash: str
    file_version: str
    issued_at: float
    expires_at: float
    revoked: bool = False


def _compute_file_digest(path: Path, max_bytes: int) -> tuple[str, int]:
    """Read a regular file up to max_bytes and return (sha256_hex, size)."""
    try:
        st = path.stat()
    except OSError as exc:
        raise ArtifactPreviewError(CODE_FILE_UNAVAILABLE, f"Artifact file is not accessible: {exc}") from exc
    if not path.is_file():
        raise ArtifactPreviewError(CODE_FILE_UNAVAILABLE, "Artifact target is not a regular file")
    if st.st_size > max_bytes:
        raise ArtifactPreviewError(
            CODE_FILE_TOO_LARGE,
            f"Artifact file exceeds preview size limit ({st.st_size} > {max_bytes} bytes)",
            status="file_too_large",
        )
    hasher = hashlib.sha256()
    total = 0
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(_HASH_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ArtifactPreviewError(
                        CODE_FILE_TOO_LARGE,
                        f"Artifact file exceeds preview size limit ({total} > {max_bytes} bytes)",
                        status="file_too_large",
                    )
                hasher.update(chunk)
    except ArtifactPreviewError:
        raise
    except OSError as exc:
        raise ArtifactPreviewError(CODE_FILE_UNAVAILABLE, f"Failed to read artifact file: {exc}") from exc
    return hasher.hexdigest(), total


def _make_file_version(file_hash: str, size: int) -> str:
    return f"sha256:{file_hash[:16]}:{size}"


def _resolve_workspace_relative_path(workspace_root: Path, relative_path: str) -> Path:
    """Resolve a workspace-relative path strictly inside workspace_root."""
    cleaned = str(relative_path or "").strip()
    if not cleaned:
        raise ArtifactPreviewError(CODE_FILE_UNAVAILABLE, "Artifact path is required")
    candidate_raw = Path(cleaned)
    if candidate_raw.is_absolute():
        raise ArtifactPreviewError(
            CODE_PERMISSION_DENIED,
            "Absolute host paths are not accepted for artifact preview references",
            status="permission_denied",
        )
    try:
        root_resolved = workspace_root.resolve(strict=True)
        target_resolved = (root_resolved / candidate_raw).resolve(strict=True)
    except OSError as exc:
        raise ArtifactPreviewError(CODE_FILE_UNAVAILABLE, f"Artifact file not found: {exc}") from exc
    if not target_resolved.is_relative_to(root_resolved):
        raise ArtifactPreviewError(
            CODE_PERMISSION_DENIED,
            "Artifact path escapes the active session workspace",
            status="permission_denied",
        )
    return target_resolved


class ArtifactPreviewRefService:
    """Issue, validate, read and revoke short-lived read-only artifact preview references."""

    def __init__(
        self,
        catalog: WebUICatalogService,
        *,
        secret: str | None = None,
        default_ttl_seconds: float = DEFAULT_REF_TTL_SECONDS,
        default_max_bytes: int = DEFAULT_MAX_PREVIEW_BYTES,
        clock: Any = None,
    ) -> None:
        self._catalog = catalog
        self._secret = (secret or secrets.token_hex(32)).encode("utf-8")
        self._default_ttl = min(max(float(default_ttl_seconds), 1.0), MAX_REF_TTL_SECONDS)
        self._default_max_bytes = max(int(default_max_bytes), 1)
        self._clock = clock or time.time
        self._refs: dict[str, _IssuedFileRef] = {}
        self._closed_sessions: set[str] = set()

    def _now(self) -> float:
        return float(self._clock())

    def _sign(self, ref_id: str) -> str:
        sig = hmac.new(self._secret, ref_id.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{ref_id}.{sig}"

    def _verify_token(self, token: str) -> str:
        if not isinstance(token, str) or "." not in token:
            raise ArtifactPreviewError(CODE_REF_INVALID, "Invalid artifact preview file reference", status="ref_invalid")
        ref_id, signature = token.split(".", 1)
        if not ref_id or not signature:
            raise ArtifactPreviewError(CODE_REF_INVALID, "Invalid artifact preview file reference", status="ref_invalid")
        expected = hmac.new(self._secret, ref_id.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ArtifactPreviewError(CODE_REF_INVALID, "Artifact preview reference signature mismatch", status="ref_invalid")
        return ref_id

    def _prune(self) -> None:
        now = self._now()
        stale = [ref_id for ref_id, rec in self._refs.items() if rec.revoked or rec.expires_at < now]
        for ref_id in stale:
            self._refs.pop(ref_id, None)
        while len(self._refs) > MAX_ACTIVE_REFS:
            oldest = next(iter(self._refs))
            self._refs.pop(oldest, None)

    def _resolve_artifact_path(
        self,
        *,
        session_id: str,
        download_token: str | None = None,
        relative_path: str | None = None,
        workspace_root: Path | None = None,
        trusted_path: Path | None = None,
    ) -> tuple[Path, str]:
        if trusted_path is not None:
            resolved = trusted_path.resolve(strict=True)
            return resolved, resolved.name
        if download_token:
            payload = validate_file_download_token(
                download_token,
                session_id=session_id,
                check_expiry=True,
            )
            if payload is None:
                raise ArtifactPreviewError(
                    CODE_PERMISSION_DENIED,
                    "Download token is invalid, expired, or does not belong to this session",
                    status="permission_denied",
                )
            raw_path = str(payload.get("path") or "").strip()
            if not raw_path:
                raise ArtifactPreviewError(CODE_FILE_UNAVAILABLE, "Download token contains no file path")
            try:
                resolved = Path(raw_path).resolve(strict=True)
            except OSError as exc:
                raise ArtifactPreviewError(CODE_FILE_UNAVAILABLE, f"Artifact file not found: {exc}") from exc
            display_name = Path(str(payload.get("name") or resolved.name)).name
            return resolved, display_name
        if relative_path and workspace_root is not None:
            resolved = _resolve_workspace_relative_path(workspace_root, relative_path)
            return resolved, resolved.name
        raise ArtifactPreviewError(
            CODE_FILE_UNAVAILABLE,
            "No valid session artifact source (download token or workspace-relative path) was provided",
        )

    def issue_reference(
        self,
        *,
        user_id: str,
        session_id: str,
        package_id: str,
        handler_id: str,
        display_name: str = "",
        mime_type: str = "",
        download_token: str | None = None,
        relative_path: str | None = None,
        workspace_root: Path | None = None,
        trusted_path: Path | None = None,
        ttl_seconds: float | None = None,
        max_bytes: int | None = None,
    ) -> ArtifactPreviewFileRef:
        """Mint a short-lived, read-only, session/user/version/plugin-bound file reference."""
        self._prune()
        clean_session = str(session_id or "").strip()
        clean_user = str(user_id or "").strip()
        clean_pkg = str(package_id or "").strip()
        clean_handler = str(handler_id or "").strip()
        if not clean_session:
            raise ArtifactPreviewError(CODE_SESSION_MISMATCH, "An active session is required", status="session_mismatch")
        if clean_session in self._closed_sessions:
            raise ArtifactPreviewError(CODE_REF_REVOKED, "Session has been closed", status="session_closed")

        active = self._catalog.active_package(clean_pkg)
        if active is None:
            raise ArtifactPreviewError(
                CODE_PLUGIN_INACTIVE,
                f"Previewer plugin is disabled or uninstalled: {clean_pkg}",
                status="plugin_disabled",
            )
        catalog = self._catalog.current()
        declared = next(
            (
                item
                for item in catalog.artifact_previewers()
                if item.package_id == clean_pkg and item.handler_id == clean_handler
            ),
            None,
        )
        if declared is None:
            raise ArtifactPreviewError(
                CODE_PLUGIN_INACTIVE,
                f"Artifact previewer handler is not registered: {clean_pkg}/{clean_handler}",
                status="plugin_disabled",
            )

        resolved_path, inferred_name = self._resolve_artifact_path(
            session_id=clean_session,
            download_token=download_token,
            relative_path=relative_path,
            workspace_root=workspace_root,
            trusted_path=trusted_path,
        )
        limit = self._default_max_bytes if max_bytes is None else max(int(max_bytes), 1)
        file_hash, size = _compute_file_digest(resolved_path, limit)
        file_version = _make_file_version(file_hash, size)
        safe_name = Path(str(display_name or inferred_name or resolved_path.name)).name
        effective_mime = extract_effective_mime(mime_type) or (str(mime_type or "").split(";", 1)[0].strip().lower())

        now = self._now()
        ttl = self._default_ttl if ttl_seconds is None else min(max(float(ttl_seconds), 1.0), MAX_REF_TTL_SECONDS)
        ref_id = secrets.token_urlsafe(24)
        record = _IssuedFileRef(
            ref_id=ref_id,
            user_id=clean_user,
            session_id=clean_session,
            package_id=clean_pkg,
            package_generation=active.generation,
            handler_id=clean_handler,
            file_path=resolved_path,
            file_name=safe_name,
            mime_type=effective_mime,
            size=size,
            file_hash=file_hash,
            file_version=file_version,
            issued_at=now,
            expires_at=now + ttl,
        )
        self._refs[ref_id] = record
        return ArtifactPreviewFileRef(
            ref_id=ref_id,
            token=self._sign(ref_id),
            name=safe_name,
            mime_type=effective_mime,
            size=size,
            file_hash=file_hash,
            file_version=file_version,
            expires_at=record.expires_at,
            package_id=clean_pkg,
            handler_id=clean_handler,
            read_only=True,
        )

    def read_reference(
        self,
        token: str,
        *,
        user_id: str,
        session_id: str,
        package_id: str,
        expected_version: str | None = None,
        max_bytes: int | None = None,
    ) -> ArtifactPreviewReadResult:
        """Validate user, session, plugin activation, expiry and file version, then read bytes."""
        ref_id = self._verify_token(token)
        record = self._refs.get(ref_id)
        if record is None:
            raise ArtifactPreviewError(CODE_REF_INVALID, "Artifact preview reference was not found", status="ref_invalid")
        if record.revoked:
            raise ArtifactPreviewError(CODE_REF_REVOKED, "Artifact preview reference has been revoked", status="ref_revoked")
        if self._now() > record.expires_at:
            self._refs.pop(ref_id, None)
            raise ArtifactPreviewError(CODE_REF_EXPIRED, "Artifact preview reference has expired", status="ref_expired")

        clean_user = str(user_id or "").strip()
        clean_session = str(session_id or "").strip()
        clean_pkg = str(package_id or "").strip()

        if clean_user != record.user_id:
            raise ArtifactPreviewError(
                CODE_PERMISSION_DENIED,
                "Artifact preview reference does not belong to this user",
                status="permission_denied",
            )
        if not clean_session or clean_session != record.session_id:
            raise ArtifactPreviewError(
                CODE_SESSION_MISMATCH,
                "Artifact preview reference does not belong to this session",
                status="session_mismatch",
            )
        if clean_session in self._closed_sessions:
            raise ArtifactPreviewError(CODE_REF_REVOKED, "Session has been closed", status="session_closed")
        if clean_pkg != record.package_id:
            raise ArtifactPreviewError(
                CODE_PERMISSION_DENIED,
                "Artifact preview reference is bound to another plugin",
                status="permission_denied",
            )

        active = self._catalog.active_package(clean_pkg)
        if active is None or active.generation != record.package_generation:
            raise ArtifactPreviewError(
                CODE_PLUGIN_INACTIVE,
                "Previewer plugin is no longer active or was reloaded",
                status="plugin_disabled",
            )
        catalog = self._catalog.current()
        if not any(
            item.package_id == clean_pkg and item.handler_id == record.handler_id
            for item in catalog.artifact_previewers()
        ):
            raise ArtifactPreviewError(
                CODE_PLUGIN_INACTIVE,
                "Artifact previewer handler is no longer enabled",
                status="plugin_disabled",
            )

        limit = self._default_max_bytes if max_bytes is None else max(int(max_bytes), 1)
        try:
            st = record.file_path.stat()
        except OSError as exc:
            raise ArtifactPreviewError(CODE_FILE_UNAVAILABLE, f"Artifact file is unavailable: {exc}") from exc
        if not record.file_path.is_file():
            raise ArtifactPreviewError(CODE_FILE_UNAVAILABLE, "Artifact file is unavailable")
        if st.st_size > limit:
            raise ArtifactPreviewError(
                CODE_FILE_TOO_LARGE,
                f"Artifact file exceeds preview size limit ({st.st_size} > {limit} bytes)",
                status="file_too_large",
            )
        try:
            data = record.file_path.read_bytes()
        except OSError as exc:
            raise ArtifactPreviewError(CODE_FILE_UNAVAILABLE, f"Failed to read artifact file: {exc}") from exc
        if len(data) > limit:
            raise ArtifactPreviewError(
                CODE_FILE_TOO_LARGE,
                f"Artifact file exceeds preview size limit ({len(data)} > {limit} bytes)",
                status="file_too_large",
            )

        current_hash = hashlib.sha256(data).hexdigest()
        current_version = _make_file_version(current_hash, len(data))
        if current_hash != record.file_hash or current_version != record.file_version:
            raise ArtifactPreviewError(
                CODE_FILE_VERSION_MISMATCH,
                "Artifact file changed since the preview reference was issued",
                status="file_version_mismatch",
            )
        if expected_version is not None and str(expected_version).strip() != current_version:
            raise ArtifactPreviewError(
                CODE_FILE_VERSION_MISMATCH,
                "Artifact file version does not match the requested version",
                status="file_version_mismatch",
            )

        return ArtifactPreviewReadResult(
            data=data,
            name=record.file_name,
            mime_type=record.mime_type,
            size=len(data),
            file_hash=current_hash,
            file_version=current_version,
        )

    def revoke_reference(
        self,
        ref_id: str,
        *,
        user_id: str | None = None,
        session_id: str | None = None,
    ) -> bool:
        """Revoke one issued reference (e.g. on preview close or permission revocation)."""
        record = self._refs.get(ref_id)
        if record is None:
            return False
        if user_id is not None and str(user_id).strip() != record.user_id:
            return False
        if session_id is not None and str(session_id).strip() != record.session_id:
            return False
        record.revoked = True
        self._refs.pop(ref_id, None)
        return True

    def revoke_session(self, session_id: str) -> int:
        """Close a session and invalidate all artifact preview references issued for it."""
        clean_session = str(session_id or "").strip()
        if not clean_session:
            return 0
        self._closed_sessions.add(clean_session)
        removed = 0
        for ref_id in tuple(self._refs):
            if self._refs[ref_id].session_id == clean_session:
                self._refs[ref_id].revoked = True
                self._refs.pop(ref_id, None)
                removed += 1
        return removed

    def revoke_package(self, package_id: str, *, generation: int | None = None) -> int:
        """Invalidate all references bound to a disabled, uninstalled or reloaded plugin."""
        clean_pkg = str(package_id or "").strip()
        if not clean_pkg:
            return 0
        removed = 0
        for ref_id in tuple(self._refs):
            rec = self._refs[ref_id]
            if rec.package_id == clean_pkg and (generation is None or rec.package_generation == generation):
                rec.revoked = True
                self._refs.pop(ref_id, None)
                removed += 1
        return removed

    def revoke_user_permission(
        self,
        user_id: str,
        *,
        package_id: str | None = None,
        session_id: str | None = None,
    ) -> int:
        """Invalidate references when a user permission is revoked."""
        clean_user = str(user_id or "").strip()
        clean_pkg = str(package_id).strip() if package_id is not None else None
        clean_session = str(session_id).strip() if session_id is not None else None
        removed = 0
        for ref_id in tuple(self._refs):
            rec = self._refs[ref_id]
            if rec.user_id != clean_user:
                continue
            if clean_pkg is not None and rec.package_id != clean_pkg:
                continue
            if clean_session is not None and rec.session_id != clean_session:
                continue
            rec.revoked = True
            self._refs.pop(ref_id, None)
            removed += 1
        return removed

    def active_ref_count(self) -> int:
        """Count currently live (non-expired, non-revoked) preview references."""
        self._prune()
        return len(self._refs)
