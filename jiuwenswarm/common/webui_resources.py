# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Wire contract for AgentServer-owned, capability-authorized WebUI files."""

from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

RESOURCE_PREFIX = "/extension-assets/_agent"
MAX_RESOURCE_BYTES = 1024 * 1024
MAX_RESOURCE_SET_BYTES = 4 * MAX_RESOURCE_BYTES
MAX_RESOURCE_FILES = 64
# Packaged static JS/CSS bundles (for example offline visualization libraries)
# may exceed 1 MiB. 5 MiB encodes to ~6.67 MiB in base64, which fits inside
# the 8 MiB AGENT_WS_MAX_MESSAGE_BYTES unary frame budget with envelope headroom.
MAX_STATIC_RESOURCE_BYTES = 5 * 1024 * 1024
MAX_STATIC_RESOURCE_BYTES_ENV = "JIUWENSWARM_WEBUI_MAX_STATIC_RESOURCE_BYTES"
STATIC_LARGE_ASSET_SUFFIXES = frozenset({".js", ".css"})
MAX_CONCURRENT_READ_BYTES = 16 * 1024 * 1024
# Frontend i18n keys (webui.* in the web locale files) for resource limit errors.
DETAIL_KEY_RESOURCE_LIMIT_EXCEEDED = "webui.resourceLimitExceeded"
DETAIL_KEY_RESOURCE_LIMIT_EXCEEDED_UNNAMED = "webui.resourceLimitExceededUnnamed"
DETAIL_KEY_RESOURCE_DIRECTORY_LIMIT_EXCEEDED = "webui.resourceDirectoryLimitExceeded"
RESOURCE_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
}


def format_byte_limit(num_bytes: int) -> str:
    """Format a byte count concisely for diagnostics and user messages."""
    if num_bytes >= 1024 * 1024 and num_bytes % (1024 * 1024) == 0:
        return f"{num_bytes // (1024 * 1024)} MiB"
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MiB"
    if num_bytes >= 1024 and num_bytes % 1024 == 0:
        return f"{num_bytes // 1024} KiB"
    return f"{num_bytes} bytes"


def static_resource_limit_bytes() -> int:
    """Return the configured per-file cap for packaged static JS/CSS assets."""
    raw = os.environ.get(MAX_STATIC_RESOURCE_BYTES_ENV, "").strip()
    if not raw:
        return MAX_STATIC_RESOURCE_BYTES
    try:
        configured = int(raw)
    except ValueError:
        return MAX_STATIC_RESOURCE_BYTES
    return max(MAX_RESOURCE_BYTES, min(configured, MAX_STATIC_RESOURCE_BYTES))


def max_resource_bytes_for_path(path: str, *, static_asset: bool = False) -> int:
    """Return the single-file byte limit for a resource path."""
    if static_asset and PurePosixPath(path).suffix.lower() in STATIC_LARGE_ASSET_SUFFIXES:
        return static_resource_limit_bytes()
    return MAX_RESOURCE_BYTES


class WebUIResourceLimitError(ValueError):
    """Raised when a WebUI static asset or generated directory exceeds its byte quota."""

    def __init__(
        self,
        *,
        relative_path: str,
        actual_bytes: int,
        limit_bytes: int,
        scope: str = "resource_file",
        suggestion: str = "",
    ) -> None:
        self.relative_path = relative_path
        self.actual_bytes = actual_bytes
        self.limit_bytes = limit_bytes
        self.scope = scope
        self.suggestion = suggestion or (
            "Split the bundle into smaller chunks or reduce asset size."
            if scope != "resource_directory"
            else "Reduce the total generated output size or move large static scripts into package assets/."
        )
        super().__init__(self.user_message())

    @property
    def detail_key(self) -> str:
        """Return the frontend i18n key describing this limit error."""
        if self.scope == "resource_directory":
            return DETAIL_KEY_RESOURCE_DIRECTORY_LIMIT_EXCEEDED
        if not self.relative_path:
            return DETAIL_KEY_RESOURCE_LIMIT_EXCEEDED_UNNAMED
        return DETAIL_KEY_RESOURCE_LIMIT_EXCEEDED

    def detail_params(self) -> dict[str, str | int]:
        """Return interpolation parameters for ``detail_key`` without URLs, tokens, or local paths."""
        return {
            "path": self.relative_path,
            "actual_bytes": self.actual_bytes,
            "limit_bytes": self.limit_bytes,
            "limit": format_byte_limit(self.limit_bytes),
            "scope": self.scope,
        }

    def user_message(self) -> str:
        """Return a safe user-facing explanation without URLs, tokens, or local paths."""
        limit_label = format_byte_limit(self.limit_bytes)
        if self.scope == "resource_directory":
            return (
                f"WebUI resource directory exceeds {limit_label} "
                f"({self.actual_bytes:,} bytes > {self.limit_bytes:,} bytes). "
                f"{self.suggestion}"
            )
        label = f"'{self.relative_path}' " if self.relative_path else ""
        return (
            f"WebUI resource {label}exceeds {limit_label} "
            f"({self.actual_bytes:,} bytes > {self.limit_bytes:,} bytes). "
            f"{self.suggestion}"
        )


