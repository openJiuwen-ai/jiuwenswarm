# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WebSocket connection admission shared by both AgentServer WS entries (S1).

- Instance credential: ``WS_AUTH_TOKEN`` env var or generated token under data-root
  ``auth/`` (POSIX 0600 / Windows current-user ACL via ``icacls``; broken files fail closed).
- ``security.ws_auth.mode`` (``strict`` / ``loopback-exempt`` / ``disabled``): explicit config
  applies to both ports; unset defaults per listener bind host with drift warning.
- Pre-upgrade HTTP 401 ``WS_AUTH_FAILED`` for legacy and modern ``websockets`` APIs.
- Same-port bootstrap ``GET /ws/auth/session`` (status query + Bearer-to-cookie exchange).
"""

from __future__ import annotations

import asyncio
import csv
import hmac
import inspect
import ipaddress
import json
import logging
import os
import secrets
import subprocess
import time
import weakref
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agent_gateway.common.security.ws_origin import (
    get_header_value,
    is_allowed_browser_origin,
)

logger = logging.getLogger(__name__)

WS_AUTH_TOKEN_ENV = "WS_AUTH_TOKEN"
WS_AUTH_MODES = ("strict", "loopback-exempt", "disabled")

AUTH_SESSION_PATH = "/ws/auth/session"
SESSION_COOKIE_NAME = "jiuwen_ws_session"
SESSION_COOKIE_PATH = "/ws"
SESSION_TTL_SECONDS = 3600

BOOTSTRAP_MAX_ATTEMPTS_PER_WINDOW = 5
BOOTSTRAP_STATUS_MAX_ATTEMPTS_PER_WINDOW = 60
BOOTSTRAP_WINDOW_SECONDS = 60.0
_BOOTSTRAP_WINDOW_MAX_KEYS = 4096

ROTATED_CLOSE_CODE = 4001
ROTATED_CLOSE_REASON = "credential rotated"

# secrets.token_urlsafe(16) encodes 128 bits in 22 characters; generation
# uses 32 bytes (256 bits) so generated tokens always exceed the floor.
MIN_GENERATED_TOKEN_CHARS = 22

_PROXY_HEADER_NAMES = (
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
)
_LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})

_WS_AUTH_FAILED_BODY = b"WS_AUTH_FAILED\n"


# ---------------------------------------------------------------------------
# Mode resolution
# ---------------------------------------------------------------------------


def default_mode_for_bind_host(host: str | None) -> str:
    """Return ``loopback-exempt`` for loopback binds, else ``strict``."""
    text = str(host or "").strip().strip("[]").lower()
    return "loopback-exempt" if text in _LOOPBACK_NAMES else "strict"


def resolve_ws_auth_mode(section: Any, bind_host: str | None) -> str:
    """Resolve ``security.ws_auth.mode`` or fall back to bind-host default; raise if invalid."""
    raw = None
    if isinstance(section, dict):
        ws_auth_section = section.get("ws_auth")
        if isinstance(ws_auth_section, dict):
            raw = ws_auth_section.get("mode")
    text = str(raw or "").strip().lower()
    if not text:
        return default_mode_for_bind_host(bind_host)
    if text not in WS_AUTH_MODES:
        raise ValueError(f"security.ws_auth.mode must be one of {WS_AUTH_MODES}, got {raw!r}")
    return text


def load_security_config_section() -> dict[str, Any]:
    """Read the ``security`` section of config.yaml for mode resolution.

    Read failures fall back to the bind-host default instead of ``disabled``:
    an unreadable config never widens access by itself.
    """
    try:
        from jiuwenswarm.common.config import get_config

        section = (get_config() or {}).get("security")
    except Exception:
        logger.warning(
            "[WsAuth] 读取 security.ws_auth 配置失败，按监听地址默认模式处理",
            exc_info=True,
        )
        return {}
    return section if isinstance(section, dict) else {}


# ---------------------------------------------------------------------------
# Instance credential
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CredentialSnapshot:
    """Resolved instance credential state for admission decisions."""

    status: str  # "ok" or "unavailable"
    token: str | None = None
    source: str | None = None  # "env" or "file"
    error: str | None = None


def instance_credential_path() -> Path:
    """Return the system-state file holding the instance credential.

    System state stays at the data root (``auth/`` is machine-scoped per the
    workspace layout rules) and never enters the shared ``profile/`` volume.
    """
    from jiuwenswarm.common.paths import get_user_workspace_dir

    return get_user_workspace_dir() / "auth" / "ws_instance_token.json"


def _credential_unavailable(error: str) -> CredentialSnapshot:
    return CredentialSnapshot(status="unavailable", error=error)


def _run_quiet(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a Windows helper command without flashing a console or decode errors."""
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _current_windows_user_sid() -> str | None:
    """Resolve the current Windows account SID in a locale-independent way."""
    result = _run_quiet(["whoami", "/user", "/fo", "csv", "/nh"])
    if result.returncode != 0:
        return None
    for row in csv.reader(result.stdout.splitlines()):
        if len(row) >= 2 and row[1].strip().startswith("S-"):
            return row[1].strip()
    return None


