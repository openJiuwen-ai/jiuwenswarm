# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""MCP credential layer.

The complexity of MCPs is the **credential acquisition strategy**, not the
transport. Three kinds exist:

  * none        — free-connect remote MCP (notion/supabase...); no-op.
  * token       — static token the user supplies; injected into env/headers/url
                  ``${VAR}`` placeholders (tianyancha/gildata/gmail/jira...).
  * cli_oauth   — the CLI binary manages its own OAuth (feishu/dingtalk...);
                  delegated to ``CliDriver`` (form C).
  * oauth       — the host implements OAuth Authorization Code + PKCE and
                  stores the exchanged tokens (Canva).

This module provides the shared primitives the ``token`` strategy builds on:
placeholder detection, a persistent ``CredentialStore``, and
``resolve_placeholders``. The actual ``CredentialProvider`` abstraction (one
subclass per kind) wraps these; see ``connect_mcp`` for the dispatch point.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import platform
import re
import subprocess
from pathlib import Path
from typing import Any

from jiuwenswarm.common.config_persistence import atomic_write
from jiuwenswarm.common.paths import get_workspace_dir
from jiuwenswarm.common.workspace_secrets import WorkspaceSecret

from jiuwenswarm.server.runtime.mcp.paths import (
    load_json,
    package_roots,
    resolve_mcp_workspace_dir,
)
from jiuwenswarm.server.runtime.mcp.package_manifest import (
    McpPackageManifest,
    resolve_mcp_package,
)

logger = logging.getLogger(__name__)

_PLACEHOLDER_RE = re.compile(r"\$\{(\w+)\}")
_load_json = load_json

# Read-only compatibility for the legacy v1 envelope.
_KEY_INFO = b"jiuwenswarm-mcp-credential-v1"
_FALLBACK_MACHINE_ID = "unknown-machine-id"
_FALLBACK_USER_SID = "unknown-user-sid"


def _read_windows_machine_guid() -> str:
    """Read HKLM\\SOFTWARE\\Microsoft\\Cryptography\\MachineGuid via winreg."""
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            value, _ = winreg.QueryValueEx(key, "MachineGuid")
            return str(value).strip()
    except (OSError, ImportError):
        return ""


def _get_machine_id() -> str:
    """Reproduce the machine identifier used by legacy v1 files, including its fallback."""
    try:
        if os.name == "nt":
            mid = _read_windows_machine_guid()
            if mid:
                return mid
        elif platform.system() == "Darwin":
            r = subprocess.run(
                ["/usr/sbin/ioreg", "-d2", "-c", "IOPlatformExpertDevice"],
                capture_output=True, text=True, timeout=2,
                # macOS tools emit UTF-8. Without an explicit codec a decode
                # error happens in the reader thread, stdout comes back empty
                # and the machine id silently falls back to a constant.
                encoding="utf-8", errors="replace",
            )
            for line in r.stdout.splitlines():
                if "IOPlatformUUID" in line:
                    parts = line.split('"')
                    if len(parts) >= 4 and parts[3]:
                        return parts[3]
        else:
            for p in ("/etc/machine-id", "/proc/sys/kernel/random/boot_id"):
                fp = Path(p)
                if fp.is_file():
                    mid = fp.read_text(encoding="utf-8", errors="replace").strip()
                    if mid:
                        return mid
    except (OSError, subprocess.SubprocessError):
        pass
    return _FALLBACK_MACHINE_ID


def _get_user_sid() -> str:
    """Per-user identifier for cross-user isolation (Windows DOMAIN\\USER, Unix
    uid+user). Falls back to a constant; never raises."""
    try:
        if os.name == "nt":
            domain = os.environ.get("USERDOMAIN", "")
            user = os.environ.get("USERNAME", "")
            if user:
                return f"{domain}\\{user}" if domain else user
        uid = os.getuid() if hasattr(os, "getuid") else ""
        user = os.environ.get("USER", "")
        if uid or user:
            return f"{uid}:{user}"
    except OSError:
        pass
    return _FALLBACK_USER_SID


def _derive_legacy_key(salt: bytes) -> bytes:
    """Derive a 256-bit AES key via HKDF-SHA256 from machine+user identity and
    a per-file salt. ``salt`` doubles as the AEAD associated data so a swapped
    salt from another file breaks decryption."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    ikm = (_get_machine_id() + "|" + _get_user_sid()).encode("utf-8", "replace")
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=salt, info=_KEY_INFO,
    ).derive(ikm)


def _decrypt_legacy_payload(blob: dict[str, Any]) -> dict[str, str]:
    """Read v1 credentials solely for migration. Never overwrite unreadable data."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = base64.b64decode(blob["salt"], validate=True)
    nonce = base64.b64decode(blob["nonce"], validate=True)
    ct = base64.b64decode(blob["ct"], validate=True)
    plaintext = AESGCM(_derive_legacy_key(salt)).decrypt(nonce, ct, associated_data=salt)
    return json.loads(plaintext)