@dataclass(frozen=True, slots=True)
class WebUIResourceDiagnostic:
    """Install-time or development diagnostic for an oversized packaged WebUI asset."""

    relative_path: str
    actual_bytes: int
    limit_bytes: int
    suggestion: str
    message: str


def inspect_package_static_assets(package_root: Path) -> list[WebUIResourceDiagnostic]:
    """Scan a package's assets/ directory and report any static files exceeding limits."""
    assets_root = package_root / "assets"
    if assets_root.is_symlink() or not assets_root.is_dir():
        return []
    diagnostics: list[WebUIResourceDiagnostic] = []
    resolved_root = assets_root.resolve()
    for path in sorted(assets_root.rglob("*")):
        if path.is_symlink() or path.is_dir():
            continue
        try:
            resolved = path.resolve()
            if not resolved.is_relative_to(resolved_root):
                continue
            relative = resource_path(path.relative_to(assets_root).as_posix())
            size = path.stat().st_size
        except (ValueError, OSError):
            continue
        limit = max_resource_bytes_for_path(relative, static_asset=True)
        if size > limit:
            error = WebUIResourceLimitError(
                relative_path=relative,
                actual_bytes=size,
                limit_bytes=limit,
                scope="static_asset",
            )
            diagnostics.append(
                WebUIResourceDiagnostic(
                    relative_path=relative,
                    actual_bytes=size,
                    limit_bytes=limit,
                    suggestion=error.suggestion,
                    message=error.user_message(),
                )
            )
    return diagnostics


def resource_path(value: str) -> str:
    """Validate one canonical relative resource path without filesystem guessing."""
    if not isinstance(value, str) or not value or len(value) > 512:
        raise ValueError("Invalid WebUI resource path")
    if re.fullmatch(r"[A-Za-z0-9._/-]+", value) is None:
        raise ValueError("Invalid WebUI resource path")
    for part in value.split("/"):
        if part in ("", ".", "..") or part.endswith("."):
            raise ValueError("Invalid WebUI resource path")
        if re.fullmatch(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part, re.I):
            raise ValueError("Invalid WebUI resource path")
    if PurePosixPath(value).suffix.lower() not in RESOURCE_MIME_TYPES:
        raise ValueError("Invalid WebUI resource path")
    return value


def encode_resource_route(user_id: str, session_id: str, connection_id: str) -> str:
    """Encode routing facts; the separate random resource ID grants access."""
    raw = json.dumps([user_id, session_id, connection_id], ensure_ascii=False, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_resource_route(value: str) -> tuple[str, str, str]:
    """Reject malformed and noncanonical routing information before E2A dispatch."""
    if not isinstance(value, str) or len(value) > 4096 or re.fullmatch(r"[A-Za-z0-9_-]+", value) is None:
        raise ValueError("Invalid WebUI resource route")
    try:
        parts = json.loads(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True))
    except ValueError as exc:
        raise ValueError("Invalid WebUI resource route") from exc
    if not isinstance(parts, list) or len(parts) != 3:
        raise ValueError("Invalid WebUI resource route")
    if any(not isinstance(part, str) or len(part) > 512 for part in parts):
        raise ValueError("Invalid WebUI resource route")
    if bool(parts[1]) == bool(parts[2]) or encode_resource_route(*parts) != value:
        raise ValueError("Invalid WebUI resource route")
    return parts[0], parts[1], parts[2]