def _restrict_credential_file_permissions(path: Path, fd: int | None = None) -> bool:
    """Restrict credential file access to the current account (0600 / icacls ACL)."""
    if os.name != "nt":
        try:
            os.fchmod(fd, 0o600) if (fd is not None and hasattr(os, "fchmod")) else os.chmod(path, 0o600)
            return True
        except OSError as exc:
            logger.warning("[WsAuth] 无法收紧凭据文件权限 path=%s err=%s", path, exc)
            return False
    try:
        sid = _current_windows_user_sid()
        if not sid:
            logger.warning("[WsAuth] 无法解析当前 Windows 用户 SID，未能收紧 ACL path=%s", path)
            return False
        result = _run_quiet(["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:F"])
        if result.returncode != 0:
            logger.warning("[WsAuth] 收紧凭据文件 Windows ACL 失败 path=%s rc=%s", path, result.returncode)
            return False
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("[WsAuth] 收紧凭据文件 Windows ACL 异常 path=%s err=%s", path, exc)
        return False


def _credential_payload(token: str) -> str:
    return json.dumps(
        {"token": token, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
        ensure_ascii=False,
    )


def _write_tightened_credential(fd: int, path: Path, token: str) -> None:
    """Tighten permissions before writing and fsyncing the credential JSON."""
    payload = _credential_payload(token)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        _restrict_credential_file_permissions(path, fd=handle.fileno())
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())


def _generate_credential_file(path: Path) -> str:
    """Create the credential file exclusively (O_CREAT|O_EXCL) and return token."""
    token = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_tightened_credential(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), path, token)
    return token


def _read_credential_file(path: Path) -> CredentialSnapshot:
    """Read an existing credential file, retrying a concurrent creation.

    A file that stays unreadable or invalid is reported as unavailable and is
    never silently regenerated; the error names the controlled fix (delete or
    repair the file, then restart) without echoing any value.
    """
    last_error = ""
    for _ in range(20):
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            # Vanished between the exists check and the read: let the caller
            # retry creation on the next attempt.
            return _credential_unavailable(f"credential file vanished while reading: {path}")
        except OSError as exc:
            return _credential_unavailable(
                f"credential file is not readable: {path} ({exc}); "
                "fix the file permissions or delete it and restart"
            )
        try:
            data = json.loads(raw)
            token = data.get("token") if isinstance(data, dict) else None
            if not isinstance(token, str) or not token.strip():
                raise ValueError("missing or empty token field")
            return CredentialSnapshot(status="ok", token=token, source="file")
        except (ValueError, TypeError, AttributeError) as exc:
            # A concurrent creator may not have flushed yet; a genuinely
            # broken file keeps failing and is never regenerated in place.
            last_error = str(exc)
            time.sleep(0.05)
    return _credential_unavailable(
        f"credential file is invalid: {path} ({last_error or 'unparsable content'}); "
        "delete the file or repair it manually, then restart the service"
    )