def _mcp_root() -> Path:
    return resolve_mcp_workspace_dir(get_workspace_dir) / "mcp"


def _packages_dir() -> Path:
    return _mcp_root() / "mcp_builtins"


def _resolve_package(name: str) -> McpPackageManifest | None:
    return resolve_mcp_package(
        str(name or "").strip(), *package_roots(_mcp_root(), _packages_dir())
    )


def _load_mcp_cfg(name: str) -> dict[str, Any] | None:
    """Return the manifest-declared MCP server configuration."""
    package = _resolve_package(name)
    return dict(package.server_config) if package and package.server_config else None

# credential kinds (see module docstring)
KIND_NONE = "none"
KIND_TOKEN = "token"
KIND_CLI_OAUTH = "cli_oauth"
KIND_OAUTH = "oauth"


def extract_placeholders(mcp_cfg: dict[str, Any] | None) -> set[str]:
    """Collect all ``${VAR}`` placeholder names from a server cfg's
    env/headers/url (and any nested values).

    Returns the set of bare variable names (e.g. ``{"TIANYANCHA_API_KEY"}``).
    Used by :func:`detect_credential_kind` to decide ``token`` vs ``none``.
    """
    found: set[str] = set()
    if not mcp_cfg:
        return found
    for key in ("env", "headers", "staticEnv"):
        val = mcp_cfg.get(key)
        if isinstance(val, dict):
            for v in val.values():
                if isinstance(v, str):
                    found.update(m.group(1) for m in _PLACEHOLDER_RE.finditer(v))
    url = mcp_cfg.get("url")
    if isinstance(url, str):
        found.update(m.group(1) for m in _PLACEHOLDER_RE.finditer(url))
    args = mcp_cfg.get("args")
    if isinstance(args, list):
        for a in args:
            if isinstance(a, str):
                found.update(m.group(1) for m in _PLACEHOLDER_RE.finditer(a))
    return found


def load_token_schema(name: str) -> dict[str, Any] | None:
    """Read an MCP's ``token-schema.json`` (skill-only MCPs).

    Used by MCPs that have no mcp.json (e.g. ctrip-wendao, netease-mail): they
    declare required API tokens via a token-schema.json instead of ``${VAR}``
    placeholders in mcp.json. Returns the parsed schema
    ({title, docUrl, fields:[{key,label,type,required,...}]}) or None.
    """
    package = _resolve_package(name)
    if package is None or package.credentials_file is None:
        return None
    raw = load_json(package.credentials_file)
    if not raw or not isinstance(raw.get("fields"), list):
        return None
    return raw


def required_tokens_from_schema(name: str) -> list[str]:
    """Extract required field keys from token-schema.json (in declaration order)."""
    schema = load_token_schema(name)
    if not schema:
        return []
    return [str(f["key"]) for f in schema["fields"]
            if isinstance(f, dict) and f.get("required") and f.get("key")]


def build_credentials_prompt(name: str, missing_tokens: list[str]) -> dict[str, Any]:
    """Build the ``credentials_required`` payload for the frontend.

    Reads token-schema.json (when present) and attaches the doc/apply link
    (``docUrl`` + ``docLabel``) plus per-field render hints (label, placeholder,
    input type) so the credentials modal can show a "go apply for a token" link
    and field-level guidance instead of bare env-var keys.

    Falls back to a minimal payload (only required_tokens + credential_kind)
    when the MCP has no schema — form-B MCPs whose placeholders come from
    mcp.json without a schema still work, the modal just renders bare keys.
    """
    n = str(name or "").strip()
    base: dict[str, Any] = {
        "credentials_required": True,
        "required_tokens": list(missing_tokens),
        "credential_kind": KIND_TOKEN,
    }
    schema = load_token_schema(n)
    if not schema:
        return base
    if schema.get("title"):
        base["title"] = schema["title"]
    if schema.get("description"):
        base["description"] = schema["description"]
    if schema.get("docUrl"):
        base["doc_url"] = schema["docUrl"]
    if schema.get("docLabel"):
        base["doc_label"] = schema["docLabel"]
    # 隐式授权提示（如百度网盘官方授权，redirect_uri=oob 跳 login_success#access_token=...）。
    # oauthDocUrl 指向厂商文档页而非固定授权直链——百度个人体验密钥（client_id）会不定期
    # 变更，固定直链会失效（设计文档风险 #1）；桌面端（Electron）抓取该文档页 HTML 实时
    # 提取当前授权链接后开窗截取 token（一键授权）；Web 端受同源策略限制读不到跨域跳转，
    # 仍走手动粘贴，前端按是否具备 captureOAuthToken 桥能力自行降级。
    if schema.get("oauthDocUrl"):
        base["oauth_doc_url"] = schema["oauthDocUrl"]
    if schema.get("oauthSuccessPrefix"):
        base["oauth_success_prefix"] = schema["oauthSuccessPrefix"]
    # Per-field render hints for the missing tokens only (already-provisioned
    # fields don't need an input). Keyed by field key for frontend lookup.
    fields_by_key: dict[str, dict[str, Any]] = {}
    for f in schema.get("fields", []):
        if not isinstance(f, dict):
            continue
        key = str(f.get("key") or "").strip()
        if not key or key not in missing_tokens:
            continue
        fields_by_key[key] = {
            k: f[k] for k in ("label", "placeholder", "type", "description")
            if f.get(k)
        }
    if fields_by_key:
        base["fields"] = fields_by_key
    return base