def load_instance_credential(
    env: dict[str, str] | None = None,
    path: Path | None = None,
) -> CredentialSnapshot:
    """Load or create the instance credential.

    Priority: the deployment-provided ``WS_AUTH_TOKEN`` environment variable,
    then the system-state credential file (created atomically on first start,
    POSIX 0600 on Unix and current-user-only ACL via ``icacls`` on Windows; if
    Windows ACL tightening fails, a warning is logged). An existing file that
    is unreadable or corrupt fails closed with an actionable error instead of
    being regenerated.

    Args:
        env: Environment mapping; defaults to ``os.environ``.
        path: Credential file path; defaults to :func:`instance_credential_path`.

    Returns:
        The resolved :class:`CredentialSnapshot`.
    """
    source_env = os.environ if env is None else env
    provided = str(source_env.get(WS_AUTH_TOKEN_ENV) or "").strip()
    if provided:
        if len(provided) < MIN_GENERATED_TOKEN_CHARS:
            logger.warning(
                "[WsAuth] WS_AUTH_TOKEN 较短（不足 128 位熵），建议使用更长的部署凭据"
            )
        return CredentialSnapshot(status="ok", token=provided, source="env")

    target = instance_credential_path() if path is None else path
    try:
        exists = target.exists()
    except OSError:
        exists = False
    if not exists:
        try:
            token = _generate_credential_file(target)
            return CredentialSnapshot(status="ok", token=token, source="file")
        except FileExistsError:
            # Concurrent start: the winner already created the file; reuse it.
            pass
        except OSError as exc:
            return _credential_unavailable(
                f"cannot create the credential file: {target} ({exc}); "
                "check the data root permissions"
            )
    return _read_credential_file(target)


def write_rotated_credential(path: Path, token: str) -> None:
    """Atomically replace the credential file with a rotated token."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        _write_tightened_credential(os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), tmp_path, token)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Handshake input helpers (websockets 12-15 legacy + modern APIs)
# ---------------------------------------------------------------------------


def extract_handshake_peer(args: tuple[Any, ...]) -> Any:
    """Return the real transport peer from modern ``process_request`` args.

    The modern API calls ``process_request(connection, request)``; the legacy
    API only receives ``(path, headers)`` and cannot see the peer, so entries
    pass the protocol's ``remote_address`` explicitly in that case.
    """
    if args and not isinstance(args[0], str):
        return getattr(args[0], "remote_address", None)
    return None


def is_loopback_peer(peer: Any) -> bool | None:
    """Classify a transport peer as loopback; ``None`` means unknown.

    ``None`` (unknown source) must be treated as non-exempt by callers: an
    unconfirmable topology never receives the loopback exemption.
    """
    host = None
    if isinstance(peer, (tuple, list)) and peer:
        host = peer[0]
    if isinstance(host, (bytes, bytearray)):
        try:
            host = host.decode("utf-8", "replace")
        except Exception:
            host = None
    text = str(host or "").strip().strip("[]").lower()
    if not text:
        return None
    if text in _LOOPBACK_NAMES:
        return True
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return address.is_loopback


def peer_has_proxy_headers(headers: Any) -> bool:
    """Return whether any proxy hop header is present on the handshake.

    Proxy headers cancel the loopback exemption; their absence alone never
    proves a direct connection (a remote peer without proxy headers is simply
    a remote peer and still requires a credential).
    """
    return any(get_header_value(headers, name) is not None for name in _PROXY_HEADER_NAMES)


def extract_bearer_token(headers: Any) -> str | None:
    """Return the ``Authorization: Bearer`` credential from handshake headers."""
    value = get_header_value(headers, "Authorization")
    if not value:
        return None
    parts = value.strip().split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        token = parts[1].strip()
        return token or None
    return None


def extract_session_cookie(headers: Any) -> str | None:
    """Return the bootstrap session cookie value from handshake headers."""
    raw = get_header_value(headers, "Cookie")
    if not raw:
        return None
    for part in str(raw).split(";"):
        name, separator, value = part.strip().partition("=")
        if separator and name == SESSION_COOKIE_NAME and value.strip():
            return value.strip()
    return None


def _split_host_header(value: str) -> tuple[str, int | None]:
    text = value.strip().lower()
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        port = int(rest[1:]) if rest.startswith(":") and rest[1:].isdecimal() else None
        return host, port
    name, _, port_text = text.partition(":")
    return name, int(port_text) if port_text.isdecimal() else None


def origin_matches_host(source: str, host_header: str) -> bool:
    """Return whether an Origin/Referer URL points at the request's Host."""
    try:
        parsed = urlsplit(source)
    except ValueError:
        return False
    origin_host = (parsed.hostname or "").lower()
    if not origin_host:
        return False
    origin_port = parsed.port or (443 if parsed.scheme in {"https", "wss"} else 80)
    host_name, host_port = _split_host_header(host_header)
    if origin_host != (host_name or ""):
        return False
    return host_port is None or origin_port == host_port


def cookie_origin_trusted(headers: Any) -> bool:
    """Return whether a cookie-carrying handshake presents a trusted Origin.

    Browsers always send ``Origin`` on WebSocket handshakes; a session cookie
    is only honored for the same origin that exchanged the credential at the
    bootstrap endpoint, or for an origin on the deployment allowlist.
    """
    origin = get_header_value(headers, "Origin")
    if not origin:
        # Non-browser clients must use the Authorization header instead.
        return False
    host_header = get_header_value(headers, "Host") or ""
    if host_header and origin_matches_host(origin, host_header):
        return True
    return is_allowed_browser_origin(origin)


# ---------------------------------------------------------------------------
# Admission decision
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AdmissionDecision:
    """Outcome of one handshake admission evaluation."""

    allowed: bool
    reason: str
    credential_authenticated: bool = False


def evaluate_admission(
    *,
    mode: str,
    credential: CredentialSnapshot,
    peer_loopback: bool | None,
    proxy_present: bool,
    bearer_token: str | None,
    session_cookie: str | None,
    session_valid: bool,
) -> AdmissionDecision:
    """Evaluate the S1 admission matrix for one handshake."""
    if mode == "disabled":
        # Explicit operator choice only; never reached by automatic fallback.
        return AdmissionDecision(allowed=True, reason="disabled")
    if mode == "loopback-exempt" and not proxy_present and peer_loopback is True:
        return AdmissionDecision(allowed=True, reason="loopback_exempt")
    if credential.status != "ok" or not credential.token:
        return AdmissionDecision(allowed=False, reason="credential_unavailable")
    if bearer_token is not None:
        if hmac.compare_digest(bearer_token, credential.token):
            return AdmissionDecision(allowed=True, reason="bearer", credential_authenticated=True)
        return AdmissionDecision(allowed=False, reason="invalid_credential")
    if session_cookie is not None:
        if session_valid:
            return AdmissionDecision(
                allowed=True, reason="session_cookie", credential_authenticated=True
            )
        return AdmissionDecision(allowed=False, reason="session_invalid")
    return AdmissionDecision(allowed=False, reason="missing_credential")


# ---------------------------------------------------------------------------
# HTTP response builders (legacy tuple vs modern websockets.http11.Response)
# ---------------------------------------------------------------------------


def build_http_response(
    args: tuple[Any, ...],
    status: HTTPStatus,
    headers: list[tuple[str, str]],
    body: bytes,
) -> Any:
    """Build a pre-upgrade HTTP response for both ``process_request`` APIs."""
    if args and not isinstance(args[0], str):
        from websockets.datastructures import Headers
        from websockets.http11 import Response

        return Response(status.value, status.phrase, Headers(headers), body)
    return status, headers, body


def unauthorized_auth_response(args: tuple[Any, ...]) -> Any:
    """Build the HTTP 401 ``WS_AUTH_FAILED`` rejection, mirroring the 403 builder."""
    return build_http_response(
        args,
        HTTPStatus.UNAUTHORIZED,
        [
            ("Content-Type", "text/plain; charset=utf-8"),
            ("Content-Length", str(len(_WS_AUTH_FAILED_BODY))),
            ("Cache-Control", "no-store"),
        ],
        _WS_AUTH_FAILED_BODY,
    )


# ---------------------------------------------------------------------------
# Shared state: sessions, bootstrap rate limiting, credential rotation
# ---------------------------------------------------------------------------