def detect_credential_kind(name: str) -> str:
    """Return the credential strategy explicitly declared by the manifest."""
    n = str(name or "").strip()
    if not n:
        return KIND_NONE
    package = _resolve_package(n)
    if package is None:
        return KIND_NONE
    if package.credentials_type == "cli-oauth":
        return KIND_CLI_OAUTH
    if package.credentials_type == "oauth":
        return KIND_OAUTH
    if package.credentials_type == "token":
        return KIND_TOKEN
    return KIND_NONE


def host_oauth_auth(binding: dict[str, str], headers: dict[str, str] | None = None):
    """Expose request-time host OAuth through the existing credential provider."""
    from jiuwenswarm.server.runtime.mcp.oauth_flow import HostOAuthAuth
    return HostOAuthAuth(binding, headers)


class CredentialStore:
    """One path-bound vault record per connector, with a JSON string reference."""

    def __init__(self, *, workspace_dir: Path | None = None) -> None:
        self._workspace = (
            workspace_dir
            if workspace_dir is not None
            else resolve_mcp_workspace_dir(get_workspace_dir)
        )
        self._root = self._workspace / "mcp" / "credentials"
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)

    @property
    def workspace_dir(self) -> Path:
        """Return the workspace owning this credential store."""
        return self._workspace

    def grant_lock_path(self, name: str) -> Path:
        """Use the validated credential path for cross-process coordination."""
        return self._path(name).with_suffix(".json.lock")

    def _path(self, name: str) -> Path:
        connector_name = str(name or "").strip()
        if (
            not connector_name
            or connector_name in {".", ".."}
            or any(char in connector_name for char in "/\\:")
        ):
            raise ValueError("MCP credential name must be a single filename")
        path = self._root / f"{connector_name}.json"
        if path.is_symlink() or path.resolve().parent != self._root.resolve():
            raise ValueError("MCP credential path must stay inside its storage directory")
        return path

    @staticmethod
    def _read(
        path: Path, secret: WorkspaceSecret, *, for_write: bool = False,
    ) -> tuple[dict[str, str], bool]:
        """Return tokens and whether to publish a reference, under the record lock."""
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}, True
        legacy = not isinstance(data, str)
        if not legacy:
            if data != secret.reference:
                raise ValueError("Invalid MCP credential reference")
            raw = secret.read()
            if raw is None:
                raise ValueError("Missing MCP credential record")
            data = json.loads(raw)
        elif isinstance(data, dict) and "v" in data and "ct" in data:
            if data["v"] not in ("1", 1):
                raise ValueError("Unknown MCP credential format")
            try:
                data = _decrypt_legacy_payload(data)
            except Exception as exc:
                if not for_write:
                    raise
                # The v1 key follows machine+user identity, so a moved or damaged
                # envelope holds nothing recoverable. Let a save replace it instead
                # of blocking every later write; reads keep the file untouched.
                logger.warning(
                    "[mcp.credential] unreadable v1 envelope for %s (%s)", path, type(exc).__name__,
                )
                return {}, True
        if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
            raise ValueError("Invalid MCP credentials")
        return data, legacy

    @staticmethod
    def _save(path: Path, secret: WorkspaceSecret, data: dict[str, str], *, needs_reference: bool) -> None:
        reference = json.dumps(secret.reference).encode()
        secret.write(json.dumps(data, ensure_ascii=False).encode())
        if needs_reference:
            try:
                atomic_write(path, reference)
            except OSError:
                # A directory fsync can fail after replacement. Keep a published record.
                if not path.exists() or path.read_bytes() != reference:
                    secret.delete()
                raise

    def _load(self, name: str) -> dict[str, str]:
        path = self._path(name)
        if not path.is_file():
            return {}
        try:
            secret = WorkspaceSecret(path, "mcp_credentials")
            with secret.lock():
                if not path.is_file():
                    return {}
                data, needs_reference = self._read(path, secret)
                if needs_reference:
                    try:
                        self._save(path, secret, data, needs_reference=True)
                    except Exception as exc:
                        logger.warning("[mcp.credential] migration deferred (%s)", type(exc).__name__)
                return data
        except Exception as exc:
            logger.warning("[mcp.credential] credential read failed (%s)", type(exc).__name__)
            return {}

    def replace_all(self, name: str, data: dict[str, str]) -> None:
        """Atomically persist a complete grant; callers serialize updates."""
        path = self._path(name)
        try:
            secret = WorkspaceSecret(path, "mcp_credentials")
            with secret.lock():
                _, needs_reference = self._read(path, secret, for_write=True)
                self._save(
                    path, secret,
                    {str(key): str(value) for key, value in data.items()},
                    needs_reference=needs_reference,
                )
        except Exception as exc:
            logger.warning("[mcp.credential] failed to write %s (%s)", path, type(exc).__name__)
            raise RuntimeError("MCP credential storage unavailable") from exc

    def save_token(self, name: str, key: str, value: str) -> None:
        path = self._path(name)
        try:
            secret = WorkspaceSecret(path, "mcp_credentials")
            with secret.lock():
                data, needs_reference = self._read(path, secret, for_write=True)
                data[str(key)] = str(value)
                self._save(path, secret, data, needs_reference=needs_reference)
        except Exception as exc:
            logger.warning("[mcp.credential] failed to write %s (%s)", path, type(exc).__name__)
            raise RuntimeError("MCP credential storage unavailable") from exc

    def get_token(self, name: str, key: str) -> str | None:
        return self._load(name).get(str(key))

    def get_all(self, name: str) -> dict[str, str]:
        return self._load(name)

    def delete_mcp(self, name: str) -> None:
        path = self._path(name)
        secret = WorkspaceSecret(path, "mcp_credentials")
        with secret.lock():
            # Drop the reference first: a leftover record is unreachable, while a
            # leftover reference without its record blocks every later save.
            path.unlink(missing_ok=True)
            secret.delete()