class WsAuthState:
    """Process-wide admission state owned by both WS entries.

    Holds the resolved mode and credential snapshot, the bootstrap session
    table, per-peer bootstrap attempt windows and the registry of connections
    that authenticated with a credential (closed on rotation).
    """

    def __init__(self) -> None:
        self.mode: str | None = None
        self._modes_by_class: dict[str, str] = {}
        self._entry_modes: dict[str, str] = {}
        self.credential: CredentialSnapshot | None = None
        self.generation: int = 0
        self._sessions: dict[str, float] = {}
        self._bootstrap_windows: dict[str, tuple[float, int]] = {}
        self._status_windows: dict[str, tuple[float, int]] = {}
        self._authenticated_conns: "weakref.WeakSet[Any]" = weakref.WeakSet()

    # -- startup ------------------------------------------------------------

    def ensure_mode(
        self, bind_host: str | None = None, *, entry: str | None = None
    ) -> str:
        """Resolve and cache the admission mode per bind-address class.

        When ``security.ws_auth.mode`` is explicitly configured, every bind
        class resolves to that same value. When unset, loopback and
        non-loopback listeners resolve their own defaults instead of letting
        the first-started entry overwrite the second. Invalid values raise.
        """
        bind_class = default_mode_for_bind_host(bind_host)
        if bind_class not in self._modes_by_class:
            self._modes_by_class[bind_class] = resolve_ws_auth_mode(
                load_security_config_section(), bind_host
            )
        resolved = self._modes_by_class[bind_class]
        if entry is not None:
            self._entry_modes[entry] = resolved
        if self.mode is None:
            self.mode = resolved
        return resolved

    def resolve_known_mode(
        self, entry: str | None = None, *, default: str = "strict"
    ) -> str:
        """Return the resolved mode for ``entry`` without loading config."""
        if entry is not None and entry in self._entry_modes:
            return self._entry_modes[entry]
        if self.mode is not None:
            return self.mode
        return default

    def mode_for_entry(self, entry: str | None = None) -> str:
        """Return the active mode for ``entry``, resolving once if needed."""
        if entry is not None and entry in self._entry_modes:
            return self._entry_modes[entry]
        if self.mode is not None:
            return self.mode
        return self.ensure_mode(entry=entry)

    def ensure_credential(self) -> CredentialSnapshot:
        """Load or create the instance credential once per process."""
        if self.credential is None:
            self.credential = load_instance_credential()
        return self.credential

    def ensure_startup_auth(self, bind_host: str | None, entry: str) -> str:
        """Validate mode and credential at listener startup and log guidance.

        Raises:
            ValueError: If ``security.ws_auth.mode`` is invalid; the listener
                must refuse to start.
        """
        mode = self.ensure_mode(bind_host, entry=entry)
        snapshot = self.ensure_credential()
        if len(set(self._entry_modes.values())) > 1:
            logger.warning(
                "[WsAuth] 监听入口按各自 bind_host 解析出不同默认准入模式：%s；"
                "如需统一策略，请显式配置 security.ws_auth.mode。",
                self._entry_modes,
            )
        logger.info(
            "[WsAuth] %s 连接准入已启用 mode=%s credential_source=%s credential_path=%s",
            entry,
            mode,
            snapshot.source or "unavailable",
            instance_credential_path(),
        )
        if snapshot.status != "ok":
            logger.error("[WsAuth] %s 实例凭据不可用：%s", entry, snapshot.error)
        else:
            logger.info(
                "[WsAuth] 实例凭据读取指引：通过环境变量 %s 提供的值生效；"
                "文件中的值仅供部署方受控读取（不打印到日志）。重置方式："
                "设置新的 %s 并重启，或停止服务后删除凭据文件再重启。",
                WS_AUTH_TOKEN_ENV,
                WS_AUTH_TOKEN_ENV,
            )
        if mode == "disabled":
            logger.warning(
                "[WsAuth] %s security.ws_auth.mode=disabled：WS 接口对所有客户端开放，"
                "存在未授权访问风险。此模式仅在运维显式配置时生效，异常时不会自动降级。"
                " WS admission is DISABLED: every client is accepted.",
                entry,
            )
        if default_mode_for_bind_host(bind_host) == "strict":
            logger.warning(
                "[WsAuth] %s 绑定非回环地址 %s：会话 Cookie 带 Secure 标记，浏览器仅在 HTTPS 下保存"
                "（直连 TLS 或由反向代理终止 TLS）。纯 HTTP 直连部署无法保存 Cookie，"
                "浏览器握手将因缺少凭据被拒绝（reason=missing_credential）；"
                "非浏览器客户端可改用 Authorization 头。",
                entry,
                bind_host or "(所有接口)",
            )
        return mode

    # -- bootstrap sessions -------------------------------------------------

    def is_bootstrap_rate_limited(
        self, peer_key: str, now: float | None = None
    ) -> bool:
        """Return whether ``peer_key`` has exhausted its failure budget."""
        current = time.time() if now is None else now
        entry = self._bootstrap_windows.get(peer_key)
        if entry is None:
            return False
        window_start, count = entry
        if current - window_start >= BOOTSTRAP_WINDOW_SECONDS:
            del self._bootstrap_windows[peer_key]
            return False
        return count >= BOOTSTRAP_MAX_ATTEMPTS_PER_WINDOW

    def _consume_window(
        self,
        windows: dict[str, tuple[float, int]],
        peer_key: str,
        limit: int,
        now: float | None = None,
    ) -> bool:
        current = time.time() if now is None else now
        window_start, count = windows.get(peer_key, (current, 0))
        if current - window_start >= BOOTSTRAP_WINDOW_SECONDS:
            window_start, count = current, 0
        count += 1
        windows[peer_key] = (window_start, count)
        if len(windows) > _BOOTSTRAP_WINDOW_MAX_KEYS:
            self._prune_windows(windows, current)
        return count <= limit

    def consume_bootstrap_attempt(self, peer_key: str, now: float | None = None) -> bool:
        """Record one failed bootstrap attempt and return whether within budget."""
        return self._consume_window(
            self._bootstrap_windows, peer_key, BOOTSTRAP_MAX_ATTEMPTS_PER_WINDOW, now
        )

    def consume_status_attempt(self, peer_key: str, now: float | None = None) -> bool:
        """Record one bootstrap status query and return whether within budget."""
        return self._consume_window(
            self._status_windows, peer_key, BOOTSTRAP_STATUS_MAX_ATTEMPTS_PER_WINDOW, now
        )

    @staticmethod
    def _prune_windows(windows: dict[str, tuple[float, int]], now: float) -> None:
        expired = [
            key
            for key, (window_start, _count) in windows.items()
            if now - window_start >= BOOTSTRAP_WINDOW_SECONDS
        ]
        for key in expired:
            del windows[key]
        if len(windows) > _BOOTSTRAP_WINDOW_MAX_KEYS:
            for key in list(windows)[: len(windows) // 2]:
                del windows[key]

    def create_session(self, now: float | None = None) -> tuple[str, int]:
        """Issue a new bootstrap session id and its TTL."""
        self.purge_expired_sessions()
        session_id = secrets.token_urlsafe(32)
        self._sessions[session_id] = (time.time() if now is None else now) + SESSION_TTL_SECONDS
        return session_id, SESSION_TTL_SECONDS

    def session_remaining(self, session_id: str | None, now: float | None = None) -> int | None:
        """Return the remaining seconds of a live session, else ``None``."""
        if not session_id:
            return None
        expires = self._sessions.get(session_id)
        if expires is None:
            return None
        current = time.time() if now is None else now
        if current >= expires:
            return None
        return int(expires - current)

    def purge_expired_sessions(self, now: float | None = None) -> None:
        current = time.time() if now is None else now
        expired = [key for key, expires in self._sessions.items() if current >= expires]
        for key in expired:
            del self._sessions[key]

    def clear_sessions(self) -> None:
        """Invalidate every bootstrap session (credential rotation)."""
        self._sessions.clear()

    # -- credential rotation ------------------------------------------------

    def rotate_credential(self) -> CredentialSnapshot:
        """Rotate the file-backed credential, drop sessions, and close authenticated sockets."""
        snapshot = self.ensure_credential()
        if snapshot.status != "ok" or snapshot.source != "file":
            raise RuntimeError(
                "instance credential cannot be rotated: it is provided by "
                f"{WS_AUTH_TOKEN_ENV} or unavailable; update the environment or "
                "repair the credential file instead"
            )
        new_token = secrets.token_urlsafe(32)
        write_rotated_credential(instance_credential_path(), new_token)
        self.credential = CredentialSnapshot(status="ok", token=new_token, source="file")
        self.generation += 1
        self.clear_sessions()
        self.close_authenticated_connections()
        logger.info(
            "[WsAuth] 实例凭据已轮换 generation=%s；旧凭据与旧会话已失效，已要求存量连接重新认证",
            self.generation,
        )
        return self.credential

    # -- authenticated connection registry ----------------------------------

    def register_credential_connection(self, ws: Any) -> None:
        """Track a connection that authenticated with a credential or cookie.

        Exempt loopback connections are not tracked: they do not depend on the
        credential and survive rotation.
        """
        headers = getattr(ws, "request_headers", None)
        if headers is None:
            request = getattr(ws, "request", None)
            headers = getattr(request, "headers", None)
        if headers is None:
            return
        if extract_bearer_token(headers) is None and extract_session_cookie(headers) is None:
            return
        self._authenticated_conns.add(ws)

    def close_authenticated_connections(self) -> int:
        """Close every tracked credential-authenticated connection."""
        closed = 0
        for conn in list(self._authenticated_conns):
            closed += 1
            _close_ws_connection(conn)
        self._authenticated_conns.clear()
        return closed


def _close_ws_connection(ws: Any) -> None:
    """Best-effort close supporting both websockets API close signatures."""
    try:
        result = ws.close(ROTATED_CLOSE_CODE, ROTATED_CLOSE_REASON)
    except Exception:
        logger.debug("[WsAuth] closing a rotated connection failed", exc_info=True)
        return
    if inspect.isawaitable(result):
        try:
            asyncio.get_running_loop().create_task(result)
        except RuntimeError:
            result.close()


_STATE: WsAuthState | None = None


def get_ws_auth_state() -> WsAuthState:
    """Return the process-wide admission state, creating it on first use."""
    global _STATE
    if _STATE is None:
        _STATE = WsAuthState()
    return _STATE


def reset_ws_auth_state() -> None:
    """Drop the process-wide state (tests only)."""
    global _STATE
    _STATE = None


# ---------------------------------------------------------------------------
# Bootstrap endpoint (same-port plain HTTP on the WS listener)
# ---------------------------------------------------------------------------

_NO_STORE_HEADERS = ("Cache-Control", "no-store")


def _json_response(
    args: tuple[Any, ...],
    status: HTTPStatus,
    payload: dict[str, Any],
    extra_headers: list[tuple[str, str]] | None = None,
) -> Any:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers: list[tuple[str, str]] = [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Length", str(len(body))),
        _NO_STORE_HEADERS,
        ("Pragma", "no-cache"),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    return build_http_response(args, status, headers, body)


def _bootstrap_peer_key(peer: Any) -> str:
    loopback = is_loopback_peer(peer)
    if loopback is True:
        # Distinguish loopback callers by host and source port so one noisy
        # local process cannot exhaust the shared bucket and lock out others.
        if isinstance(peer, (tuple, list)) and len(peer) >= 2 and peer[1] is not None:
            return f"loopback:{peer[0]}:{peer[1]}"
        return "loopback"
    if isinstance(peer, (tuple, list)) and peer:
        return str(peer[0])
    return "unknown"


def _require_same_origin(headers: Any) -> bool:
    host_header = get_header_value(headers, "Host") or ""
    source = get_header_value(headers, "Origin") or get_header_value(headers, "Referer") or ""
    if not host_header or not source:
        return False
    return origin_matches_host(source, host_header)


def _status_origin_allowed(headers: Any) -> bool:
    """Validate Host and any present origin metadata on bootstrap status GETs.

    Browsers omit ``Origin`` on same-origin GET requests, so this requires
    ``Host`` and rejects mismatched ``Origin`` / ``Referer`` or non-same-origin
    ``Sec-Fetch-Site`` values without breaking same-origin no-referrer probes.
    """
    host_header = get_header_value(headers, "Host") or ""
    if not host_header:
        return False
    source = get_header_value(headers, "Origin") or get_header_value(headers, "Referer") or ""
    if source:
        return origin_matches_host(source, host_header)
    fetch_site = (get_header_value(headers, "Sec-Fetch-Site") or "").strip().lower()
    if fetch_site and fetch_site not in {"same-origin", "none"}:
        return False
    return True


def _status_origin_verified(headers: Any) -> bool:
    """Return whether the status query explicitly proved same-origin."""
    if _require_same_origin(headers):
        return True
    fetch_site = (get_header_value(headers, "Sec-Fetch-Site") or "").strip().lower()
    return bool(get_header_value(headers, "Host")) and fetch_site == "same-origin"


def _rate_limited_response(args: tuple[Any, ...]) -> Any:
    return _json_response(
        args,
        HTTPStatus.TOO_MANY_REQUESTS,
        {"ok": False, "error": "WS_AUTH_RATE_LIMITED"},
        [("Retry-After", str(int(BOOTSTRAP_WINDOW_SECONDS)))],
    )


def handle_auth_bootstrap(
    path: str,
    headers: Any,
    peer: Any,
    args: tuple[Any, ...],
    *,
    state: WsAuthState | None = None,
    entry: str | None = None,
) -> Any | None:
    """Serve ``GET /ws/auth/session`` status query or Bearer-to-cookie exchange."""
    if str(path or "").split("?", 1)[0] != AUTH_SESSION_PATH:
        return None
    active = state if state is not None else get_ws_auth_state()
    peer_key = _bootstrap_peer_key(peer)
    session_cookie = extract_session_cookie(headers)

    presented = extract_bearer_token(headers)
    if presented is None:
        if not active.consume_status_attempt(peer_key):
            logger.warning("[WsAuth] 引导状态接口限流 peer=%s", peer_key)
            return _rate_limited_response(args)
        if not _status_origin_allowed(headers):
            logger.warning("[WsAuth] 引导状态接口拒绝跨站或无 Host 请求 peer=%s", peer_key)
            return _json_response(args, HTTPStatus.FORBIDDEN, {"ok": False, "error": "WS_AUTH_FORBIDDEN"})
        mode = active.resolve_known_mode(entry, default="strict")
        requires = not evaluate_admission(
            mode=mode,
            credential=active.ensure_credential(),
            peer_loopback=is_loopback_peer(peer),
            proxy_present=peer_has_proxy_headers(headers),
            bearer_token=None,
            session_cookie=None,
            session_valid=False,
        ).allowed
        remaining = active.session_remaining(session_cookie)
        payload: dict[str, Any] = {
            "authenticated": remaining is not None,
            "auth_required": requires,
            "expires_in": remaining,
        }
        if _status_origin_verified(headers):
            payload["mode"] = mode
        return _json_response(args, HTTPStatus.OK, payload)

    if active.is_bootstrap_rate_limited(peer_key):
        logger.warning("[WsAuth] 引导接口限流 peer=%s", peer_key)
        return _rate_limited_response(args)
    if not _require_same_origin(headers):
        active.consume_bootstrap_attempt(peer_key)
        logger.warning("[WsAuth] 引导接口拒绝跨站请求 peer=%s", peer_key)
        return _json_response(args, HTTPStatus.FORBIDDEN, {"ok": False, "error": "WS_AUTH_FORBIDDEN"})

    snapshot = active.ensure_credential()
    if snapshot.status != "ok" or not snapshot.token:
        logger.error("[WsAuth] 引导接口不可用：%s", snapshot.error)
        return _json_response(args, HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "WS_AUTH_UNAVAILABLE"})
    if not hmac.compare_digest(presented, snapshot.token):
        active.consume_bootstrap_attempt(peer_key)
        logger.warning("[WsAuth] 引导接口凭据校验失败 peer=%s", peer_key)
        return _json_response(args, HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "WS_AUTH_FAILED"})

    session_id, ttl = active.create_session()
    cookie = (
        f"{SESSION_COOKIE_NAME}={session_id}; Path={SESSION_COOKIE_PATH}; HttpOnly; "
        f"Secure; SameSite=Strict; Max-Age={ttl}"
    )
    logger.info("[WsAuth] 引导接口签发会话 peer=%s ttl=%s", peer_key, ttl)
    return _json_response(args, HTTPStatus.OK, {"ok": True, "expires_in": ttl}, [("Set-Cookie", cookie)])


# ---------------------------------------------------------------------------
# Shared admission entry used by both WS listeners
# ---------------------------------------------------------------------------


def handshake_admission(
    path: str, request_headers: Any, peer: Any, args: tuple[Any, ...], *, entry: str
) -> Any | None:
    """Evaluate one pre-upgrade handshake through the shared S1 policy."""
    state = get_ws_auth_state()
    mode = state.mode_for_entry(entry)
    cookie = extract_session_cookie(request_headers)
    decision = evaluate_admission(
        mode=mode,
        credential=state.ensure_credential(),
        peer_loopback=is_loopback_peer(peer),
        proxy_present=peer_has_proxy_headers(request_headers),
        bearer_token=extract_bearer_token(request_headers),
        session_cookie=cookie,
        session_valid=cookie_origin_trusted(request_headers) and state.session_remaining(cookie) is not None,
    )
    if decision.allowed:
        if mode == "disabled":
            logger.warning("[WsAuth] %s mode=disabled 接受未认证连接 path=%s peer=%s", entry, path, peer)
        return None
    logger.warning("[WsAuth] %s 握手拒绝 path=%s peer=%s reason=%s", entry, path, peer, decision.reason)
    if decision.reason == "credential_unavailable":
        logger.error("[WsAuth] %s 凭据不可用导致拒绝：%s", entry, state.credential.error if state.credential else "")
    return unauthorized_auth_response(args)


def register_credential_connection(ws: Any) -> None:
    """Register a just-upgraded connection for rotation tracking (see state)."""
    get_ws_auth_state().register_credential_connection(ws)


def ensure_startup_auth(bind_host: str | None, entry: str) -> str:
    """Module-level startup validation (see :meth:`WsAuthState.ensure_startup_auth`)."""
    return get_ws_auth_state().ensure_startup_auth(bind_host, entry)