# ---------------------------------------------------------------------------
# resolve_placeholders — substitute ${VAR} in an entry from the store.
# Handles env/headers/url/args and any other string fields. Missing tokens
# are left as-is (the caller decides whether to error or proceed).
# ---------------------------------------------------------------------------


def _substitute(value: str, tokens: dict[str, str]) -> str:
    def repl(m: re.Match) -> str:
        return tokens.get(m.group(1), m.group(0))

    return _PLACEHOLDER_RE.sub(repl, value)


def _resolve_node(node: Any, tokens: dict[str, str]) -> Any:
    if isinstance(node, str):
        return _substitute(node, tokens)
    if isinstance(node, dict):
        return {k: _resolve_node(v, tokens) for k, v in node.items()}
    if isinstance(node, list):
        return [_resolve_node(v, tokens) for v in node]
    return node


def resolve_placeholders(entry: dict[str, Any], store: CredentialStore, name: str | None = None) -> dict[str, Any]:
    """Return a copy of ``entry`` with all ``${VAR}`` replaced from the store.

    ``name`` (the MCP name) selects which stored tokens apply; defaults to
    ``entry["name"]``. Missing tokens leave the placeholder literal so callers
    can detect un-provisioned MCPs.
    """
    n = name or str(entry.get("name", "")).strip()
    tokens = store.get_all(n) if n else {}
    return _resolve_node(entry, tokens)  # type: ignore[return-value]


__all__ = [
    "CredentialStore",
    "detect_credential_kind",
    "extract_placeholders",
    "load_token_schema",
    "required_tokens_from_schema",
    "build_credentials_prompt",
    "resolve_placeholders",
    "KIND_NONE",
    "KIND_TOKEN",
    "KIND_CLI_OAUTH",
    "KIND_OAUTH",
]


# --------------------------------------------------------------------------- #
# common 注入点自注册：import 即注册，供 common 经
# ``common.external_providers.provider("mcp_credential")`` 反向取用（分层规则 R1）。
# --------------------------------------------------------------------------- #
def _register_common_provider() -> None:
    import sys

    from e2a.provider_domains import PROVIDER_DOMAIN_MCP_CREDENTIAL

    from jiuwenswarm.common.external_providers import register

    register(PROVIDER_DOMAIN_MCP_CREDENTIAL, sys.modules[__name__])


_register_common_provider()
