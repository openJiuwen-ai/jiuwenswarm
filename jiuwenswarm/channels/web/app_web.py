# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Serve built frontend static files with optional reverse proxy.

Supports ``--dotenv <path>`` for multi-instance isolation.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import codecs
import errno
import hmac
import http.client
import io
import ipaddress
import json
import logging
import mimetypes
import os
import re
import select
import signal
import socket
import ssl
import sys
import threading
import time
from contextlib import closing, redirect_stdout
from dataclasses import asdict
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping
from urllib.parse import ParseResult, parse_qs, quote, unquote, urlencode, urlparse

# --- Early --dotenv parsing (before jiuwenswarm imports) ---
from jiuwenswarm.dotenv_early import parse_dotenv_early
parse_dotenv_early("jiuwenswarm-web")

# AgentServer HTTP bridge 基址解析与上传执行统一收口在 common/client 公共模块，
# 供 Web 静态服务 / IM 附件落盘钩子 / Web media.persist 大图分流共用（避免各处
# 重复推导）。此处保留私有别名兼容既有调用点，并 re-export 扩展点。
from jiuwenswarm.common.client.agent_http_bridge import (
    resolve_agent_http_base,
    resolve_agent_http_base_for_token,
    resolve_agent_upload_base,
    set_agent_http_base_resolver,  # noqa: F401  — re-exported 扩展点
)

_resolve_agent_http_base = resolve_agent_http_base
_resolve_agent_upload_base = resolve_agent_upload_base

from jiuwenswarm.channels.web.pane_logins import PaneLogins, PaneSuite  # noqa: E402
from jiuwenswarm.common.projectless_workspace import get_projectless_tasks_dir

if TYPE_CHECKING:
    from jiuwenswarm.channels.desktop.office_addins import OfficeAddins
    from jiuwenswarm.channels.web.share_image_export import (
        ShareImageExportManager,
        ShareImageRenderAuth,
    )


class _BadRequestError(ValueError):
    """Client-supplied input the web handler cannot process.

    Raised for values that must be rejected with ``400`` instead of letting the
    exception escape the request handler (which drops the connection without a
    response and logs a traceback for every malformed request).
    """


def _is_loopback_address(value: object) -> bool:
    """Return whether a peer address is a loopback IP literal."""
    if not isinstance(value, str):
        return False
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def _is_loopback_name(host: str) -> bool:
    """Return whether a bind or Host name is this machine only: ``localhost`` or a loopback IP literal."""
    return host == "localhost" or _is_loopback_address(host)


def _get_share_image_export_manager() -> ShareImageExportManager:
    """Forward to the gateway-owned singleton (shared job registry)."""
    from agent_gateway.channel_manager.web.share_image_export import (
        get_share_image_export_manager,
    )

    return get_share_image_export_manager()


def _canonicalized(path: Path) -> Path:
    """Resolve ``path``, degrading to lexical normalization on failure.

    ``Path.resolve(strict=False)`` needs no existing target but can still
    raise ``OSError`` (unreachable network/mapped drives, broken junctions on
    Windows) or ``RuntimeError`` (symlink loops). Startup must survive those:
    fall back to ``os.path.abspath`` — it still collapses ``..`` segments (one
    trigger of the allowlist asymmetry) — and log a warning; the remaining
    non-canonical forms (symlinks, drive-letter case) merely restore the old
    fail-closed behavior instead of breaking channel initialization.
    """
    try:
        return path.resolve()
    except (OSError, RuntimeError) as exc:
        logging.getLogger(__name__).warning(
            "Workspace path %s could not be resolved (%s); "
            "falling back to lexical normalization",
            path,
            exc,
        )
        return Path(os.path.abspath(path))


def _get_user_workspace_dir() -> Path:
    """Resolve the Web process workspace without importing the agent runtime.

    The returned path should be canonical (symlink/junction segments, ``..``
    segments and Windows drive-letter case are normalized): the file-api
    allowlist derives its roots (``auto-harness``, ``.organizations``) from
    this directory and compares them against ``Path.resolve()`` targets, so a
    non-canonical root would fail the lexical containment check and turn
    otherwise-readable workspace files into fail-closed 403s. Canonicalization
    never raises: see ``_canonicalized`` for the failure fallback.
    """
    configured = os.getenv("JIUWENSWARM_DATA_DIR", "").strip()
    if configured:
        return _canonicalized(Path(configured))
    user_home = os.getenv("JIUWENSWARM_HOME", "").strip()
    return _canonicalized((Path(user_home) if user_home else Path.home()) / ".jiuwenswarm")


def _profile_data_root() -> Path:
    """获取统一用户数据目录。"""
    return _get_user_workspace_dir() / "profile"


#: Startup gate hint: splash candidates and appearance providers (Gateway S_09 section 4);
#: answered locally because the page may load before the Gateway is up.
SPLASH_HINT_PATH = "/extension-splash/hint"
SERVICE_REQUESTS_PATH = "/ws/webui-service/requests"


def _splash_candidates() -> bool:
    """Whether an installed Gateway package may play a splash (Gateway S_09 section 4).

    Shares the Gateway's configuration, manifest rules and splash preferences; the browser still
    confirms with the Gateway once connected, so this only decides how long to wait.
    """
    try:
        from agent_gateway.extensions_v2.splash_hint import installed_splash_providers

        return bool(installed_splash_providers())
    except Exception:  # noqa: BLE001 - an unreadable install counts as none; the Gateway answer decides
        logging.getLogger(__name__).debug("splash hint unavailable", exc_info=True)
        return False


def _appearance_providers() -> bool:
    """Whether an installed Gateway package declares ``application.appearance`` (Gateway S_09 section 4).

    The startup gate waits for these packages to apply their appearance; like the splash hint this
    reads manifests only, and the browser still asks the Gateway once connected.
    """
    try:
        from agent_gateway.extensions_v2.splash_hint import installed_appearance_providers

        return bool(installed_appearance_providers())
    except Exception:  # noqa: BLE001 - an unreadable install counts as none; the Gateway answer decides
        logging.getLogger(__name__).debug("appearance hint unavailable", exc_info=True)
        return False


def _get_agent_root_dir() -> Path:
    # profile 契约：agent 子树挂 profile/agent（个人版 Web 进程无租户上下文，
    # 企业版用户面经 web-server 代理，不走本进程的这条链）。
    return _profile_data_root() / "agent"


def _get_agent_sessions_dir() -> Path:
    return _get_agent_root_dir() / "sessions"


def _get_logs_dir() -> Path:
    # The web process keeps its logs under the channel directory of the data root.
    from jiuwenswarm.common.paths import get_channel_logs_dir

    return get_channel_logs_dir() / "web"


# The logs panel of the web interface asks for its file by this path under the data directory.
# The place itself can be set in config.yaml (the ``dir`` of the channel log directory).
_LOGS_PANEL_PATH_PREFIX = "logs/channel/web/"


_agentcore_logging_lock = threading.Lock()
_agentcore_logging_configured = False


def _ensure_agentcore_logging() -> None:
    """Point openjiuwen's logs at ``logs/channel/web`` before this process first uses openjiuwen.

    Left alone, openjiuwen writes its first lines relative to the working
    directory of the process. The configuration is applied once per process.
    """
    global _agentcore_logging_configured
    with _agentcore_logging_lock:
        if _agentcore_logging_configured:
            return
        from jiuwenswarm.common.paths import get_channel_logs_dir
        from jiuwenswarm.common.utils import configure_openjiuwen_logging

        configure_openjiuwen_logging(get_channel_logs_dir() / "web", service="channel")
        _agentcore_logging_configured = True


def _get_ssl_verify() -> bool:
    """Load TLS policy only when a proxied HTTPS request needs it."""
    from jiuwenswarm.agents.harness.common.tools.ssl_config import get_ssl_verify

    return get_ssl_verify()


def _get_insecure_ssl_context() -> ssl.SSLContext:
    from jiuwenswarm.agents.harness.common.tools.ssl_config import (
        get_insecure_ssl_context,
    )

    return get_insecure_ssl_context()


def _format_ws_diagnostics(
    *parts: Mapping[str, Any] | None,
    **fields: Any,
) -> str:
    from agent_gateway.common.ws_diagnostics import format_ws_diagnostics

    return format_ws_diagnostics(*parts, **fields)


def _describe_ws_exception(exc: BaseException) -> dict[str, Any]:
    from agent_gateway.common.ws_diagnostics import describe_ws_exception

    return describe_ws_exception(exc)


def _parse_single_byte_range(
    range_header: str,
    file_size: int,
) -> tuple[int, int] | None:
    """Parse one HTTP byte range for the legacy local-download fallback.

    The AgentServer owns the same helper for its HTTP endpoint.  The Web static
    server still needs it when a single-user AgentServer is temporarily down
    and the verified shared-directory fallback serves the file itself.
    """
    if file_size == 0 or not range_header.startswith("bytes=") or "," in range_header:
        return None
    range_value = range_header[6:]
    if "-" not in range_value:
        return None
    start_text, end_text = range_value.split("-", 1)
    if not start_text:
        if not end_text.isascii() or not end_text.isdecimal():
            return None
        suffix_length = int(end_text)
        if suffix_length <= 0:
            return None
        return max(0, file_size - suffix_length), file_size - 1
    if not start_text.isascii() or not start_text.isdecimal():
        return None
    if end_text and (not end_text.isascii() or not end_text.isdecimal()):
        return None
    start = int(start_text)
    end = int(end_text) if end_text else file_size - 1
    if start >= file_size or end < start:
        return None
    return start, min(end, file_size - 1)


# Upper bound for `/file-api/file-content` reads.  The endpoint used to slurp
# the whole file into memory (raw bytes + decoded str + re-encoded body) with
# no size check, so previewing a large workspace artifact or polling a
# long-running log peaked at several times the file size per request and
# could OOM the backend.  Text preview beyond this bound has little
# interactive value; download (`/file-api/download`, streamed) covers it.
MAX_FILE_CONTENT_BYTES = 10 * 1024 * 1024


def _decode_bytes_auto(raw_data: bytes, errors: str = "strict") -> tuple[str, str]:
    """Decode raw bytes with charset detection plus CJK fallbacks.

    Shared by the whole-file and tail reads of ``/file-api/file-content`` so
    both paths get identical encoding behaviour.  ``errors`` is forwarded to
    ``bytes.decode``; tail reads pass ``"replace"`` because the window may
    start mid-character even after line alignment.

    When detection and every CJK fallback fail, this raises ``OSError``;
    the file-content handler classifies it as HTTP 500 (content
    undecodable), distinct from explicit ``encoding`` failures which
    surface as HTTP 400 ``invalid_encoding``.
    """
    import charset_normalizer

    detected = charset_normalizer.from_bytes(raw_data).best()
    if detected is None:
        detected_encoding = "utf-8"
    else:
        detected_encoding = detected.encoding or "utf-8"
    try:
        return raw_data.decode(detected_encoding, errors), detected_encoding
    except (UnicodeDecodeError, LookupError) as decode_exc:
        for try_encoding in ["gbk", "gb2312", "big5", "shift_jis", "euc_kr"]:
            try:
                return raw_data.decode(try_encoding, errors), try_encoding
            except (UnicodeDecodeError, LookupError):
                continue
        raise OSError("Unable to decode file with any known encoding") from decode_exc


_TEXTUAL_MIME_TYPES = frozenset(
    {
        "application/javascript",
        "application/json",
        "application/xhtml+xml",
        "application/xml",
        "application/x-ndjson",
    }
)
_TEXTUAL_EXTENSION_MIME_TYPES = {
    ".conf": "text/plain",
    ".csv": "text/csv",
    ".htm": "text/html",
    ".html": "text/html",
    ".ini": "text/plain",
    ".js": "text/javascript",
    ".json": "application/json",
    ".jsonl": "application/x-ndjson",
    ".log": "text/plain",
    ".markdown": "text/markdown",
    ".md": "text/markdown",
    ".mdx": "text/markdown",
    ".mjs": "text/javascript",
    ".ndjson": "application/x-ndjson",
    ".py": "text/plain",
    ".text": "text/plain",
    ".ts": "text/plain",
    ".tsx": "text/plain",
    ".txt": "text/plain",
    ".yaml": "text/yaml",
    ".yml": "text/yaml",
}
_TEXT_CHARSET_READ_BYTES = 65536


def _is_textual_mime_type(mime_type: str) -> bool:
    """Return whether a browser decodes this payload with a text charset."""
    normalized = mime_type.split(";", 1)[0].strip().lower()
    return (
        normalized.startswith("text/")
        or normalized in _TEXTUAL_MIME_TYPES
        or normalized.endswith(("+json", "+xml"))
    )


def _guess_text_charset(file_path: Path) -> str:
    """Sniff a text artifact's charset from its BOM or complete UTF-8 bytes.

    Artifacts are written as UTF-8, but a workspace can still hold legacy GBK
    files. ``gb18030`` is a superset of GBK/GB2312, so one fallback decodes
    both. The UTF-8 check is incremental so large files stay bounded in memory;
    scanning the complete file avoids treating an ASCII-only prefix as evidence
    that the rest of a legacy file is UTF-8. An incomplete UTF-8 sequence at EOF
    is tolerated because an artifact may still be in the process of being written.
    """
    try:
        with file_path.open("rb") as file_obj:
            prefix = file_obj.read(4)
            if prefix.startswith(codecs.BOM_UTF8):
                return "utf-8"
            if prefix.startswith(codecs.BOM_UTF16_LE):
                return "utf-16le"
            if prefix.startswith(codecs.BOM_UTF16_BE):
                return "utf-16be"

            file_obj.seek(0)
            decoder = codecs.getincrementaldecoder("utf-8")()
            while True:
                chunk = file_obj.read(_TEXT_CHARSET_READ_BYTES)
                if not chunk:
                    break
                decoder.decode(chunk, final=False)
            # Keep a partial trailing character buffered: it must not change
            # the charset of an otherwise valid UTF-8 document.
    except OSError:
        return "utf-8"
    except UnicodeDecodeError:
        return "gb18030"
    return "utf-8"


def _declared_mime_type(
    mime_type: str, file_path: Path, file_name: str | None = None,
) -> str:
    """Return the MIME type a raw file response declares, before its charset.

    ``mimetypes.guess_type`` follows the platform table (the Windows registry
    can override it), while the extension table below is what the response
    actually declares. Security headers must use this same result: otherwise a
    platform guess that differs from the declared type would serve an
    executable document without the sandboxing CSP.
    """
    return _TEXTUAL_EXTENSION_MIME_TYPES.get(
        Path(file_name or file_path.name).suffix.lower(), mime_type
    )


def _text_content_type(
    mime_type: str, file_path: Path, file_name: str | None = None,
) -> str:
    """Declare the charset of a text artifact served to a browser.

    ``/file-api/download`` and ``/file-api/raw-file`` are navigated directly by
    the desktop built-in browser and by artifact HTML preview iframes.  A text
    response without ``charset`` is decoded with the browser default instead of
    the artifact's own encoding, so Chinese artifacts render as mojibake.
    """
    normalized_mime_type = _declared_mime_type(mime_type, file_path, file_name)
    if not _is_textual_mime_type(normalized_mime_type):
        return mime_type
    return f"{normalized_mime_type}; charset={_guess_text_charset(file_path)}"


def _get_agent_teams_root() -> Path:
    """Return the team state root without importing the agent runtime.

    profile 契约：.agent_teams 挂工作空间根（``<root>/profile/.agent_teams``），
    与 AgentServer 侧 ``configure_agent_teams_home(get_workspace_root_dir())``
    解析一致。The static server only performs bounded file operations
    under it, so importing OpenJiuwen solely to calculate the same path adds
    startup work without providing any Web-side behaviour.
    """
    return (_profile_data_root() / ".agent_teams").resolve()


def _get_package_dir() -> Path:
    """Get the jiuwenswarm/channels/web package directory."""
    # app_web.py is at jiuwenswarm/channels/web/app_web.py
    # So parent is jiuwenswarm/channels/web/
    return Path(__file__).resolve().parent


def _default_dist_dir() -> Path:
    """Return default dist directory for frontend static files.

    The version-controlled frontend build ships alongside the code in all
    three run modes, so the package-internal dist is the only correct
    source of truth:
    - source dev: <repo>/jiuwenswarm/channels/web/frontend/dist
      (overwritten by ``npm run build``, loaded live)
    - whl install: <site-packages>/jiuwenswarm/channels/web/frontend/dist
    - frozen exe: <_MEIPASS>/jiuwenswarm/channels/web/frontend/dist

    A user-data dist (e.g. ``~/.jiuwenswarm/channels/web/frontend/dist``)
    is never code, is not maintained by any build/upgrade flow, and once
    stale silently overrides the shipped version — causing the
    "backend upgraded but frontend still old" mismatch. Do not load it.
    """
    package_dir = _get_package_dir()
    dist_dir = package_dir / "frontend" / "dist"
    return dist_dir


def _normalize_lang_suffix(name: str) -> str:
    """将 xxxx_zh.MD / xxxx_en.MD 规范为 xxxx.MD（去除 _zh/_en 后缀）。"""
    stem, suffix = name.rpartition(".")[0], name.rpartition(".")[2]
    suffix_lower = suffix.lower()
    if suffix_lower in ("md", "mdx"):
        stem_lower = stem.lower()
        if stem_lower.endswith("_zh"):
            stem = stem[:-3]
        elif stem_lower.endswith("_en"):
            stem = stem[:-3]
    return f"{stem}.{suffix}" if stem else name


def _generate_agent_data() -> None:
    """Generate agent/workspace/agent-data.json from agent tree."""
    agent_root = (_profile_data_root() / "agent").resolve()
    workspace_root = (agent_root / "workspace").resolve()
    output_path = (workspace_root / "agent-data.json").resolve()
    root_folder_key = "__root__"

    if not agent_root.exists():
        raise FileNotFoundError("agent directory not found")
    if not agent_root.is_dir():
        raise NotADirectoryError("agent is not a directory")

    folder_data: dict[str, list[dict[str, str | bool]]] = {}
    seen_paths: dict[str, set[str]] = {}  # folder_key -> normalized paths，用于去重
    for entry in sorted(workspace_root.rglob("*")):
        if not entry.is_file() or entry.name.startswith("."):
            continue
        # Skip files in hidden directories (e.g., .agent_history)
        if any(part.startswith(".") for part in entry.relative_to(workspace_root).parts):
            continue
        relative_folder_path = entry.parent.relative_to(agent_root).as_posix()
        folder_key = root_folder_key if relative_folder_path == "." else relative_folder_path

        display_name = _normalize_lang_suffix(entry.name)
        display_path = (
            f"agent/{relative_folder_path}/{display_name}".replace("/.", "/").replace("//", "/")
            if relative_folder_path != "."
            else f"agent/{display_name}"
        )
        seen = seen_paths.setdefault(folder_key, set())
        if display_path in seen:
            continue  # 同一文件夹内 _zh 与 _en 并存时只保留先出现的
        seen.add(display_path)

        folder_data.setdefault(folder_key, []).append(
            {
                "name": display_name,
                "path": display_path,
                "isMarkdown": entry.suffix.lower() in {".md", ".mdx"},
            }
        )

    sorted_folder_data = {
        folder_key: sorted(files, key=lambda item: item["path"])
        for folder_key, files in sorted(folder_data.items(), key=lambda item: item[0])
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(sorted_folder_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _uses_agentos_routing() -> bool:
    """Whether this static service is paired with an AgentOS Gateway.

    The static server owns no per-user route context.  Its historical local
    file APIs are therefore valid only for the shared-directory deployment;
    in AgentOS they must never silently read the Gateway deployment directory.
    """
    try:
        from jiuwenswarm.common.config import get_config_raw

        gateway = (get_config_raw() or {}).get("gateway") or {}
        client = gateway.get("agent_client") or {}
        return str(client.get("type") or "").strip().lower() == "agentos_router"
    except Exception:  # noqa: BLE001
        return False


def _runtime_web_transport() -> str:
    """WEB_TRANSPORT 优先；没写时企业版 http，个人版 websocket。"""
    from jiuwenswarm.enterprise import is_enterprise

    value = (os.getenv("WEB_TRANSPORT") or "").strip().lower()
    if value in {"http", "a2"}:
        return "http"
    if value in {"websocket", "ws"}:
        return "websocket"
    return "http" if is_enterprise() else "websocket"


def _runtime_web_request_timeout_seconds() -> str:
    """Only inject decimal seconds that fit in a browser timer."""
    raw = os.getenv("WEB_REQUEST_TIMEOUT_SECONDS", "").strip()
    if raw:
        if re.fullmatch(r"[0-9]{1,7}", raw) and 0 < int(raw) <= 2_147_483:
            return raw
        logging.getLogger(__name__).warning("Invalid WEB_REQUEST_TIMEOUT_SECONDS, using 60 seconds")
    return "60"


def _inject_user_web_runtime_config(document: str) -> str:
    from jiuwenswarm.enterprise import is_enterprise
    from jiuwenswarm.enterprise.capabilities.workspace.quota import (
        is_workspace_quota_enabled,
    )

    edition = "enterprise" if is_enterprise() else "personal"
    login_auth_simulate = (os.getenv("LOGIN_AUTH_SIMULATE") or "").strip().lower() or "true"
    if login_auth_simulate not in {"true", "false"}:
        raise ValueError("LOGIN_AUTH_SIMULATE must be true or false")
    return (
        document.replace("__JIUWENSWARM_EDITION_VALUE__", edition)
        .replace("__JIUWEN_WEB_TRANSPORT_VALUE__", _runtime_web_transport())
        .replace("__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS_VALUE__", _runtime_web_request_timeout_seconds())
        .replace("__JIUWEN_LOGIN_AUTH_SIMULATE_VALUE__", login_auth_simulate)
        .replace("__JIUWEN_IFRAME_HOST_ISOLATION_VALUE__", str(edition == "personal").lower())
        .replace(
            "__WORKSPACE_QUOTA_ENABLED_VALUE__",
            "true" if is_workspace_quota_enabled() else "false",
        )
    )


_AUTH_SESSION_COOKIE = "jiuwenswarm_auth"
# Login session ids are URL-safe tokens; anything else could not be relayed as a header value.
_AUTH_SESSION_PATTERN = re.compile(r"[A-Za-z0-9_.~-]+")


class _WebHTTPServer(ThreadingHTTPServer):
    """Threading HTTP server with a larger listen backlog for concurrent web clients."""

    request_queue_size = max(128, ThreadingHTTPServer.request_queue_size)


class _SpaStaticHandler(SimpleHTTPRequestHandler):
    """Static file handler with SPA fallback to index.html."""

    _CHAT_STREAM_ROUTES = frozenset({
        "/api/v1/chat/completions",
        "/api/v1/chat/send",
        "/api/v1/chat/resume",
    })
    _CHAT_STREAM_TIMEOUT = 360

    _TOP_LEVEL_DOCUMENT_CSP = "frame-ancestors 'none'"
    builtin_conflicts: tuple[dict[str, str], ...] = ()
    _EMBEDDABLE_DOCUMENT_CSP = "sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads"
    _RECOVERY_DOCUMENT_CSP = (
        "sandbox allow-scripts allow-same-origin allow-modals; default-src 'none'; "
        "script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
        "frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
    )
    _SYSTEM_PLUGIN_RECOVERY_PATH = "/system-plugin-recovery"
    _SYSTEM_PLUGIN_RECOVERY_ROUTES = {
        "",
        "/",
        "/endpoint",
        "/proxy",
        "/api/history",
        "/api/preview",
        "/api/restore",
    }
    _REMOTE_RECOVERY_PASSWORD_ENV = "JIUWENSWARM_REMOTE_RECOVERY_PASSWORD"

    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".mjs": "text/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".svg": "image/svg+xml",
        ".wasm": "application/wasm",
    }

    api_target = ""
    ws_target = ""
    ws_disable_compress = False
    vite_managed = False
    # (projects.json mtime, resolved project_dir list)
    _registered_project_dir_cache: tuple[float, list[Path]] | None = None

    # --- 桌面对话页面限制: 启动 token + HttpOnly Cookie ---
    # 仅保护 SPA 文档入口; 静态资源/API/WS 保持原有访问规则。
    # 桌面窗口首次导航经 ?dt=<token> 换取 HttpOnly Cookie。
    # 源码 web 模式不设置该值, 行为与之前完全一致。
    desktop_token = ""
    # Cookie 名按端口区分: 同 host 多桌面实例(端口偏移)互不覆盖。
    desktop_cookie_name = "__wsdt"
    _DESKTOP_TOKEN_QUERY_PARAM = "dt"
    # Set only in desktop mode, where the office add-in routes exist.
    office_addins: OfficeAddins | None = None
    _OFFICE_ADDINS_PATH = "/desktop-api/office-addins"
    # The desktop window's login and the task panes' connections that borrow it.
    pane_logins = PaneLogins()
    # The desktop window's gateway connection; its other sockets (code mode's git watch) carry no login.
    _GATEWAY_WS_PATHS = frozenset({"/ws", "/ws/gateway"})
    # The app_ids Office and WPS task panes pass on /ws (gatewayClient.ts -> profile.json).
    _OFFICE_PANE_APP_IDS = frozenset({"office_powerpoint", "office_word", "office_excel"})

    project_root = _get_user_workspace_dir()
    workspace_root = _get_agent_root_dir()
    agent_teams_root = _get_agent_teams_root()
    logs_root = _get_logs_dir()
    auto_harness_root = project_root / "auto-harness"
    # Team-organization summaries live under <home>/.organizations, outside
    # .agent_teams. Without this root, a delivered group attachment 403s and
    # the chat card labels the existing file expired.
    organizations_root = project_root / ".organizations"
    # Projectless tasks (no bound project_dir) write their generated media under
    # <Documents>/JiuwenSwarm/<date>/chat-<n>/outputs/, outside workspace_root —
    # without this, any @-referenced or inline-rendered media from a projectless
    # task 403s here even though the file exists.
    projectless_tasks_root = get_projectless_tasks_dir()
    logger = logging.getLogger(__name__)

    _HOP_BY_HOP_HEADERS = {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
    _UNTRUSTED_FORWARDED_HOST_HEADERS = {
        "forwarded",
        "x-forwarded-host",
        "x-forwarded-server",
        "x-jiuwenswarm-original-host",
        "x-original-host",
    }
    # Raw file responses may carry user or model generated documents. These
    # types execute script when a browser opens them as a document in this
    # origin, so they receive a sandboxing CSP in addition to ``nosniff``.
    _DOCUMENT_MIME_TYPES = frozenset(
        {
            "text/html",
            "application/xhtml+xml",
            "image/svg+xml",
            "text/xml",
            "application/xml",
        }
    )
    # Loopback names are treated as one origin: the Vite dev proxy forwards
    # ``localhost:5173`` requests with ``changeOrigin`` to the Web server.
    _LOOPBACK_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})
    # Same environment key the gateway uses for its own handshake check, so a
    # single deployment setting covers both hops. The "none" entry only matters
    # to the gateway: this proxy already allows clients without an Origin.
    _WS_ALLOWED_ORIGIN_HOSTS_ENV = "JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS"
    _WS_LOG_MAX_CHARS = 2000
    _HTTP_PROXY_TIMEOUT = 30
    _SHARE_IMAGE_UPLOAD_IDLE_TIMEOUT = 60 * 60
    # Idle timeout while draining a request body we are about to reject. A
    # client that announces a large Content-Length and then stalls must not
    # hold the per-connection thread in a blocking read forever.
    _REJECTED_UPLOAD_DRAIN_IDLE_TIMEOUT = 30.0
    _HTTP_PROXY_CHUNK_BYTES = 64 * 1024
    _WS_CONNECT_TIMEOUT = 10
    _WS_HANDSHAKE_TIMEOUT = 10
    _WS_SELECT_TIMEOUT = 60
    # 隧道向浏览器回写时的最长等待。浏览器在渲染大段历史时会短暂停止读取
    # socket（远程访问尤其明显），内核发送缓冲满后 send 返回 EAGAIN；这只是
    # 接收端背压，不是对端已死。1 秒即判死会把正在回放的历史和 config.get
    # 响应一起丢掉，因此这里给足 30 秒，只有持续无法写入才关闭隧道。
    _WS_WRITE_STALL_TIMEOUT = 30.0
    _WS_RECV_BUFFER = 65536
    _WS_HANDSHAKE_MAX_SIZE = 65536
    _WS_HANDSHAKE_RECV_SIZE = 4096
    _DEFAULT_HTTPS_PORT = 443
    _DEFAULT_HTTP_PORT = 80

    def guess_type(self, path: str) -> str:
        suffix = Path(path).suffix.lower()
        if suffix in self.extensions_map:
            return self.extensions_map[suffix]

        guessed, _ = mimetypes.guess_type(path)
        if guessed:
            return guessed

        return "application/octet-stream"

    class _WsTextFrameParser:
        """Parse websocket text frames from a byte stream."""

        def __init__(self) -> None:
            self._buffer = bytearray()
            self._fragmented_text = bytearray()
            self._awaiting_continuation = False

        def feed(self, data: bytes) -> list[str]:
            self._buffer.extend(data)
            messages: list[str] = []
            while True:
                if len(self._buffer) < 2:
                    break

                first = self._buffer[0]
                second = self._buffer[1]
                fin = bool(first & 0x80)
                rsv = first & 0x70
                opcode = first & 0x0F
                masked = bool(second & 0x80)
                payload_len = second & 0x7F
                idx = 2

                if payload_len == 126:
                    if len(self._buffer) < idx + 2:
                        break
                    payload_len = int.from_bytes(self._buffer[idx:idx + 2], "big")
                    idx += 2
                elif payload_len == 127:
                    if len(self._buffer) < idx + 8:
                        break
                    payload_len = int.from_bytes(self._buffer[idx:idx + 8], "big")
                    idx += 8

                mask_key = b""
                if masked:
                    if len(self._buffer) < idx + 4:
                        break
                    mask_key = bytes(self._buffer[idx:idx + 4])
                    idx += 4

                frame_end = idx + payload_len
                if len(self._buffer) < frame_end:
                    break

                payload = bytes(self._buffer[idx:frame_end])
                del self._buffer[:frame_end]

                if masked:
                    payload = bytes(
                        b ^ mask_key[i % 4]
                        for i, b in enumerate(payload)
                    )

                if rsv:
                    continue

                if opcode in (0x8, 0x9, 0xA):
                    continue

                if opcode == 0x1:
                    if fin:
                        messages.append(payload.decode("utf-8", errors="replace"))
                    else:
                        self._fragmented_text = bytearray(payload)
                        self._awaiting_continuation = True
                    continue

                if opcode == 0x0 and self._awaiting_continuation:
                    self._fragmented_text.extend(payload)
                    if fin:
                        messages.append(
                            bytes(self._fragmented_text).decode("utf-8", errors="replace")
                        )
                        self._fragmented_text.clear()
                        self._awaiting_continuation = False
                    continue

                if opcode == 0x2:
                    self._fragmented_text.clear()
                    self._awaiting_continuation = False
                    continue

                self._fragmented_text.clear()
                self._awaiting_continuation = False

            return messages

    @classmethod
    def _truncate_for_ws_log(cls, text: str) -> str:
        if len(text) <= cls._WS_LOG_MAX_CHARS:
            return text
        return f"{text[:cls._WS_LOG_MAX_CHARS]}...<truncated:{len(text) - cls._WS_LOG_MAX_CHARS}>"

    @classmethod
    def _format_ws_part(cls, value: Any) -> str:
        if isinstance(value, str):
            return cls._truncate_for_ws_log(value)
        try:
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except TypeError:
            text = str(value)
        return cls._truncate_for_ws_log(text)

    def _log_ws_business_message(self, direction: str, raw_message: str) -> None:
        try:
            payload = json.loads(raw_message)
        except json.JSONDecodeError:
            return
        if not isinstance(payload, dict):
            return

        msg_type = payload.get("type")
        if msg_type == "req":
            self.logger.info(
                "[ws][%s][req] id=%s method=%s params=%s",
                direction,
                self._format_ws_part(payload.get("id")),
                self._format_ws_part(payload.get("method")),
                self._format_ws_part(payload.get("params")),
            )
            return
        if msg_type == "res":
            self.logger.info(
                "[ws][%s][res] id=%s ok=%s payload=%s error=%s code=%s",
                direction,
                self._format_ws_part(payload.get("id")),
                self._format_ws_part(payload.get("ok")),
                self._format_ws_part(payload.get("payload")),
                self._format_ws_part(payload.get("error")),
                self._format_ws_part(payload.get("code")),
            )
            return
        if msg_type == "event":
            self.logger.info(
                "[ws][%s][event] event=%s seq=%s stream_id=%s payload=%s",
                direction,
                self._format_ws_part(payload.get("event")),
                self._format_ws_part(payload.get("seq")),
                self._format_ws_part(payload.get("stream_id")),
                self._format_ws_part(payload.get("payload")),
            )

    def _is_api_route(self) -> bool:
        return urlparse(self.path).path.startswith("/api")

    def _is_extension_asset_route(self) -> bool:
        # Gateway extension package assets live on the same WebChannel as /api.
        return urlparse(self.path).path.startswith("/extension-assets/")

    def _is_extension_transfer_route(self) -> bool:
        # Gateway file import and export (S_10 sections 6 and 7); the Gateway's tickets decide access.
        return urlparse(self.path).path.startswith(("/extension-uploads/", "/extension-downloads/"))

    def _is_ws_route(self) -> bool:
        return urlparse(self.path).path.startswith("/ws")

    def _is_file_api_route(self) -> bool:
        return urlparse(self.path).path.startswith("/file-api/")

    def _is_share_api_route(self) -> bool:
        return urlparse(self.path).path.startswith("/share-api/")

    def _is_skill_sync_route(self) -> bool:
        return urlparse(self.path).path.startswith("/skill-sync/")

    def _is_websocket_upgrade(self) -> bool:
        upgrade = self.headers.get("Upgrade", "")
        connection = self.headers.get("Connection", "")
        return "websocket" in upgrade.lower() and "upgrade" in connection.lower()

    @staticmethod
    def _is_malformed_raw_host(raw_host: str) -> bool:
        """Return whether a raw Host header value is unusable before parsing."""
        if not raw_host or len(raw_host) > 512:
            return True
        if not raw_host.isascii() or raw_host.endswith(":"):
            return True
        has_control_character = any(
            character.isspace() or ord(character) < 32 or ord(character) == 127
            for character in raw_host
        )
        if has_control_character:
            return True
        return any(
            separator in raw_host
            for separator in ("/", "\\", "?", "#", "@", ",")
        )

    @staticmethod
    def _has_unexpected_host_parts(parsed_url: ParseResult, *, allow_root_path: bool = False) -> bool:
        """Check for credentials and components outside an authority."""
        if parsed_url.username is not None or parsed_url.password is not None:
            return True
        allowed_paths = ("", "/") if allow_root_path else ("",)
        return parsed_url.path not in allowed_paths or any((parsed_url.params, parsed_url.query, parsed_url.fragment))

    def _clean_outer_host(self) -> str | None:
        """Return one canonical browser-facing Host value for proxying."""
        host_values = self.headers.get_all("Host") or []
        if len(host_values) != 1:
            return None
        raw_host = str(host_values[0] or "").strip()
        if self._is_malformed_raw_host(raw_host):
            return None
        try:
            parsed_host = urlparse(f"//{raw_host}")
            hostname = parsed_host.hostname
            port = parsed_host.port
        except ValueError:
            return None
        if hostname is None or self._has_unexpected_host_parts(parsed_host):
            return None
        normalized_hostname = hostname.lower().rstrip(".")
        if (
            not normalized_hostname
            or not normalized_hostname.isascii()
            or "%" in normalized_hostname
        ):
            return None
        if ":" in normalized_hostname:
            normalized_host = f"[{normalized_hostname}]"
        else:
            if re.fullmatch(r"[a-z0-9._-]+", normalized_hostname) is None:
                return None
            normalized_host = normalized_hostname
        if port is not None:
            normalized_host = f"{normalized_host}:{port}"
        return normalized_host

    def _write_proxy_error(self, status: int, error: str) -> None:
        """Write a non-cacheable JSON proxy rejection."""
        data = json.dumps(
            {"error": error, "code": "BAD_PROXY_REQUEST"},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _proxy_http(
        self, *, target: str | None = None, path: str | None = None,
        stream_sse: bool = False,
        stream_body: bool = False, upstream_host: str | None = None,
        omit_request_headers: frozenset[str] = frozenset(),
        stream_response: bool = False,
    ) -> None:
        outer_host = self._clean_outer_host()
        if outer_host is None:
            self._write_proxy_error(400, "invalid Host header")
            return
        parsed = urlparse(target or self.api_target)
        if parsed.scheme == "https":
            ssl_ctx = None if _get_ssl_verify() else _get_insecure_ssl_context()
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                parsed.hostname,
                parsed.port or self._DEFAULT_HTTPS_PORT,
                timeout=self._HTTP_PROXY_TIMEOUT,
                context=ssl_ctx,
            )
        else:
            conn = http.client.HTTPConnection(
                parsed.hostname,
                parsed.port or self._DEFAULT_HTTP_PORT,
                timeout=self._HTTP_PROXY_TIMEOUT,
            )

        headers_sent = False
        try:
            body = b""
            length = 0
            if self.command not in ("GET", "HEAD"):
                try:
                    length = int(self.headers.get("Content-Length", "0") or "0")
                except (TypeError, ValueError):
                    self._write_json(400, {"error": "invalid_content_length"})
                    return
                if length < 0:
                    self._write_json(400, {"error": "invalid_content_length"})
                    return
                if not stream_body:
                    body = self.rfile.read(length) if length > 0 else b""

            forward_headers: dict[str, str] = {}
            for key, value in self.headers.items():
                normalized_key = key.lower()
                if normalized_key in self._HOP_BY_HOP_HEADERS:
                    continue
                if normalized_key == "host":
                    continue
                if normalized_key in omit_request_headers:
                    continue
                if normalized_key in self._UNTRUSTED_FORWARDED_HOST_HEADERS:
                    continue
                forward_headers[key] = value
            forward_headers["Host"] = upstream_host or outer_host

            if stream_body:
                # Large imports go through in chunks instead of being held in memory.
                conn.putrequest(self.command, path or self.path, skip_host=True, skip_accept_encoding=True)
                for key, value in forward_headers.items():
                    conn.putheader(key, value)
                conn.endheaders()
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, self._HTTP_PROXY_CHUNK_BYTES))
                    if not chunk:
                        break
                    conn.send(chunk)
                    remaining -= len(chunk)
            else:
                conn.request(self.command, path or self.path, body=body, headers=forward_headers)
            if urlparse(path or self.path).path in self._CHAT_STREAM_ROUTES:
                sock = getattr(conn, "sock", None)
                if sock is not None:
                    sock.settimeout(self._CHAT_STREAM_TIMEOUT)
            resp = conn.getresponse()
            streaming = False
            if stream_sse and self.command != "HEAD":
                content_type = (resp.getheader("Content-Type", "") or "").partition(";")[0].strip().lower()
                streaming = content_type == "text/event-stream"
            # ``stream_response`` forces chunked forwarding for callers whose
            # upstream body may be large (e.g. file downloads) — ``resp.read()``
            # buffers the whole response in memory with no size cap.
            should_stream = (
                streaming or stream_response
                or self._is_extension_asset_route() or self._is_extension_transfer_route()
            )
            resp_body = b"" if should_stream else resp.read()

            self.send_response(resp.status, resp.reason)
            document_policy = self._host_document_policy()
            for key, value in resp.getheaders():
                lower_key = key.lower()
                if lower_key in self._HOP_BY_HOP_HEADERS or lower_key in {"server", "date"}:
                    continue
                if streaming and lower_key == "content-length":
                    continue
                if lower_key == "content-security-policy" and value == document_policy:
                    continue  # end_headers sends this policy once for the outer origin.
                self.send_header(key, value)
            if streaming:
                self.close_connection = True
                self.send_header("Connection", "close")
            self.end_headers()
            headers_sent = True
            if should_stream and self.command != "HEAD":
                # Keep SSE flushing and start extension media before the upstream finishes.
                try:
                    chunk = resp.read1(self._HTTP_PROXY_CHUNK_BYTES)
                    while chunk:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                        chunk = resp.read1(self._HTTP_PROXY_CHUNK_BYTES)
                except (OSError, http.client.HTTPException) as exc:
                    if stream_response:
                        # Download semantics (mirrors _proxy_file_download): a body
                        # truncated mid-flight is a failed transfer, not silence.
                        # Log it and mark the connection for closure — the abort
                        # itself is the client-visible failure signal. SSE client
                        # disconnects stay silent; they are routine for streams.
                        self.logger.warning(
                            "[file-api/download] 流式代理中断: %s", exc
                        )
                        self.close_connection = True
                    return
            elif self.command != "HEAD":
                self.wfile.write(resp_body)
        except Exception as exc:  # noqa: BLE001
            self.log_error("proxy http error: %s headers_sent=%s", type(exc).__name__, headers_sent)
            if not headers_sent:
                self._write_proxy_error(502, "proxy http error")
        finally:
            conn.close()

    def _proxy_websocket_tunnel(self, *, target: str | None = None) -> None:
        if not self._ws_origin_allowed():
            self.log_error("proxy ws rejected origin: %s", self.headers.get("Origin"))
            self.send_error(403, "ws origin not allowed")
            return
        if self._pane_suite() == "wps" and self.office_addins is not None and not self.office_addins.registered("wps"):
            self.send_error(403, "the WPS add-in is removed")
            return
        parsed = urlparse(target or self.ws_target)
        if parsed.scheme not in ("ws", "wss", "http", "https"):
            self.send_error(500, "ws proxy target must be ws/wss/http/https")
            return

        upstream_host = parsed.hostname or "127.0.0.1"
        upstream_port = parsed.port or (
            self._DEFAULT_HTTPS_PORT if parsed.scheme in ("wss", "https") else self._DEFAULT_HTTP_PORT
        )

        # Desktop 先开放静态 Web、后启动 Gateway。若浏览器首次 WS upgrade
        # 恰好落在 Gateway 端口尚未监听的窗口，旧逻辑立即返回 502，随后只能
        # 等前端的重连退避；这会在 WebChannel 已经可用后额外留下约一轮退避。
        # 保持当前浏览器连接一小段时间，端口一旦就绪即继续握手，既不改变
        # 正常已就绪路径，也避免把后端启动竞争暴露给前端。
        upstream: socket.socket | None = None
        connect_error: OSError | None = None
        connect_deadline = time.monotonic() + min(float(self._WS_CONNECT_TIMEOUT), 8.0)
        while upstream is None:
            try:
                upstream = socket.create_connection(
                    (upstream_host, upstream_port),
                    timeout=min(0.25, self._WS_CONNECT_TIMEOUT),
                )
            except OSError as exc:
                connect_error = exc
                if time.monotonic() >= connect_deadline:
                    break
                time.sleep(0.05)

        if upstream is None:
            self.log_error(
                "proxy ws connect failed: %s",
                _format_ws_diagnostics(
                    {
                        "client": self.client_address,
                        "upstream_host": upstream_host,
                        "upstream_port": upstream_port,
                        "scheme": parsed.scheme,
                    },
                    _describe_ws_exception(
                        connect_error or OSError("upstream connection did not complete")
                    ),
                ),
            )
            self.send_error(502, "proxy ws connect failed")
            return

        # The 0.25s timeout above only paces connect retries. Keeping it for the
        # handshake made every reconnect fail with 502 whenever the gateway loop
        # needed more than 250ms to answer the Upgrade.
        upstream.settimeout(self._WS_HANDSHAKE_TIMEOUT)
        try:
            if parsed.scheme in ("wss", "https"):
                ctx = ssl.create_default_context() if _get_ssl_verify() else _get_insecure_ssl_context()
                upstream = ctx.wrap_socket(upstream, server_hostname=upstream_host)
            request_lines = [f"{self.command} {self.path} HTTP/1.1"]
            pane_login = self._pane_login()
            if pane_login:
                request_lines.append(f"X-Auth-Session: {pane_login}")
            for key, value in self.headers.items():
                # Optional debug mode: disable websocket compression so frames stay
                # plain text and can be parsed for req/res/event logging.
                if self.ws_disable_compress and key.lower() == "sec-websocket-extensions":
                    continue
                if key.lower() == "host":
                    request_lines.append(f"Host: {upstream_host}:{upstream_port}")
                else:
                    request_lines.append(f"{key}: {value}")
            if not any(line.lower().startswith("host:") for line in request_lines[1:]):
                request_lines.append(f"Host: {upstream_host}:{upstream_port}")
            raw_req = ("\r\n".join(request_lines) + "\r\n\r\n").encode("utf-8")
            upstream.sendall(raw_req)

            response_head = b""
            while b"\r\n\r\n" not in response_head:
                chunk = upstream.recv(self._WS_HANDSHAKE_RECV_SIZE)
                if not chunk:
                    break
                response_head += chunk
                if len(response_head) > self._WS_HANDSHAKE_MAX_SIZE:
                    break
            if not response_head:
                self.log_error(
                    "proxy ws handshake failed: %s",
                    _format_ws_diagnostics(
                        {
                            "client": self.client_address,
                            "upstream_host": upstream_host,
                            "upstream_port": upstream_port,
                            "reason": "empty response",
                        }
                    ),
                )
                self.send_error(502, "proxy ws handshake failed: empty response")
                return

            self.connection.sendall(response_head)

            if b" 101 " not in response_head.split(b"\r\n", 1)[0]:
                status_line = response_head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
                self.logger.info(
                    "[ws][handshake] upstream returned non-101, tunnel closed: %s",
                    _format_ws_diagnostics(
                        {
                            "client": self.client_address,
                            "upstream_host": upstream_host,
                            "upstream_port": upstream_port,
                            "status": status_line,
                        }
                    ),
                )
                return

            self.logger.info(
                "[ws][handshake] tunnel established %s <-> %s:%s",
                self.client_address[0], upstream_host, upstream_port,
            )
            self.connection.setblocking(False)
            upstream.setblocking(False)
            sockets = [self.connection, upstream]
            client_parser = self._WsTextFrameParser()
            server_parser = self._WsTextFrameParser()
            while True:
                readable, _, errored = select.select(sockets, [], sockets, self._WS_SELECT_TIMEOUT)
                if errored:
                    self.log_error(
                        "proxy ws socket error, closing tunnel: %s",
                        _format_ws_diagnostics(
                            {
                                "client": self.client_address,
                                "upstream_host": upstream_host,
                                "upstream_port": upstream_port,
                                "errored": [
                                    "client" if sock is self.connection else "upstream"
                                    for sock in errored
                                ],
                            }
                        ),
                    )
                    break
                if not readable:
                    continue
                for sock in readable:
                    direction = "frontend->backend" if sock is self.connection else "backend->frontend"
                    try:
                        data = sock.recv(self._WS_RECV_BUFFER)
                    except ssl.SSLWantReadError:
                        # Only part of a TLS record has arrived; select wakes again when the rest does.
                        continue
                    except OSError as recv_exc:
                        self.log_error(
                            "proxy ws recv failed, closing tunnel: %s",
                            _format_ws_diagnostics(
                                {
                                    "client": self.client_address,
                                    "upstream_host": upstream_host,
                                    "upstream_port": upstream_port,
                                    "direction": direction,
                                },
                                _describe_ws_exception(recv_exc),
                            ),
                        )
                        data = b""
                    if not data:
                        self.logger.info(
                            "[ws][tunnel] peer closed: %s",
                            _format_ws_diagnostics(
                                {
                                    "client": self.client_address,
                                    "upstream_host": upstream_host,
                                    "upstream_port": upstream_port,
                                    "direction": direction,
                                }
                            ),
                        )
                        return
                    target = upstream if sock is self.connection else self.connection
                    if sock is self.connection:
                        for text_message in client_parser.feed(data):
                            self._log_ws_business_message("frontend->backend", text_message)
                    else:
                        for text_message in server_parser.feed(data):
                            self._log_ws_business_message("backend->frontend", text_message)
                    # 非阻塞 socket 写入：循环增量 send，缓冲区满时等待可写后继续，
                    # 跨平台覆盖 Windows WSAEWOULDBLOCK (10035) 与 POSIX EAGAIN/EWOULDBLOCK。
                    pending = data
                    while pending:
                        try:
                            sent = target.send(pending)
                        except OSError as e:
                            would_block = (
                                isinstance(e, ssl.SSLWantWriteError)
                                or getattr(e, "winerror", None) == 10035
                                or e.errno in (errno.EAGAIN, errno.EWOULDBLOCK)
                            )
                            if not would_block:
                                raise
                            _, writable, _ = select.select(
                                [], [target], [], self._WS_WRITE_STALL_TIMEOUT
                            )
                            if not writable:
                                # 持续无法写入，对端疑似卡死，关闭隧道避免空转
                                self.log_error(
                                    "proxy ws write stalled, closing tunnel: %s",
                                    _format_ws_diagnostics(
                                        {
                                            "client": self.client_address,
                                            "upstream_host": upstream_host,
                                            "upstream_port": upstream_port,
                                            "direction": direction,
                                            "pending_bytes": len(pending),
                                        }
                                    ),
                                )
                                return
                            continue
                        pending = pending[sent:]
        except Exception as exc:  # noqa: BLE001
            self.log_error(
                "proxy ws error: %s",
                _format_ws_diagnostics(
                    {
                        "client": self.client_address,
                        "upstream_host": upstream_host,
                        "upstream_port": upstream_port,
                    },
                    _describe_ws_exception(exc),
                ),
            )
            try:
                self.send_error(502, "proxy ws error")
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                upstream.close()
            except Exception:  # noqa: BLE001
                pass

    def _send_desktop_forbidden(self) -> None:
        """桌面锁定: 拒绝未认证请求的 403 提示页。"""
        body = (
            "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>禁止访问</title></head>"
            "<body style=\"font-family:system-ui,sans-serif;background:#0f172a;"
            "color:#e2e8f0;display:flex;align-items:center;justify-content:center;"
            "height:100vh;margin:0\">"
            "<div style=\"text-align:center\">"
            "<h1 style=\"font-size:22px;font-weight:600\">禁止访问</h1>"
            "<p style=\"color:#94a3b8;margin-top:12px\">"
            "此服务仅限桌面端访问，请使用桌面应用打开。</p>"
            "</div></body></html>"
        ).encode("utf-8")
        self.send_response(403)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _check_desktop_access(self) -> bool:
        """桌面锁定校验。返回 True 表示请求已被响应(403/302), 调用方应终止处理。

        - 源码 web 模式 (desktop_token 为空) 恒返回 False, 不做任何校验;
        - 首次导航携带匹配的 ?dt=<token>: 下发 HttpOnly Cookie 并 302 到
          去掉 dt 的干净 URL (token 不留在地址栏/前端路由里);
        - 仅在返回 SPA 文档时调用; 无有效 Cookie 的页面访问返回 403。
        """
        if not self.desktop_token:
            return False

        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        values = query.get(self._DESKTOP_TOKEN_QUERY_PARAM, [])
        if values:
            provided = str(values[0])
            # bytes 比较: compare_digest 的 str 形式要求 ASCII-only,
            # 恶意非 ASCII 输入会抛 TypeError 导致连接崩溃。
            if provided and hmac.compare_digest(
                provided.encode("utf-8"), self.desktop_token.encode("utf-8")
            ):
                remaining = {
                    key: val
                    for key, val in query.items()
                    if key != self._DESKTOP_TOKEN_QUERY_PARAM
                }
                location = parsed.path or "/"
                if remaining:
                    location += "?" + urlencode(remaining, doseq=True)
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Set-Cookie",
                    f"{self.desktop_cookie_name}="
                    f"{quote(self.desktop_token, safe='')}; "
                    "Path=/; HttpOnly; SameSite=Lax",
                )
                self.end_headers()
            else:
                self._send_desktop_forbidden()
            return True

        if self._has_desktop_cookie():
            return False

        self._send_desktop_forbidden()
        return True

    def _is_this_machines_page(self) -> bool:
        """The desktop window by its cookie; without a desktop token, a page this machine opened on a loopback name.

        The Host check keeps out a site that points its own name at 127.0.0.1 (DNS rebinding): the browser
        still sends that name.
        """
        if self.desktop_token:
            return self._has_desktop_cookie()
        host = urlparse(f"//{self.headers.get('Host', '')}").hostname or ""
        return _is_loopback_address(self.client_address[0]) and _is_loopback_name(host)

    def _pane_login(self) -> str:
        """The login a task pane's /ws handshake borrows from the desktop window; empty for any other handshake.

        The gateway reads the login from the handshake. Signing in gives it to the desktop window, but a task pane
        runs in the Office or WPS app's own browser and never has it, so its conversations would lack the signed-in
        account's models. The desktop window's gateway connection records its login, and the panes borrow it.
        """
        own_login = self._handshake_login()
        if self._is_desktop_window_handshake():
            if urlparse(self.path).path in self._GATEWAY_WS_PATHS:
                self.pane_logins.desktop_login(own_login if _AUTH_SESSION_PATTERN.fullmatch(own_login) else "")
            return ""
        suite = self._pane_suite()
        if suite is None:
            return ""
        return self.pane_logins.open_pane(self.connection, suite, borrow=not own_login)

    def finish(self) -> None:
        try:
            super().finish()
        finally:
            self.pane_logins.close_pane(self.connection)

    def _is_office_pane_ws(self) -> bool:
        """Whether this /ws handshake carries an Office/WPS task pane's ``app_id``."""
        app_id = parse_qs(urlparse(self.path).query).get("app_id", [""])[0].strip()
        return app_id in self._OFFICE_PANE_APP_IDS

    def _is_desktop_window_handshake(self) -> bool:
        return (
            getattr(self.server, "pane_origin", None) is None
            and bool(self.headers.get("Origin"))
            and self._is_this_machines_page()
            and not self._is_office_pane_ws()
        )

    def _pane_suite(self) -> PaneSuite | None:
        """The suite of the task pane making this request: by the Office listener it came to, or the WPS origin."""
        origin = self.headers.get("Origin")
        listener_origin = getattr(self.server, "pane_origin", None)
        if not origin or self._is_desktop_window_handshake():
            return None
        if listener_origin is not None:
            return "office" if origin == listener_origin else None
        return "wps" if origin == self._wps_pane_origin() else None

    def _wps_pane_origin(self) -> str | None:
        """The origin of a WPS task pane: this desktop server's own, over a loopback name.

        WPS loads its panes from this server over HTTP, outside the desktop window, so they hold no desktop cookie.
        Without a desktop token (unlocked loopback mode), WPS panes are distinguished from the browser page by
        their Office ``app_id`` on ``/ws``. No other page of this origin runs there: a document this server serves
        inline is sandboxed to an opaque origin, and the Host check keeps out a site that points its own name at
        127.0.0.1.
        """
        if not self.desktop_token and not self._is_office_pane_ws():
            return None
        host = self.headers.get("Host", "")
        hostname = urlparse(f"//{host}").hostname or ""
        if not (_is_loopback_address(self.client_address[0]) and _is_loopback_name(hostname)):
            return None
        return f"http://{host}"

    def _handshake_login(self) -> str:
        """The login session a /ws handshake carries, read in the gateway's order: header, cookie, query."""
        query = parse_qs(urlparse(self.path).query).get("auth_session", [""])[0]
        return (
            self.headers.get("X-Auth-Session", "").strip()
            or self._get_auth_cookie(_AUTH_SESSION_COOKIE).strip()
            or query.strip()
        )

    def _has_desktop_cookie(self) -> bool:
        cookie_token = self._get_auth_cookie(self.desktop_cookie_name)
        return bool(cookie_token) and hmac.compare_digest(
            cookie_token.encode("utf-8"), self.desktop_token.encode("utf-8")
        )

    def _dispatch_office_addins(self, parsed: ParseResult) -> bool:
        """``/desktop-api/office-addins``: exists only for this machine's own page, answers 404 to anyone else."""
        if not parsed.path.startswith(self._OFFICE_ADDINS_PATH):
            return False
        route = parsed.path[len(self._OFFICE_ADDINS_PATH):]
        # A page on another local port shares the cookie; only the desktop window's own page may act.
        same_origin = self.headers.get("Sec-Fetch-Site") == "same-origin"
        addins = self.office_addins
        if addins is None or not self._is_this_machines_page():
            self._write_json(404, {"error": "not_found"})
            return True
        match (self.command, route.split("/")):
            case ("GET", [""]):
                self._write_json(200, {"suites": {name: asdict(status) for name, status in addins.status().items()}})
            case ("POST", ["", suite, "install"]) if same_origin and suite in addins.suites:
                self._write_json(200, asdict(addins.install(suite)))
            case ("POST", ["", suite, "remove"]) if same_origin and suite in addins.suites:
                status = addins.remove(suite)
                if not addins.registered(suite):
                    self.pane_logins.end_panes(suite)
                self._write_json(200, asdict(status))
            case _:
                self._write_json(404, {"error": "not_found"})
        return True

    def _resolve_enterprise_upstream(self) -> tuple[str, str] | None:
        target = os.getenv("USER_WEB_MANAGER_TARGET", "").rstrip("/")
        if not target:
            self._write_proxy_error(503, "user authorization is unavailable")
            return None
        authorization = self.headers.get("Authorization")
        if not authorization:
            token = self._get_auth_cookie("openjiuwen_user_access_token")
            if not token:
                self._write_proxy_error(401, "not authenticated")
                return None
            authorization = f"Bearer {token}"

        import httpx

        try:
            response = httpx.get(
                f"{target}/api/v1/user-console/user-face-upstream",
                headers={
                    "Authorization": authorization,
                    "Cookie": self.headers.get("Cookie", ""),
                },
                timeout=5,
                trust_env=False,
            )
        except httpx.HTTPError:
            self._write_proxy_error(503, "user authorization is unavailable")
            return None
        if response.status_code in (401, 403):
            self._write_proxy_error(response.status_code, "user access denied")
            return None
        if response.status_code != 200:
            self._write_proxy_error(503, "user authorization is unavailable")
            return None
        http_target = response.headers.get("X-Gateway-Http-Upstream")
        ws_target = response.headers.get("X-Gateway-Ws-Upstream")
        if not http_target or not ws_target:
            self._write_proxy_error(502, "incomplete user upstream")
            return None
        return http_target, ws_target

    def _dispatch_web_access(self) -> bool:
        """Reserve page service requests before either edition's general /ws dispatch."""
        if self._is_service_request():
            self._serve_service_request()
            return True
        return self._dispatch_enterprise()

    def _dispatch_enterprise(self) -> bool:
        if self.vite_managed:
            # User routing stays with Vite's existing backend proxies.
            return False
        from jiuwenswarm.enterprise import is_enterprise

        if not is_enterprise():
            return False
        path = urlparse(self.path).path
        backend = os.getenv("USER_WEB_BACKEND_TARGET", "").rstrip("/")
        if backend:
            if path.startswith("/manager-api/v1/user-console/"):
                self._proxy_http(
                    target=backend, path=self.path.replace("/manager-api", "/api", 1),
                )
                return True
            if self._is_ws_route():
                if self._is_websocket_upgrade():
                    self._proxy_websocket_tunnel(target=backend)
                else:
                    self.send_error(400, "expected websocket upgrade")
                return True
            backend_api = path.startswith(("/idp/", "/gateway-api/")) or path == "/gateway-api"
            resource_api = self._is_file_api_route() or self._is_share_api_route()
            if backend_api or self._is_api_route() or resource_api:
                self._proxy_http(target=backend, stream_sse=True)
                return True
        if path.startswith("/idp/"):
            target = os.getenv("USER_WEB_IDP_TARGET", "")
            if target:
                self._proxy_http(target=target, path=self.path.removeprefix("/idp"))
            else:
                self._write_proxy_error(503, "identity service is unavailable")
            return True
        if path == "/manager-api" or path.startswith("/manager-api/"):
            if not path.startswith("/manager-api/v1/user-console/"):
                self._write_proxy_error(404, "not found")
                return True
            target = os.getenv("USER_WEB_MANAGER_TARGET", "")
            if target:
                self._proxy_http(target=target, path=self.path.replace("/manager-api", "/api", 1))
            else:
                self._write_proxy_error(503, "manager service is unavailable")
            return True
        gateway_api = path == "/gateway-api" or path.startswith("/gateway-api/")
        ws = self._is_ws_route()
        recovery_route = self._system_plugin_recovery_route(path)
        if not (gateway_api or ws or self._is_api_route() or self._is_file_api_route()
                or self._is_share_api_route() or self._is_extension_asset_route()
                or self._is_extension_transfer_route()
                or recovery_route not in {None, "", "/"}):
            return False
        upstream = self._resolve_enterprise_upstream()
        if upstream is None:
            return True
        http_target, ws_target = upstream
        if ws:
            if self._is_websocket_upgrade():
                self._proxy_websocket_tunnel(target=ws_target)
            else:
                self.send_error(400, "expected websocket upgrade")
        else:
            forward_path = self.path.replace("/gateway-api", "/api", 1) if gateway_api else self.path
            self._proxy_http(
                target=http_target, path=forward_path, stream_sse=True,
                stream_body=self._is_extension_transfer_route(),
            )
        return True

    def write_portal_error(self, status: int, code: str, message: str) -> None:
        """Send a Portal transport error through the Web response writer."""
        self._write_json(status, {"error": code, "message": message})

    def portal_access_denied(self) -> bool:
        """Apply the desktop access policy before forwarding a Portal request."""
        return self._check_desktop_access()

    def _is_service_request(self) -> bool:
        """Resolve only the reserved request endpoint, including a configured deployment prefix."""
        path = urlparse(self.path).path
        if not path.endswith(SERVICE_REQUESTS_PATH):
            return False
        from jiuwenswarm.channels.web.webui_startup import webui_deployment_path

        return path in (SERVICE_REQUESTS_PATH, webui_deployment_path() + SERVICE_REQUESTS_PATH)

    def _serve_service_request(self) -> None:
        """Serve a single declared HTTP operation independently of the Gateway connection."""
        from jiuwenswarm.enterprise import is_enterprise

        self.close_connection = True
        if is_enterprise() or self.command != "POST" or self._is_websocket_upgrade():
            self.send_error(404)
            return
        trusted_https = _is_loopback_address(self.client_address[0]) and (
            self.headers.get_all("X-Forwarded-Proto", []) == ["https"]
        )
        if (not self._is_same_origin_request("https" if trusted_https else "http")
                or not self._is_this_machines_page()):
            self.send_error(403)
            return
        from jiuwenswarm.channels.web.service_requests import forward_request

        error = None
        try:
            status, data = forward_request(self, _get_user_workspace_dir() / "webui")
        except (ValueError, RecursionError):
            status, data, error = 403, b"", "NATIVE_SERVICE_DENIED"
        except (OSError, http.client.HTTPException):
            status, data, error = 502, b"", "NATIVE_SERVICE_UNAVAILABLE"
        # Fetch may retry a POST on 421 or reject 407 before the plugin sees the device response.
        self.send_response(status if error else 200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        if error:
            self.send_header("X-WebUI-Service-Error", error)
        else:
            self.send_header("X-WebUI-Service-Response", str(status))
        self.end_headers()
        self.wfile.write(data)

    def _dispatch_proxy(self) -> bool:
        from jiuwenswarm.channels.web.memory_portal_proxy import dispatch_portal_proxy

        trusted_https = (
            _is_loopback_address(self.client_address[0])
            and self.headers.get_all("X-Forwarded-Proto", []) == ["https"]
        )
        same_origin = self._is_same_origin_request("https" if trusted_https else "http")
        if dispatch_portal_proxy(self, same_origin=same_origin):
            return True
        if self._is_api_route() or self._is_extension_asset_route():
            self._proxy_http(stream_sse=True)
            return True
        if self._is_extension_transfer_route():
            self._proxy_http(stream_body=True)
            return True
        if self._is_ws_route():
            if self._is_websocket_upgrade():
                self._proxy_websocket_tunnel()
            else:
                self.send_error(400, "expected websocket upgrade")
            return True
        return False

    @classmethod
    def _system_plugin_recovery_route(cls, path: str) -> str | None:
        """Match the recovery mount, optionally under a deployment prefix."""
        prefix, marker, route = path.rpartition(cls._SYSTEM_PLUGIN_RECOVERY_PATH)
        if not marker or route not in cls._SYSTEM_PLUGIN_RECOVERY_ROUTES:
            return None
        if not re.fullmatch(r"(?:/[a-zA-Z0-9_.~-]+)*", prefix) or {".", ".."}.intersection(prefix.split("/")):
            return None
        return route

    def _is_same_origin_request(self, scheme: str) -> bool:
        outer_host = self._clean_outer_host()
        if outer_host is None:
            return False
        fetch_sites = self.headers.get_all("Sec-Fetch-Site", [])
        if fetch_sites and (len(fetch_sites) != 1 or fetch_sites[0] not in {"same-origin", "none"}):
            return False
        origins = self.headers.get_all("Origin", [])
        if not origins:
            return self.command != "POST" or fetch_sites == ["same-origin"]
        if len(origins) != 1:
            return False
        try:
            parsed_origin = urlparse(str(origins[0]).strip())
            origin_port = parsed_origin.port
        except ValueError:
            return False
        origin_hostname = parsed_origin.hostname
        if parsed_origin.scheme != scheme or origin_hostname is None:
            return False
        if self._has_unexpected_host_parts(parsed_origin, allow_root_path=True):
            return False
        parsed_host = urlparse(f"//{outer_host}")
        default_port = self._DEFAULT_HTTPS_PORT if scheme == "https" else self._DEFAULT_HTTP_PORT
        return (
            origin_hostname.lower().rstrip(".") == parsed_host.hostname
            and (origin_port if origin_port is not None else default_port)
            == (parsed_host.port if parsed_host.port is not None else default_port)
        )

    def _has_remote_recovery_credentials(self, password: str) -> bool:
        headers = self.headers.get_all("Authorization", [])
        if len(headers) != 1:
            return False
        scheme, _, value = headers[0].partition(" ")
        if scheme.lower() != "basic":
            return False
        try:
            supplied = base64.b64decode(value, validate=True)
        except ValueError:
            return False
        return hmac.compare_digest(supplied, f"recovery:{password}".encode("utf-8"))

    def _allow_remote_recovery_request(self, route: str, trusted_https: bool) -> bool:
        password = os.getenv(self._REMOTE_RECOVERY_PASSWORD_ENV, "")
        if not password:
            return True
        if not trusted_https:
            self._write_json(403, {"error": "remote_recovery_disabled"})
            return False
        if self._has_remote_recovery_credentials(password):
            return True
        self.send_response(401)
        if route == "/":
            # Challenge on navigation, rather than during the settings background fetch.
            self.send_header("WWW-Authenticate", 'Basic realm="JiuwenSwarm Recovery", charset="UTF-8"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def _system_plugin_recovery_upstream(self) -> tuple[str, str, str] | None:
        """Read and validate the launcher-owned loopback endpoint."""
        try:
            from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery

            endpoint = SystemPluginRecovery().endpoint()
            parsed = urlparse(endpoint or "")
            port = parsed.port
        except Exception:  # noqa: BLE001 - keep the emergency route isolated
            self.logger.warning("[SystemPluginRecovery] could not read sidecar endpoint", exc_info=True)
            return None
        query = parse_qs(parsed.query, keep_blank_values=True)
        tokens = query.get("token", [])
        is_loopback_http = parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and bool(port)
        has_extra_parts = any((
            parsed.username is not None,
            parsed.password is not None,
            parsed.params,
            parsed.fragment,
        ))
        is_recovery_page = parsed.path == self._SYSTEM_PLUGIN_RECOVERY_PATH and not has_extra_parts
        has_token = set(query) == {"token"} and len(tokens) == 1 and bool(tokens[0])
        if not (is_loopback_http and is_recovery_page and has_token):
            self.logger.warning("[SystemPluginRecovery] ignored an invalid sidecar endpoint")
            return None
        return f"http://127.0.0.1:{port}", f"127.0.0.1:{port}", tokens[0]

    def _dispatch_system_plugin_recovery(self, parsed: ParseResult) -> bool:
        """Serve recovery without entering the SPA or depending on Gateway."""
        route = self._system_plugin_recovery_route(parsed.path)
        if route is None:
            return False

        from jiuwenswarm.enterprise import is_enterprise

        if is_enterprise():
            return False
        from jiuwenswarm.common.system_plugin_recovery import is_local_recovery_request

        if (self.command == "POST") != (route == "/api/restore"):
            self._write_json(405, {"error": "method_not_allowed"})
            return True
        loopback_peer = _is_loopback_address(self.client_address[0])
        forwarded_proto = self.headers.get_all("X-Forwarded-Proto", [])
        trusted_https = loopback_peer and forwarded_proto == ["https"]
        if not self._is_same_origin_request("https" if trusted_https else "http"):
            self._write_json(403, {"error": "forbidden"})
            return True
        if self._check_desktop_access():
            return True
        if route == "":
            # Basic credentials are scoped by the browser to this directory.
            # A relative redirect preserves a prefix stripped by an outer proxy.
            location = f".{self._SYSTEM_PLUGIN_RECOVERY_PATH}/"
            locale = parse_qs(parsed.query).get("locale")
            if locale:
                location += f"?{urlencode({'locale': locale[0]})}"
            self.send_response(308)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True
        forwarding_headers = ("Forwarded", "X-Forwarded-Host", "X-Forwarded-For", "X-Forwarded-Proto")
        local_request = (
            loopback_peer
            and not any(self.headers.get_all(header) for header in forwarding_headers)
            and is_local_recovery_request(self.headers, self.server.server_address[1])
        )
        if not local_request and not self._allow_remote_recovery_request(route, trusted_https):
            return True
        if route == "/api/restore" and not self._validate_system_plugin_restore_body():
            return True
        upstream = self._system_plugin_recovery_upstream()
        if upstream is None:
            self._write_json(503, {"error": "recovery_unavailable"})
            return True
        target, upstream_host, token = upstream
        if route == "/endpoint":
            url = "./proxy"
            if local_request:
                url = f"{target}{self._SYSTEM_PLUGIN_RECOVERY_PATH}?{urlencode({'token': token})}"
            self._write_json(200, {"url": url})
            return True
        self._proxy_system_plugin_recovery(parsed, route, target, upstream_host, token)
        return True

    def _validate_system_plugin_restore_body(self) -> bool:
        from jiuwenswarm.common.system_plugin_recovery import RECOVERY_MAX_BODY_BYTES

        content_types = self.headers.get_all("Content-Type", [])
        if len(content_types) != 1 or content_types[0].split(";", 1)[0].strip().lower() != "application/json":
            self._write_json(415, {"error": "application/json is required"})
            return False
        lengths = self.headers.get_all("Content-Length", [])
        length = lengths[0] if len(lengths) == 1 else ""
        if (
            self.headers.get_all("Transfer-Encoding")
            or not re.fullmatch(r"[0-9]{1,10}", length)
            or not 0 < int(length) <= RECOVERY_MAX_BODY_BYTES
        ):
            self._write_json(400, {"error": "invalid_request_body"})
            return False
        return True

    def _proxy_system_plugin_recovery(
        self, parsed: ParseResult, route: str, target: str, upstream_host: str, token: str,
    ) -> None:
        """Forward only named recovery inputs and attach the private token server-side."""
        incoming = parse_qs(parsed.query, keep_blank_values=True)
        query = {"token": [token]}
        upstream_route = route
        if route in {"/", "/proxy"}:
            upstream_route = ""
            query["proxied"] = ["1"]
            if route == "/proxy":
                query["embedded"] = ["1"]
            locale = incoming.get("locale", self.headers.get("Accept-Language", "").split(",")[:1])
            if locale:
                query["locale"] = locale[:1]
        if route == "/api/preview" and "record_id" in incoming:
            query["record_id"] = incoming["record_id"]
        upstream_path = f"{self._SYSTEM_PLUGIN_RECOVERY_PATH}{upstream_route}?{urlencode(query, doseq=True)}"
        self._proxy_http(
            target=target,
            path=upstream_path,
            upstream_host=upstream_host,
            omit_request_headers=frozenset({
                "authorization",
                "cookie",
                "origin",
                "referer",
                "sec-fetch-dest",
                "sec-fetch-mode",
                "sec-fetch-site",
                "sec-fetch-user",
            }),
        )

    @staticmethod
    def _is_markdown(path_obj: Path) -> bool:
        ext = path_obj.suffix.lower()
        return ext in {".md", ".mdx"}

    @classmethod
    def _registered_project_dirs(cls) -> list[Path]:
        """Directories the user chose as projects, so canvas previews can read them."""
        projects_file = Path(cls.workspace_root) / "projects.json"
        try:
            mtime = projects_file.stat().st_mtime
        except OSError:
            return []
        cache = cls._registered_project_dir_cache
        if cache is not None and cache[0] == mtime:
            return cache[1]
        try:
            payload = json.loads(projects_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return []
        projects = payload.get("projects") if isinstance(payload, dict) else None
        dirs: list[Path] = []
        if isinstance(projects, list):
            for item in projects:
                if not isinstance(item, dict):
                    continue
                raw = str(item.get("project_dir") or "").strip()
                if not raw:
                    continue
                try:
                    resolved = Path(raw).expanduser().resolve()
                except (OSError, RuntimeError):
                    continue
                if resolved.is_absolute():
                    dirs.append(resolved)
        cls._registered_project_dir_cache = (mtime, dirs)
        return dirs

    @staticmethod
    def _is_path_under(root: Path, target: Path) -> bool:
        try:
            return os.path.commonpath([str(root), str(target)]) == str(root)
        except ValueError:
            return False

    @classmethod
    def _is_path_under_allowed_root(cls, target: Path) -> bool:
        target_resolved = target.resolve()
        return (
            cls._is_path_under(Path(cls.workspace_root), target_resolved)
            or cls._is_path_under(Path(cls.agent_teams_root), target_resolved)
            or cls._is_path_under(Path(cls.logs_root), target_resolved)
            or cls._is_path_under(Path(cls.auto_harness_root), target_resolved)
            or cls._is_path_under(Path(cls.organizations_root), target_resolved)
            or cls._is_path_under(Path(cls.projectless_tasks_root), target_resolved)
            or any(cls._is_path_under(root, target_resolved) for root in cls._registered_project_dirs())
        )

    def _resolve_project_path(self, rel_path: str) -> Path:
        """Resolve ``rel_path`` under ``project_root``.

        ``logs/channel/web/`` is the one place under ``project_root`` that config.yaml can move elsewhere
        (the ``dir`` of the channel log directory). The logs panel of the web interface asks for its file by
        this path, so the request names the file in the place it has now.

        NUL is rejected explicitly instead of relying on ``Path.resolve()``
        raising: only POSIX raises ``ValueError`` for an embedded NUL byte,
        while Windows behaves differently across Python versions (3.11
        truncates silently at the NUL, 3.13 returns the path unchanged).  Other
        malformed inputs still surface as ``OSError`` / ``ValueError`` from
        ``resolve()``.  Both are mapped to ``_BadRequestError`` so the request
        is answered with ``400`` instead of crashing the handler thread.
        """
        if "\x00" in rel_path:
            raise _BadRequestError("invalid_path")
        try:
            normalized = rel_path.replace("\\", "/")
            if normalized.startswith(_LOGS_PANEL_PATH_PREFIX):
                return (Path(self.logs_root) / normalized[len(_LOGS_PANEL_PATH_PREFIX):]).resolve()
            return (self.project_root / rel_path).resolve()
        except (OSError, ValueError) as exc:
            raise _BadRequestError("invalid_path") from exc

    def _write_json(self, status: int, payload: dict | None) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _apply_raw_file_security_headers(self, mime_type: str | None) -> None:
        """Keep a raw file from running as a document in the application origin."""
        base_type = (mime_type or "").split(";", 1)[0].strip().lower()
        self.send_header("X-Content-Type-Options", "nosniff")
        if base_type in self._DOCUMENT_MIME_TYPES:
            # ``allow-scripts allow-popups`` keep HTML artifacts rendering and
            # opening windows as before. The missing ``allow-same-origin`` is
            # the actual protection: it forces an opaque origin, so the
            # document cannot read application storage or cookies, touch the
            # parent DOM, or navigate the top-level window. Never add
            # ``allow-same-origin`` here; that would restore the same-origin
            # script execution this header exists to stop. Keep this value
            # aligned with ``HTML_PREVIEW_SANDBOX`` in the frontend. Types
            # outside ``_DOCUMENT_MIME_TYPES`` (for example PDF) are rendered
            # by a separate viewer origin and are intentionally not listed.
            self.send_header(
                "Content-Security-Policy",
                "sandbox allow-scripts allow-popups",
            )

    @classmethod
    def _allowed_origin_hosts(cls) -> set[str]:
        """Return Origin hostnames trusted in addition to the request Host.

        A reverse proxy that rewrites ``Host`` to the upstream address (nginx
        does this by default) would otherwise fail the Host comparison while
        every other route keeps working. This list mirrors the gateway setting
        so one env value covers both hops, and falls back to loopback when the
        variable is unset or empty.
        """
        raw = os.getenv(cls._WS_ALLOWED_ORIGIN_HOSTS_ENV) or ""
        hosts = {item.strip().lower() for item in raw.split(",") if item.strip()}
        hosts.discard("none")
        return hosts or set(cls._LOOPBACK_HOSTNAMES)

    def _ws_origin_allowed(self) -> bool:
        """Return whether a WebSocket handshake may reach the upstream gateway.

        Browsers always attach ``Origin`` to a WebSocket handshake, so a
        missing header means a non-browser client (TUI/SDK) and stays allowed.
        ``null`` and cross-origin values are rejected so a page from another
        site cannot drive the local agent through its WebSocket. An Origin host
        on the shared allowlist is accepted even when a proxy rewrote ``Host``.
        """
        origin = str(self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        if origin.lower() == "null":
            return False
        try:
            parsed_origin = urlparse(origin)
            origin_hostname = parsed_origin.hostname
            origin_port = parsed_origin.port
        except ValueError:
            return False
        if parsed_origin.scheme not in ("http", "https") or not origin_hostname:
            return False
        if origin_hostname.lower() in self._allowed_origin_hosts():
            return True
        outer_host = self._clean_outer_host()
        if outer_host is None:
            return False
        try:
            parsed_host = urlparse(f"//{outer_host}")
            host_hostname = parsed_host.hostname
            host_port = parsed_host.port
        except ValueError:
            return False
        if not host_hostname:
            return False
        origin_hostname = origin_hostname.lower().rstrip(".")
        host_hostname = host_hostname.lower().rstrip(".")
        if origin_hostname == host_hostname:
            return origin_port is None or host_port is None or origin_port == host_port
        # Local Vite dev serves the SPA on a different port than this proxy, so
        # loopback hostnames are treated as one origin regardless of port.
        # This is a development convenience, not a security boundary: any other
        # local web page can reach /ws through it. Shared deployments must keep
        # the gateway allowlist (JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS) enabled,
        # and a non-debug build should tighten this to an exact host:port match.
        return (
            origin_hostname in self._LOOPBACK_HOSTNAMES
            and host_hostname in self._LOOPBACK_HOSTNAMES
        )

    @staticmethod
    def _parse_query(query: str) -> dict[str, str]:
        parsed: dict[str, str] = {}
        if not query:
            return parsed
        for pair in query.split("&"):
            if "=" in pair:
                k, v = pair.split("=", 1)
            else:
                k, v = pair, ""
            parsed[unquote(k)] = unquote(v)
        return parsed

    def _get_auth_cookie(self, name: str) -> str:
        """从 Cookie 头读取指定名称的 HttpOnly cookie (桌面锁 __wsdt 等)。"""
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        for part in raw.split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            k, v = part.split("=", 1)
            if k.strip() == name:
                return unquote(v)
        return ""

    def _resolve_session_title(self, session_dir: Path, history: list[dict[str, Any]]) -> str:
        metadata_path = session_dir / "metadata.json"
        if metadata_path.exists():
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                title = metadata.get("title") if isinstance(metadata, dict) else None
                if isinstance(title, str) and title.strip():
                    return title.strip()
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                pass
        for record in history:
            if record.get("role") == "user":
                content = record.get("content")
                if isinstance(content, str) and content.strip():
                    return content.strip().replace("\n", " ")[:80]
        return session_dir.name

    def _build_share_snapshot(
        self,
        *,
        session_id: str,
    ) -> tuple[dict[str, Any], str]:
        sessions_root = _get_agent_sessions_dir().resolve()
        session_dir = (sessions_root / session_id).resolve()
        try:
            if os.path.commonpath([str(sessions_root), str(session_dir)]) != str(sessions_root):
                raise FileNotFoundError("history_not_found")
        except ValueError as exc:
            raise FileNotFoundError("history_not_found") from exc

        from jiuwenswarm.server.runtime.session.session_history import (
            history_exists,
            load_history_records,
        )

        if not session_dir.exists() or not history_exists(session_id):
            raise FileNotFoundError("history_not_found")
        try:
            history_raw = load_history_records(session_id)
        except Exception as exc:
            raise ValueError("invalid_history_json") from exc
        if not isinstance(history_raw, list):
            raise ValueError("invalid_history_shape")

        history = [item for item in history_raw if isinstance(item, dict)]
        exported_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        filename = f"jiuwenswarm-share-{timestamp}.png"
        snapshot = {
            "session_id": session_id,
            "metadata": {
                "title": self._resolve_session_title(session_dir, history),
                "exported_at": exported_at,
                "filename": filename,
            },
            "records": history_raw,
        }
        return snapshot, filename

    def _handle_share_api_get(self, parsed) -> None:
        if _uses_agentos_routing():
            self._write_json(503, {"error": "agentserver_file_rpc_required"})
            return
        if parsed.path == "/share-api/jobs":
            query = self._parse_query(parsed.query)
            session_id = (query.get("session_id") or "").strip()
            if not session_id:
                self._write_json(400, {"error": "missing_session_id"})
                return
            status = _get_share_image_export_manager().get_active_status(session_id)
            self._write_json(200, status)
            return
        job_match = re.fullmatch(
            r"/share-api/jobs/([a-f0-9]{32})(?:/(snapshot|download))?",
            parsed.path,
        )
        if job_match:
            job_id, resource = job_match.groups()
            if resource is None:
                status = _get_share_image_export_manager().get_status(job_id)
                if status is None:
                    self._write_json(404, {"error": "job_not_found"})
                    return
                self._write_json(200, status)
                return

            if resource == "snapshot":
                file_path = _get_share_image_export_manager().get_snapshot_path(job_id)
                filename = "snapshot.json"
                content_type = "application/json; charset=utf-8"
            else:
                result = _get_share_image_export_manager().get_result(job_id)
                if result is None:
                    status = _get_share_image_export_manager().get_status(job_id)
                    self._write_json(
                        404 if status is None else 409,
                        {"error": "job_not_found" if status is None else "job_not_completed"},
                    )
                    return
                file_path, filename = result
                content_type = "application/zip" if filename.lower().endswith(".zip") else "image/png"

            if file_path is None or not file_path.is_file():
                self._write_json(404, {"error": "job_file_not_found"})
                return
            try:
                stream = file_path.open("rb")
            except OSError:
                self._write_json(404, {"error": "job_file_not_found"})
                return
            try:
                is_download = resource == "download" and self.command != "HEAD"
                manager = _get_share_image_export_manager()
                attempt_id = self._parse_query(parsed.query).get("download_attempt_id")
                accepted_download = False
                try:
                    file_size = os.fstat(stream.fileno()).st_size
                    if is_download:
                        accepted_download = manager.mark_browser_download_started(job_id, attempt_id)
                        if not accepted_download:
                            self._write_json(409, {"error": "share_export_download_attempt_invalid"})
                            return
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(file_size))
                    self.send_header("Cache-Control", "no-store")
                    if resource == "download":
                        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                    self.end_headers()
                    if self.command != "HEAD":
                        remaining = file_size
                        while remaining:
                            chunk = stream.read(min(remaining, 1024 * 1024))
                            if not chunk:
                                raise OSError("share_export_download_incomplete")
                            written = self.wfile.write(chunk)
                            if written is not None and written != len(chunk):
                                raise OSError("share_export_download_incomplete")
                            remaining -= len(chunk)
                        self.wfile.flush()
                        if is_download:
                            manager.mark_browser_download_finished(job_id, succeeded=True, attempt_id=attempt_id)
                except OSError as exc:
                    if accepted_download:
                        manager.mark_browser_download_finished(job_id, succeeded=False, attempt_id=attempt_id)
                    elif not is_download:
                        raise exc
            finally:
                stream.close()
            return

        if parsed.path != "/share-api/snapshot":
            self._write_json(404, {"error": "not_found"})
            return
        query = self._parse_query(parsed.query)
        session_id = query.get("session_id", "").strip()
        if not session_id:
            self._write_json(400, {"error": "missing_session_id"})
            return
        try:
            snapshot, filename = self._build_share_snapshot(
                session_id=session_id,
            )
        except FileNotFoundError:
            self._write_json(404, {"error": "history_not_found"})
            return
        except ValueError as exc:
            self._write_json(400, {"error": str(exc)})
            return
        self._write_json(200, {"filename": filename, "snapshot": snapshot})

    def _handle_share_api_post(self, parsed) -> None:
        if _uses_agentos_routing():
            self._write_json(503, {"error": "agentserver_file_rpc_required"})
            return
        result_match = re.fullmatch(r"/share-api/jobs/([a-f0-9]{32})/browser-result", parsed.path)
        if result_match:
            previous_timeout = self.connection.gettimeout()
            try:
                self.connection.settimeout(self._SHARE_IMAGE_UPLOAD_IDLE_TIMEOUT)
                size = int(self.headers.get("Content-Length", "0"))
                filename = self._parse_query(parsed.query).get("filename", "")
                status = _get_share_image_export_manager().store_browser_result(
                    result_match[1], self.headers.get("X-Share-Export-Token", ""), filename, self.rfile, size,
                )
            except TimeoutError:
                self.close_connection = True
                self._write_json(408, {"error": "share_export_upload_failed"})
                return
            except (FileNotFoundError, PermissionError, ValueError, RuntimeError) as exc:
                self.close_connection = True
                code = 404 if isinstance(exc, FileNotFoundError) else 403 if isinstance(exc, PermissionError) else 400
                self._write_json(code, {"error": str(exc)})
                return
            except OSError:
                self.close_connection = True
                self._write_json(500, {"error": "share_export_upload_failed"})
                return
            finally:
                self.connection.settimeout(previous_timeout)
            self._write_json(200, status)
            return
        client_match = re.fullmatch(r"/share-api/jobs/([a-f0-9]{32})/browser", parsed.path)
        if parsed.path != "/share-api/jobs" and client_match is None:
            self._write_json(404, {"error": "not_found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            self._write_json(400, {"error": "invalid_content_length"})
            return
        if length < 0:
            self._write_json(400, {"error": "invalid_content_length"})
            return
        if length > 64 * 1024:
            self._write_json(413, {"error": "request_too_large"})
            return
        try:
            body = json.loads(self._read_request_body().decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._write_json(400, {"error": "invalid_json"})
            return
        if client_match is not None:
            if not isinstance(body, dict):
                self._write_json(400, {"error": "invalid_json"})
                return
            try:
                status = _get_share_image_export_manager().update_browser_job(client_match[1], body)
            except (FileNotFoundError, PermissionError, ValueError) as exc:
                code = 404 if isinstance(exc, FileNotFoundError) else 403 if isinstance(exc, PermissionError) else 400
                self._write_json(code, {"error": str(exc)})
                return
            self._write_json(200, status)
            return
        session_id = body.get("session_id", "") if isinstance(body, dict) else ""
        if not isinstance(session_id, str) or not session_id.strip():
            self._write_json(400, {"error": "missing_session_id"})
            return
        session_id = session_id.strip()
        if isinstance(body, dict) and "job_id" in body:
            job_id = body["job_id"]
            if not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{32}", job_id):
                self._write_json(400, {"error": "share_export_job_id_invalid"})
                return
            status = _get_share_image_export_manager().get_status(job_id, include_client_token=True)
            if status is None or status["session_id"] != session_id:
                self._write_json(404, {"error": "job_not_found"})
                return
            self._write_json(200, {**status, "reused": True})
            return
        active_status = _get_share_image_export_manager().get_active_status(session_id, include_client_token=True)
        if active_status is not None:
            self._write_json(200, {**active_status, "reused": True})
            return
        locale = body.get("locale", "zh") if isinstance(body, dict) else "zh"
        normalized_locale = locale.strip() if isinstance(locale, str) and locale.strip() else "zh"
        try:
            snapshot, filename = self._build_share_snapshot(session_id=session_id)
        except FileNotFoundError:
            self._write_json(404, {"error": "history_not_found"})
            return
        except ValueError as exc:
            self._write_json(400, {"error": str(exc)})
            return

        port = int(self.server.server_address[1])
        # 桌面模式: 长图任务使用独立的 Playwright 无头 BrowserContext, 不共享
        # 桌面 WebView 的 Cookie, 必须把当前实例的 desktop cookie 名与 token
        # 交给渲染器注入, 否则 /share-export-runner 返回 403。普通 web 模式
        # desktop_token 为空, 不构造认证信息, 行为保持不变。
        render_auth: ShareImageRenderAuth | None = None
        if self.desktop_token:
            from jiuwenswarm.channels.web.share_image_export import ShareImageRenderAuth

            render_auth = ShareImageRenderAuth(
                cookie_name=self.desktop_cookie_name,
                cookie_value=self.desktop_token,
            )
        browser_options = None
        renderer = "server"
        if body.get("allow_browser_render") is True:
            from jiuwenswarm.channels.web.share_image_export import available_share_browser
            browser_options = available_share_browser()
            if browser_options is None:
                renderer = "browser"
        status = _get_share_image_export_manager().create_job(
            session_id=session_id,
            snapshot=snapshot,
            filename=filename,
            locale=normalized_locale,
            base_url=f"http://127.0.0.1:{port}",
            render_auth=render_auth,
            renderer=renderer,
            browser_options=browser_options,
        )
        self._write_json(200 if status.get("reused") else 202, status)

    def _handle_file_api_get(self, parsed) -> None:
        path = parsed.path
        query = self._parse_query(parsed.query)

        # All non-token file APIs below access ``project_root`` directly.
        # That root belongs to the Gateway deployment in AgentOS, not to the
        # routed user's mounted AgentServer directory.  Do not provide a
        # deployment-directory fallback while the E2A file RPC endpoint is
        # being used by AgentOS clients.
        if _uses_agentos_routing() and path in {
            "/file-api/list-markdown",
            "/file-api/list-files",
            "/file-api/raw-file",
            "/file-api/file-content",
        }:
            self._write_json(503, {"error": "agentserver_file_rpc_required"})
            return

        if path == "/file-api/list-markdown":
            dir_arg = query.get("dir", "")
            if not dir_arg:
                self._write_json(400, {"error": "missing_dir"})
                return
            full_dir = self._resolve_project_path(dir_arg)
            if not self._is_path_under_allowed_root(full_dir):
                self._write_json(403, {"error": "forbidden_dir"})
                return
            if not full_dir.exists() or not full_dir.is_dir():
                self._write_json(200, {"files": []})
                return
            files = []
            for entry in sorted(full_dir.iterdir(), key=lambda p: p.name.lower()):
                if not entry.is_file() or not self._is_markdown(entry):
                    continue
                files.append(
                    {
                        "name": entry.name,
                        "path": str(entry.relative_to(self.project_root)),
                    }
                )
            self._write_json(200, {"files": files})
            return

        if path == "/file-api/list-files":
            dir_arg = query.get("dir", "")
            if not dir_arg:
                self._write_json(400, {"error": "missing_dir"})
                return
            full_dir = self._resolve_project_path(dir_arg)
            if not self._is_path_under_allowed_root(full_dir):
                self._write_json(403, {"error": "forbidden_dir"})
                return
            if not full_dir.exists() or not full_dir.is_dir():
                self._write_json(200, {"files": []})
                return
            files = []
            entries = sorted(
                full_dir.iterdir(),
                key=lambda p: (not p.is_dir(), p.name.lower()),
            )
            for entry in entries:
                files.append(
                    {
                        "name": entry.name,
                        "path": str(entry.relative_to(self.project_root)),
                        "isMarkdown": self._is_markdown(entry) if entry.is_file() else False,
                        "isDirectory": entry.is_dir(),
                    }
                )
            self._write_json(200, {"files": files})
            return

        if path == "/file-api/raw-file":
            file_arg = query.get("path", "")
            if not file_arg:
                self._write_json(400, {"error": "missing_file_path"})
                return
            full_path = self._resolve_project_path(file_arg)
            if not self._is_path_under_allowed_root(full_path):
                self._write_json(403, {"error": "forbidden_path"})
                return
            if not full_path.is_file():
                self._write_json(404, {"error": "file_not_found"})
                return

            file_size = full_path.stat().st_size
            mime_type, _ = mimetypes.guess_type(full_path.name)
            # The response declares the extension-table type, not necessarily
            # the platform guess, so security headers must follow the same
            # value or an executable document could lose its sandbox CSP.
            declared_mime = _declared_mime_type(
                mime_type or "application/octet-stream", full_path
            )
            # Browsers cannot seek media (e.g. the designer video preview
            # timeline) unless the endpoint honors Range requests; answer
            # 206/416 like the gateway ``serve_file_chunks`` implementation.
            range_header = str(self.headers.get("Range") or "").strip()
            byte_range = (
                _parse_single_byte_range(range_header, file_size)
                if range_header
                else None
            )
            if range_header and byte_range is None:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{file_size}")
                self.send_header("Content-Length", "0")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", "no-store")
                self._apply_raw_file_security_headers(declared_mime)
                self.end_headers()
                return
            start, end = byte_range or (0, max(file_size - 1, 0))
            content_length = 0 if file_size == 0 else end - start + 1
            self.send_response(206 if byte_range is not None else 200)
            self.send_header(
                "Content-Type",
                _text_content_type(mime_type or "application/octet-stream", full_path),
            )
            self.send_header("Content-Length", str(content_length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self._apply_raw_file_security_headers(declared_mime)
            if byte_range is not None:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.end_headers()
            if self.command != "HEAD" and content_length > 0:
                remaining = content_length
                with full_path.open("rb") as file_obj:
                    file_obj.seek(start)
                    while remaining > 0:
                        chunk = file_obj.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            return

        if path == "/file-api/file-content":
            file_arg = query.get("path", "")
            encoding_arg = query.get("encoding", "utf-8")
            tail_arg = str(query.get("tail_bytes", "")).strip()
            if not file_arg:
                self._write_json(400, {"error": "missing_file_path"})
                return
            full_path = self._resolve_project_path(file_arg)
            if not self._is_path_under_allowed_root(full_path):
                self._write_json(403, {"error": "forbidden_path"})
                return
            if not full_path.exists():
                if file_arg.replace("\\", "/") == "agent/workspace/agent-data.json":
                    try:
                        _generate_agent_data()
                    except Exception as exc:  # noqa: BLE001
                        self._write_json(500, {"error": "generate_failed", "detail": str(exc)})
                        return
                if not full_path.exists():
                    self._write_json(404, {"error": "file_not_found", "fullPath": str(full_path)})
                    return

            # A length cap keeps int() away from the CPython digit-limit
            # ValueError on absurdly long digit strings; anything longer is
            # treated as "no tail" and lands in the 413 gate below.
            tail_bytes = int(tail_arg) if tail_arg.isascii() and tail_arg.isdecimal() and len(tail_arg) <= 12 else 0
            try:
                file_size = full_path.stat().st_size
            except OSError as exc:
                self._write_json(500, {"error": str(exc)})
                return
            if file_size > MAX_FILE_CONTENT_BYTES and tail_bytes <= 0:
                self._write_json(413, {
                    "error": "file_too_large",
                    "fileSize": file_size,
                    "maxBytes": MAX_FILE_CONTENT_BYTES,
                })
                return
            # Tail mode reads only the trailing bytes so callers like the
            # logs panel can poll a growing log without transferring (or
            # decoding) the whole file every interval.  The window is also
            # clamped to MAX_FILE_CONTENT_BYTES: an unbounded tail_bytes
            # would otherwise reopen the whole-file read this limit exists
            # to prevent.
            read_size = min(tail_bytes, file_size, MAX_FILE_CONTENT_BYTES) if tail_bytes > 0 else file_size
            read_offset = file_size - read_size
            truncated = file_size > read_size

            def read_file_with_encoding(file_path: Path, encoding: str) -> tuple[str, str]:
                if read_size != file_size:
                    with file_path.open("rb") as file_obj:
                        file_obj.seek(read_offset)
                        # Bound the read to the computed window: a growing
                        # log could otherwise append bytes between the stat
                        # above and this read, pushing the transfer (and
                        # the memory peak) past MAX_FILE_CONTENT_BYTES.
                        raw_data = file_obj.read(read_size)
                    if truncated:
                        # The seek lands on an arbitrary byte, possibly inside
                        # a multi-byte character.  Align to the next newline
                        # ('\n' never occurs inside UTF-8/GBK/Big5/Shift-JIS
                        # sequences) so callers always get complete lines;
                        # decode then uses "replace" as a last resort for
                        # windows without any newline at all.
                        newline_pos = raw_data.find(b"\n")
                        if newline_pos >= 0:
                            raw_data = raw_data[newline_pos + 1:]
                    if encoding == "auto":
                        return _decode_bytes_auto(raw_data, errors="replace")
                    return raw_data.decode(encoding, errors="replace"), encoding
                if encoding == "auto":
                    return _decode_bytes_auto(file_path.read_bytes())
                return file_path.read_text(encoding=encoding), encoding

            try:
                data, used_encoding = read_file_with_encoding(full_path, encoding_arg)
            except (LookupError, UnicodeDecodeError) as exc:
                self._write_json(400, {"error": "invalid_encoding", "detail": str(exc)})
                return
            except OSError as exc:
                self._write_json(500, {"error": str(exc)})
                return
            body = data.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Original-Encoding", used_encoding)
            self.send_header("X-Truncated", "1" if truncated else "0")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return

        if path == "/file-api/download":
            self._handle_file_download(query)
            return

        if path == "/file-api/ws-debug-config":
            self._write_json(
                200,
                {
                    "wsDisableCompress": bool(type(self).ws_disable_compress),
                },
            )
            return

        self._write_json(404, {"error": "not_found"})

    def _handle_file_download(self, query: dict[str, str]) -> None:
        """处理 ``/file-api/download``（Phase 2 迁移：代理目标 AgentServer）。

        - Gateway 侧保留 token 校验作为第一道防线；本进程 secret 能校验通过的
          token（单机同目录 / 部署侧签发）保持原有下载范围；
        - 内容与路径判定由目标 AgentServer 在其注入目录执行。若 token 能由
          单用户本地 secret 验证，则 AgentServer 不可达时可安全回退到同一用户
          目录的本地读取；AgentOS token 无法由 Gateway 验证，因此始终不回退。
        """
        token = query.get("token", "")
        if not token:
            self._write_json(400, {"error": "missing_token"})
            return

        # AgentOS 的浏览器入口是本静态服务（通常 5173），而实际能够按用户
        # sandbox 下载文件的是 WebChannel（api_target，通常 19000）。send_file
        # 已在 URL 中附带 user_id；直接将同一请求转发到 WebChannel，避免再按
        # 单机 AgentServer HTTP bridge（18092）解析并错误返回 503。
        if _uses_agentos_routing() and query.get("user_id", "").strip():
            # Download bodies can be arbitrarily large; forward them chunked
            # instead of buffering the whole upstream response in memory.
            self._proxy_http(stream_response=True)
            return

        try:
            from jiuwenswarm.agents.harness.common.tools.web_file_download import (
                PURPOSE_ASSET_EXPORT,
                PURPOSE_SKILL_CONTENT_IMAGE,
                rejection_reason_for_deliverable,
                validate_file_download_token,
            )
            from jiuwenswarm.server.runtime.skill.skill_content_images import (
                extract_request_session_id,
                resolve_skill_content_image_file,
                validate_skill_content_image_payload,
            )
            from jiuwenswarm.server.runtime.skill.skill_files import SkillFilesError
        except ImportError:
            self._write_json(500, {"error": "download_module_unavailable"})
            return

        # Delivered artifacts remain valid even when legacy tokens contain exp.
        # Signature verification is still mandatory; scoped image tokens below
        # retain their original lifetime and session constraints.
        payload = validate_file_download_token(token, check_expiry=False)
        # Skill 正文图片 token intentionally does not carry an absolute path.
        # In the legacy shared-directory layout it must therefore be resolved
        # through the skill manifest before entering the generic file bridge.
        if payload is not None and str(payload.get("purpose") or "") == PURPOSE_SKILL_CONTENT_IMAGE:
            if validate_file_download_token(token, check_expiry=True) is None:
                self._write_json(403, {"error": "invalid_or_expired_token"})
                return
            request_sid = extract_request_session_id(query=query, headers=self.headers)
            error = validate_skill_content_image_payload(
                payload, request_session_id=request_sid
            )
            if error:
                self._write_json(403, {"error": error})
                return
            version_value = payload.get("version")
            version = str(version_value).strip() if version_value else None
            try:
                file_path, _ = resolve_skill_content_image_file(
                    name=str(payload.get("name") or ""),
                    version=version,
                    relative_path=str(payload.get("relative_path") or ""),
                )
            except SkillFilesError as exc:
                code = str(exc.code or "")
                self._write_json(
                    404 if code in {"SKILL_NOT_FOUND", "SKILL_VERSION_NOT_FOUND"} else 403,
                    {
                        "error": "file_not_found"
                        if code in {"SKILL_NOT_FOUND", "SKILL_VERSION_NOT_FOUND"}
                        else "forbidden_path",
                        "code": code,
                    },
                )
                return
            self._serve_verified_local_download(str(file_path), inline=True)
            return
        # 资产导出 token 为短时效令牌，不享受交付产物的过期豁免：过期即 403，
        # 未过期则继续走下方通用文件桥（含 AgentOS 代理）。
        if payload is not None and str(payload.get("purpose") or "") == PURPOSE_ASSET_EXPORT:
            if validate_file_download_token(token, check_expiry=True) is None:
                self._write_json(403, {"error": "invalid_or_expired_token"})
                return
        verified_download_name: str | None = None
        if payload is not None:
            # 本进程 secret 能校验并不意味着 token 的路径位于 Gateway 宿主机。
            # AgentOS 的部署与用户 AgentServer 可能共用下载密钥；此时 token
            # 仍可被 Gateway 验证，但 ``path`` 是用户容器内路径，必须先按 token
            # 携带的 bridge 地址代理给目标 AgentServer，不能在这里误判 404。
            file_path = str(payload.get("path") or "")
            if payload.get("kind") == "verified_asset_v1":
                verified_download_name = str(payload.get("name") or "")
            has_target_bridge = bool(
                str(payload.get("download_http_base") or "").strip()
            )
            if not file_path or (not has_target_bridge and not os.path.isfile(file_path)):
                self._write_json(404, {"error": "file_not_found"})
                return
            rejection_reason = rejection_reason_for_deliverable(file_path)
            if rejection_reason:
                # A link or a system file must not reach the user through a download.
                self.logger.warning("[file-api/download] 拒绝下载 path=%s reason=%s", file_path, rejection_reason)
                self._write_json(403, {"error": "forbidden_path"})
                return

            # Legacy Gateway and AgentServer deliberately share this verified
            # directory.  Do not proxy these downloads to the AgentServer WS
            # port: it is not an HTTP file server.  Routed tokens carry their
            # explicit bridge address and continue through the proxy below.
            if not has_target_bridge:
                raw_inline = query.get("inline")
                if isinstance(raw_inline, list):
                    raw_inline = raw_inline[0] if raw_inline else ""
                inline = str(raw_inline or "").strip().lower() in {"1", "true"}
                _SpaStaticHandler._serve_verified_local_download(
                    self,
                    file_path,
                    inline=inline,
                    download_name=verified_download_name,
                )
                return

        # 代理到目标 AgentServer（AgentOS 下 token 由用户 AgentServer secret 签发，
        # Gateway 校验必然失败，仍转发由 AgentServer 做最终校验与路径判定）。
        raw_inline = query.get("inline")
        if isinstance(raw_inline, list):
            raw_inline = raw_inline[0] if raw_inline else ""
        inline = str(raw_inline or "").strip().lower() in {"1", "true"}
        if self._proxy_file_download(token, inline=inline):
            return

        # In the legacy single-user layout Gateway and AgentServer share the
        # same verified user directory.  Preserve the pre-AgentOS availability
        # contract only when that local file is actually present.  A token for
        # a routed AgentServer may be locally verifiable when deployments reuse
        # the same secret, but it must never fall back to the Gateway directory.
        if payload is not None and os.path.isfile(file_path):
            _SpaStaticHandler._serve_verified_local_download(
                self,
                file_path,
                inline=inline,
                download_name=verified_download_name,
            )
            return

        self.logger.warning("[file-api/download] 目标 AgentServer 不可达: token=%s...", token[:8])
        self._write_json(503, {"error": "agent_server_unavailable"})

    def _serve_verified_local_download(
        self,
        file_path: str,
        *,
        inline: bool,
        download_name: str | None = None,
    ) -> None:
        """Stream a token-verified legacy single-user file with Range support."""
        try:
            file_size = os.path.getsize(file_path)
            file_name = os.path.basename(str(download_name or "").replace("\\", "/"))
            if not file_name:
                file_name = os.path.basename(file_path)
            from jiuwenswarm.common.file_download_token import (
                guess_download_mime_type,
            )

            mime_type = guess_download_mime_type(file_name)
            # Only an inline document can run script in this origin; attachments
            # are downloaded, so they keep ``nosniff`` alone.
            secured_mime = (
                _declared_mime_type(mime_type, Path(file_path), file_name)
                if inline
                else ""
            )
            byte_range = None
            range_header = self.headers.get("Range")
            if range_header:
                byte_range = _parse_single_byte_range(range_header, file_size)
                if byte_range is None:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self._apply_raw_file_security_headers(secured_mime)
                    self.end_headers()
                    return
            start, end = byte_range or (0, max(0, file_size - 1))
            content_length = 0 if file_size == 0 else end - start + 1
            self.send_response(206 if byte_range is not None else 200)
            self.send_header(
                "Content-Type",
                _text_content_type(mime_type, Path(file_path), file_name),
            )
            self.send_header("Content-Length", str(content_length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header(
                "Content-Disposition",
                f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(file_name, safe='')}",
            )
            self.send_header("Cache-Control", "no-store")
            self._apply_raw_file_security_headers(secured_mime)
            if byte_range is not None:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.end_headers()
            if self.command != "HEAD":
                with open(file_path, "rb") as file_handle:
                    file_handle.seek(start)
                    remaining = content_length
                    while remaining > 0:
                        chunk = file_handle.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
        except Exception as exc:  # noqa: BLE001
            self.log_error("file download error: %s", exc)
            self._write_json(500, {"error": "download_failed", "detail": str(exc)})

    def _proxy_file_download(self, token: str, *, inline: bool = False) -> bool:
        """把下载请求代理到目标 AgentServer 的 HTTP 端点并流式回传。

        - 透传 ``inline`` 查询参数与 ``Range`` 请求头（AgentServer 侧解析）；
        - 透传上游全部相关响应头（Content-Type/Length/Disposition、
          Accept-Ranges/Content-Range、Cache-Control）与状态码（200/206/416）；
        - 上游 4xx/5xx（如 AgentServer 校验 token 失败 403、文件缺失 404）
          原样透传，避免误报 503；仅网络级不可达返回 False（→ 503）；
        - 返回值语义：True 表示响应头已完整写出（含 body 中途断流——此时
          连接已标记关闭，截断即错误信号）；False 仅表示请求尚未发出或
          响应头尚未写出，调用方才可以安全回退本地下载或返回 503。
        """
        headers_sent = False
        try:
            import urllib.error
            import urllib.request
            import shutil

            base = resolve_agent_http_base_for_token(
                token, endpoint="download"
            ) or _resolve_agent_http_base()
            query_parts = [f"token={quote(token, safe='')}"]
            if inline:
                query_parts.append("inline=1")
            url = f"{base}/file-api/download?{'&'.join(query_parts)}"
            headers: dict[str, str] = {}
            range_header = self.headers.get("Range")
            if range_header:
                headers["Range"] = range_header
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as upstream:  # noqa: S310
                status = int(getattr(upstream, "status", 200))
                self.send_response(status)
                for header_name in (
                    "Content-Type",
                    "Content-Length",
                    "Content-Disposition",
                    "Accept-Ranges",
                    "Content-Range",
                    "Cache-Control",
                ):
                    value = upstream.headers.get(header_name)
                    if value:
                        self.send_header(header_name, value)
                # The frontend requests ``inline=1`` so the desktop browser can
                # render HTML/Markdown instead of saving it. An inline document
                # from upstream needs the same hardening as the local paths,
                # otherwise its script would run in this origin. Only an
                # explicit ``attachment`` disposition makes the browser save the
                # body; a missing header still renders inline, so every other
                # response is treated as a document. A missing Content-Type is
                # hardened too because ``nosniff`` does not prevent sniffing for
                # top-level navigations.
                content_type = str(upstream.headers.get("Content-Type") or "")
                disposition = str(upstream.headers.get("Content-Disposition") or "")
                inline_document = inline or "attachment" not in disposition.lower()
                self._apply_raw_file_security_headers(
                    (content_type or "text/html") if inline_document else ""
                )
                self.end_headers()
                headers_sent = True
                if self.command != "HEAD":
                    shutil.copyfileobj(upstream, self.wfile, length=65536)
            return True
        except urllib.error.HTTPError as exc:
            # 上游返回 4xx/5xx（403 token 无效/越界、404 缺失、416 非法 Range 等）：
            # 透传状态码与 body，保持错误语义不混淆为 503。
            body = b""
            try:
                body = exc.read()
            except Exception:  # noqa: BLE001
                body = b""
            try:
                self.send_response(int(exc.code))
                self.send_header(
                    "Content-Type",
                    exc.headers.get("Content-Type", "application/json; charset=utf-8")
                    if exc.headers
                    else "application/json; charset=utf-8",
                )
                self.send_header("Content-Length", str(len(body)))
                if exc.headers and exc.headers.get("Content-Range"):
                    self.send_header("Content-Range", exc.headers.get("Content-Range"))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except Exception:  # noqa: BLE001
                pass
            return True
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("[file-api/download] 代理转发失败: %s", exc)
            if headers_sent:
                # The response head (and likely a partial body) already went out
                # on this socket. Writing a second response — a local-file retry
                # or an error JSON — would corrupt the download stream, so mark
                # the connection for closure and report the response as handled;
                # the truncation itself is the client-visible failure signal.
                self.close_connection = True
                return True
            return False

    def _handle_file_upload_proxy(self, parsed) -> None:
        """处理 ``POST /file-api/upload``（Phase 2 HTTP bridge 上传代理）。

        读取客户端上传 body 后转发到目标 AgentServer 的上传端点（不落盘
        Gateway），由 AgentServer 校验 upload token 并落盘注入目录。
        AgentServer 不可达 → 503 可重试错误（方案 §8 禁止本地 fallback）。
        """
        query = parse_qs(parsed.query)
        token = (query.get("token") or [""])[0]
        if not token:
            self._write_json(400, {"error": "missing_token"})
            return
        try:
            content_length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            self._write_json(400, {"error": "invalid_content_length"})
            return
        if content_length <= 0:
            self._write_json(400, {"error": "empty_body"})
            return

        # The legacy Gateway and AgentServer share one verified user directory.
        # Its upload token has no routed HTTP base, so persist it locally rather
        # than forwarding to the AgentServer's nonexistent HTTP upload listener.
        if not _uses_agentos_routing():
            try:
                from jiuwenswarm.agents.harness.common.tools.web_file_download import (
                    validate_file_download_token,
                )
                from jiuwenswarm.common.paths import get_user_workspace_dir as _get_user_workspace_dir

                payload = validate_file_download_token(token)
                target_rel_path = str((payload or {}).get("path") or "").strip()
                if payload is not None and target_rel_path and not payload.get("upload_http_base"):
                    root = Path(_get_user_workspace_dir()).resolve()
                    target = (root / target_rel_path).resolve()
                    if root not in target.parents:
                        self._write_json(403, {"error": "forbidden_path"})
                        return
                    body = self.rfile.read(content_length)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(body)
                    self._write_json(200, {"path": str(target), "size": len(body)})
                    return
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("[file-api/upload] local legacy persist failed: %s", exc)
                self._write_json(500, {"error": "upload_failed"})
                return

        import urllib.error
        import urllib.request

        base = resolve_agent_http_base_for_token(
            token, endpoint="upload"
        ) or _resolve_agent_upload_base()
        url = f"{base}/file-api/upload?token={quote(token, safe='')}"
        body = self.rfile.read(content_length)
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/octet-stream", "Content-Length": str(len(body))},
        )
        try:
            with urllib.request.urlopen(req, timeout=300) as upstream:  # noqa: S310
                status = int(getattr(upstream, "status", 200))
                raw = upstream.read()
        except urllib.error.HTTPError as exc:
            # 上游校验/落盘失败（403 越界、400 非法 token 等）：透传状态码与 body
            raw = b""
            try:
                raw = exc.read()
            except Exception:  # noqa: BLE001
                raw = b""
            status = int(exc.code)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("[file-api/upload] 代理转发失败: %s", exc)
            self._write_json(503, {"error": "agent_server_unavailable"})
            return
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _handle_skill_sync_post(self, parsed) -> None:
        """POST /skill-sync/{diff,package,apply}：Server/Client 分离部署技能同步."""
        try:
            _ensure_agentcore_logging()
            from jiuwenswarm.server.runtime.skill import skill_sync_http
            from jiuwenswarm.server.runtime.skill.skill_manager import SkillRpcError
        except ImportError as exc:
            self.log_error("skill sync module unavailable: %s", exc)
            self._write_json(
                500,
                {
                    "code": "SKILL_SYNC_PACKAGE_FAILED",
                    "message": "skill-sync 模块不可用",
                    "error": "skill-sync 模块不可用",
                },
            )
            return

        authorization = self.headers.get("Authorization", "")
        # 读 body 前完成鉴权与 Content-Length 预检（未鉴权连接不得
        # 强制服务器读入任意大小的 body；apply 超限直接 413）
        content_length_raw = self.headers.get("Content-Length", "")
        try:
            content_length = int(content_length_raw) if content_length_raw else 0
        except ValueError:
            # 与 skill_sync_http_error_body 一致的三字段结构（code/message/
            # error），按 code 解析的客户端不失配
            self._write_json(
                400,
                skill_sync_http.skill_sync_http_error_body(
                    "SKILL_SYNC_INVALID_PAYLOAD", "Content-Length 不是有效整数"
                ),
            )
            return
        try:
            skill_sync_http.precheck_skill_sync_request(
                authorization=authorization,
                path=parsed.path,
                content_length=content_length,
            )
        except SkillRpcError as exc:
            status = skill_sync_http.skill_sync_http_error_status(exc.code)
            self._write_json(
                status, skill_sync_http.skill_sync_http_error_body(exc.code, exc.message)
            )
            return
        except Exception as exc:  # noqa: BLE001
            # 预检兜底：任何未预期异常（如畸形 header 触发的解析错误）
            # 都不得冒泡到 BaseHTTPRequestHandler 打印 traceback 断连
            self.log_error("skill-sync precheck failed: %s", exc)
            self._write_json(
                400,
                skill_sync_http.skill_sync_http_error_body(
                    "SKILL_SYNC_INVALID_PAYLOAD", "请求预检失败"
                ),
            )
            return

        if parsed.path == "/skill-sync/diff":
            status, payload = skill_sync_http.handle_sync_diff_http(
                authorization=authorization,
                body=self._read_request_body(),
            )
            self._write_json(status, payload)
            return

        if parsed.path == "/skill-sync/package":
            status, payload = skill_sync_http.handle_sync_package_http(
                authorization=authorization,
                body=self._read_request_body(),
                send_file=self._send_skill_sync_zip,
            )
            if payload is not None:
                self._write_json(status, payload)
            return

        if parsed.path == "/skill-sync/apply":
            status, payload = skill_sync_http.handle_sync_apply_http(
                authorization=authorization,
                content_type=self.headers.get("Content-Type", ""),
                body=self._read_request_body(),
                content_length=content_length,
            )
            self._write_json(status, payload)
            return

        self._write_json(404, {"error": "not_found"})

    def _send_skill_sync_zip(
        self, zip_path: Path, filename: str, sha256: str, size: int
    ) -> None:
        """整包临时文件回写响应头后流式发送（X-Package-Sha256 覆盖整个 body）."""
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header(
            "Content-Disposition", f'attachment; filename="{filename}"'
        )
        self.send_header("X-Package-Sha256", sha256)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command == "HEAD":
            return
        with zip_path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                self.wfile.write(chunk)

    def _handle_file_api_post(self, parsed) -> None:
        # Browsers always send Sec-Fetch-Site on navigations/fetches. Reject
        # cross-site POSTs before any mutating /file-api route runs so a
        # foreign HTML form cannot drive localhost skills/upload/import/etc.
        # Missing header (curl, native clients) is left alone.
        fetch_site = str(
            self.headers.get("Sec-Fetch-Site")
            or self.headers.get("sec-fetch-site")
            or ""
        ).strip().lower()
        if fetch_site == "cross-site":
            logger = getattr(self, "logger", None)
            if logger is not None:
                logger.warning(
                    "file-api cross-site request rejected: path=%s",
                    parsed.path,
                )
            self._write_json(403, {"error": "forbidden_origin"})
            return
        if parsed.path == "/file-api/skills/upload-temp":
            self._handle_skills_upload_temp()
            return
        if parsed.path == "/file-api/assets/upload-temp":
            self._handle_assets_upload_temp()
            return
        if parsed.path == "/file-api/assets/upload-discard":
            self._handle_assets_upload_discard()
            return
        if parsed.path == "/file-api/skills/upload-discard":
            self._handle_skills_upload_discard()
            return
        if parsed.path == "/file-api/external-cli/custom-agents":
            self._handle_custom_agent_upload()
            return
        if parsed.path == "/file-api/skills/import":
            self._handle_skills_import_upload()
            return
        if parsed.path == "/file-api/skills/create-from-knowledge":
            self._handle_skills_create_from_knowledge()
            return

        if _uses_agentos_routing() and parsed.path in {
            "/file-api/rebuild-agent-data",
            "/file-api/file-content",
        }:
            self._write_json(503, {"error": "agentserver_file_rpc_required"})
            return
        if parsed.path == "/file-api/rebuild-agent-data":
            try:
                _generate_agent_data()
            except Exception as exc:  # noqa: BLE001
                self._write_json(500, {"error": "rebuild_failed", "detail": str(exc)})
                return

            self._write_json(200, {"ok": True})
            return

        if parsed.path == "/file-api/upload":
            if self._is_designer_upload(parsed):
                self._handle_designer_upload()
            else:
                self._handle_file_upload_proxy(parsed)
            return

        if parsed.path == "/file-api/file-content":
            length = self._parse_content_length()
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                payload = json.loads(raw.decode("utf-8") if raw else "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._write_json(400, {"error": "invalid_json"})
                return
            if not isinstance(payload, dict):
                self._write_json(400, {"error": "invalid_json"})
                return

            request_path = payload.get("path")
            request_content = payload.get("content")
            if not isinstance(request_path, str) or not request_path.strip():
                self._write_json(400, {"error": "missing_file_path"})
                return
            if not isinstance(request_content, str):
                self._write_json(400, {"error": "missing_file_content"})
                return

            full_path = self._resolve_project_path(request_path)
            if not self._is_path_under_allowed_root(full_path):
                self._write_json(403, {"error": "forbidden_path"})
                return
            if not self._is_markdown(full_path):
                self._write_json(400, {"error": "only_markdown_supported"})
                return
            if not full_path.exists():
                self._write_json(404, {"error": "file_not_found"})
                return

            try:
                full_path.write_text(request_content, encoding="utf-8")
            except OSError as exc:
                self._write_json(500, {"error": str(exc)})
                return
            self._write_json(200, {"ok": True})
            return

        if parsed.path == "/file-api/ws-debug-config":
            length = self._parse_content_length()
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                payload = json.loads(raw.decode("utf-8") if raw else "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._write_json(400, {"error": "invalid_json"})
                return
            if not isinstance(payload, dict):
                self._write_json(400, {"error": "invalid_json"})
                return

            ws_disable_compress = payload.get("wsDisableCompress")
            if not isinstance(ws_disable_compress, bool):
                self._write_json(400, {"error": "invalid_ws_disable_compress"})
                return

            type(self).ws_disable_compress = ws_disable_compress
            self.logger.info(
                "[jiuwenswarm-web] ws disable compress updated: %s",
                ws_disable_compress,
            )
            self._write_json(200, {"ok": True, "wsDisableCompress": ws_disable_compress})
            return

        self._write_json(404, {"error": "not_found"})

    def _parse_content_length(self) -> int:
        raw = self.headers.get("Content-Length", "0") or "0"
        try:
            return int(raw)
        except (TypeError, ValueError) as exc:
            raise _BadRequestError("invalid_content_length") from exc

    def _read_request_body(self) -> bytes:
        length = self._parse_content_length()
        return self.rfile.read(length) if length > 0 else b""

    def _handle_skills_upload_temp(self) -> None:
        from jiuwenswarm.server.runtime.skill.skills_multipart_http import (
            SKILL_UPLOAD_MAX_REQUEST_BYTES,
            SKILL_ZIP_MAX_UPLOAD_BYTES,
            format_size_mb,
            handle_skills_upload_temp_http,
            skill_http_error_body,
        )

        length = self._parse_content_length()
        if length > SKILL_UPLOAD_MAX_REQUEST_BYTES:
            self._discard_request_body(length)
            # 413 必须携带 detail_key 与 size/limit 插值参数：前端对 413 缺参
            # 会回退通用"文件上传失败，请重试"，误导用户重试必然再失败。参数
            # 口径与 skills_multipart_http 内部路径保持一致。
            self._write_json(
                413,
                skill_http_error_body(
                    "SKILL_FILE_TOO_LARGE",
                    "上传包超过限制",
                    detail_key="skills.errors.skillPackageTooLarge",
                    detail_params={
                        "sizeMB": format_size_mb(length),
                        "limitMB": format_size_mb(SKILL_ZIP_MAX_UPLOAD_BYTES),
                    },
                ),
            )
            return
        status, payload = handle_skills_upload_temp_http(
            content_type=self.headers.get("Content-Type", ""),
            body=self._read_request_body(),
        )
        self._write_json(status, payload)

    def _handle_assets_upload_temp(self) -> None:
        from jiuwenswarm.server.runtime.assets.upload_http import (
            MAX_ASSETS_UPLOAD_BYTES,
            handle_assets_upload_temp_http,
        )

        length = self._parse_content_length()
        if length > MAX_ASSETS_UPLOAD_BYTES:
            # 不消费请求体就提前应答会复位连接，浏览器收不到 413 JSON
            # 而报 "Failed to fetch"（与 _handle_designer_upload 同一处理）。
            self._discard_request_body(length)
            self._write_json(
                413,
                {
                    "code": "ASSET_LIMIT_EXCEEDED",
                    "message": "upload too large",
                    "error": "upload too large",
                },
            )
            return
        status, payload = handle_assets_upload_temp_http(
            content_type=self.headers.get("Content-Type", ""),
            body=self._read_request_body(),
        )
        self._write_json(status, payload)

    def _handle_assets_upload_discard(self) -> None:
        from jiuwenswarm.server.runtime.assets.upload_http import (
            MAX_ASSETS_DISCARD_BYTES,
            AssetErrorCode,
            asset_http_error_body,
            handle_assets_upload_discard_http,
        )

        length = self._parse_content_length()
        if length > MAX_ASSETS_DISCARD_BYTES:
            # 先消费请求体再应答：未读完就回包会复位连接，浏览器收不到 413 JSON
            # （与 _handle_skills_upload_discard 同一处理）。
            self._discard_request_body(length)
            self._write_json(
                413,
                asset_http_error_body(AssetErrorCode.LIMIT_EXCEEDED, "请求体超过限制"),
            )
            return
        status, payload = handle_assets_upload_discard_http(body=self._read_request_body())
        self._write_json(status, payload)

    def _handle_skills_upload_discard(self) -> None:
        from jiuwenswarm.server.runtime.skill.skills_multipart_http import (
            SKILL_UPLOAD_DISCARD_MAX_REQUEST_BYTES,
            discard_skill_upload,
            skill_http_error_body,
        )

        length = self._parse_content_length()
        if length > SKILL_UPLOAD_DISCARD_MAX_REQUEST_BYTES:
            # 先消费请求体再应答：未读完就回包会复位连接，浏览器收不到 413 JSON
            # （与 _handle_skills_upload_temp 同一处理）。
            self._discard_request_body(length)
            self._write_json(
                413,
                skill_http_error_body("SKILL_FILE_TOO_LARGE", "请求体超过限制"),
            )
            return
        try:
            payload = json.loads(self._read_request_body().decode("utf-8") or "{}")
        except ValueError:
            self._write_json(
                400,
                skill_http_error_body("SKILL_INVALID_PACKAGE", "请求体不是合法 JSON"),
            )
            return
        path_value = payload.get("path") if isinstance(payload, dict) else None
        if not isinstance(path_value, str):
            self._write_json(
                400,
                skill_http_error_body("SKILL_UNSAFE_PATH", "缺少 path 字段"),
            )
            return
        self._write_json(200, {"ok": True, "discarded": discard_skill_upload(path_value)})

    def _handle_custom_agent_upload(self) -> None:
        from jiuwenswarm.channels.web.custom_agent_upload_http import (
            MAX_CUSTOM_AGENT_UPLOAD_BYTES,
            handle_custom_agent_upload_http,
        )

        length = self._parse_content_length()
        # Custom agents install into this machine's user workspace, which a
        # routed multi-user AgentServer does not share.
        if _uses_agentos_routing():
            self._discard_request_body(length)
            self._write_json(503, {"error": "custom agents are not supported in AgentOS mode"})
            return
        if length > MAX_CUSTOM_AGENT_UPLOAD_BYTES:
            self._discard_request_body(length)
            self._write_json(413, {"error": "upload too large"})
            return
        status, payload = handle_custom_agent_upload_http(
            content_type=self.headers.get("Content-Type", ""),
            body=self.rfile.read(length) if length > 0 else b"",
        )
        self._write_json(status, payload)

    def _is_designer_upload(self, parsed) -> bool:
        if parse_qs(parsed.query).get("token"):
            return False
        return "multipart/form-data" in self.headers.get("Content-Type", "").lower()

    def _discard_request_body(self, length: int) -> None:
        # Answering before the body is consumed resets the connection, which
        # the browser reports as "Failed to fetch" instead of the JSON error.
        if length <= 0:
            return
        previous_timeout = self.connection.gettimeout()
        try:
            self.connection.settimeout(self._REJECTED_UPLOAD_DRAIN_IDLE_TIMEOUT)
            remaining = length
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 1024 * 1024))
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            # A stalled or broken peer cannot be drained; stop blocking this
            # connection's thread and close it after the error response.
            self.close_connection = True
        finally:
            try:
                self.connection.settimeout(previous_timeout)
            except OSError:
                pass

    def _handle_designer_upload(self) -> None:
        from jiuwenswarm.channels.web.designer_upload_http import (
            MAX_DESIGNER_UPLOAD_REQUEST_BYTES,
            handle_designer_upload_http,
        )

        length = self._parse_content_length()
        # A routed AgentServer keeps uploads in a per-user sandbox this process cannot write.
        if _uses_agentos_routing():
            self._discard_request_body(length)
            self._write_json(503, {"error": "agentserver_file_rpc_required"})
            return
        if length > MAX_DESIGNER_UPLOAD_REQUEST_BYTES:
            self._discard_request_body(length)
            self._write_json(413, {"error": "file_too_large", "files": [], "errors": [{"error": "file_too_large"}]})
            return
        status, payload = handle_designer_upload_http(
            content_type=self.headers.get("Content-Type", ""),
            body=self.rfile,
            length=length,
            workspace_root=Path(self.workspace_root),
        )
        self._write_json(status, payload)

    def _handle_skills_import_upload(self) -> None:
        try:
            from jiuwenswarm.server.runtime.skill.skills_multipart_http import (
                handle_skills_import_http,
            )
        except ImportError as exc:
            self.log_error("skills import module unavailable: %s", exc)
            self._write_json(500, {"code": "SKILL_INVALID_PACKAGE", "message": "import 模块不可用", "error": "import 模块不可用"})
            return
        content_type = self.headers.get("Content-Type", "")
        body = self._read_request_body()
        status, payload = handle_skills_import_http(
            content_type=content_type,
            body=body,
            use_local_manager=True,
        )
        self._write_json(status, payload)

    def _handle_skills_create_from_knowledge(self) -> None:
        try:
            from jiuwenswarm.server.runtime.skill.skills_multipart_http import (
                handle_skills_create_from_knowledge_http,
            )
        except ImportError as exc:
            self.log_error("skills create-from-knowledge module unavailable: %s", exc)
            self._write_json(
                500,
                {
                    "code": "SKILL_INVALID_PACKAGE",
                    "message": "create-from-knowledge 模块不可用",
                    "error": "create-from-knowledge 模块不可用",
                },
            )
            return
        content_type = self.headers.get("Content-Type", "")
        body = self._read_request_body()
        status, payload = handle_skills_create_from_knowledge_http(
            content_type=content_type,
            body=body,
        )
        self._write_json(status, payload)

    def _write_splash_hint(self) -> None:
        from jiuwenswarm.channels.web.webui_startup import webui_splash_candidates

        self._write_json(200, {
            "candidates": _splash_candidates(),
            "appearance": _appearance_providers(),
            "webuiCandidates": webui_splash_candidates(_get_user_workspace_dir()),
        })

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        if self._is_service_request():
            return True
        if not self.vite_managed:
            return True
        # Keep the internal listener scoped to the routes delegated by Vite.
        path = urlparse(self.path).path
        read = self.command in {"GET", "HEAD"}
        recovery = self._system_plugin_recovery_route(path)
        if recovery is not None:
            # A prefixed recovery path must not bypass Vite's loopback check.
            if path == self._SYSTEM_PLUGIN_RECOVERY_PATH + recovery and (read or self.command == "POST"):
                return True
        elif read and (path == SPLASH_HINT_PATH or path.startswith("/webui/")):
            return True
        self.send_error(404 if read else 405)
        return False

    def do_GET(self) -> None:  # noqa: N802
        if self._dispatch_web_access():
            return
        parsed = urlparse(self.path)
        if self._dispatch_system_plugin_recovery(parsed):
            return
        if self._dispatch_office_addins(parsed):
            return
        if parsed.path == "/oauth/hub/callback":
            from jiuwenswarm.channels.web.hub_oauth import complete

            query = {key: values[0] for key, values in parse_qs(parsed.query, keep_blank_values=True).items()}
            status, _ = complete(query)
            self.send_response(303 if status == 200 else status)
            if status == 200:
                self.send_header("Location", "/oauth/hub/done")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if parsed.path == SPLASH_HINT_PATH:
            self._write_splash_hint()
            return
        if parsed.path == "/oauth/hub/done":
            body = (
                '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                '<title>授权已完成</title><script>window.close()</script>'
                '<p>授权已完成。如果此标签页没有自动关闭，请手动关闭并返回 JiuwenSwarm。</p>'
                '</html>'
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self._is_share_api_route():
            self._handle_share_api_get(parsed)
            return
        if self._is_file_api_route():
            try:
                self._handle_file_api_get(parsed)
            except _BadRequestError as exc:
                self._write_json(400, {"error": str(exc)})
            return
        if self._dispatch_proxy():
            return
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        if self._dispatch_web_access():
            return
        parsed = urlparse(self.path)
        if self._dispatch_system_plugin_recovery(parsed):
            return
        if self._dispatch_office_addins(parsed):
            return
        if parsed.path in {"/marketplace-oauth/hub/start", "/marketplace-oauth/hub/result"}:
            from jiuwenswarm.channels.web.hub_oauth import result, start

            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4096:
                    raise ValueError("invalid length")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("invalid payload")
            except ValueError:
                self._write_json(400, {"error": "invalid_request"})
                return
            if parsed.path.endswith("/start"):
                status, response = start(payload.get("provider", ""), self.headers.get("Host", ""))
            else:
                status, response = result(payload.get("flow", ""), payload.get("claim", ""))
            data = json.dumps(response, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self._is_share_api_route():
            self._handle_share_api_post(parsed)
            return
        # 技能同步接口为独立 /skill-sync/* 路径（不属 /file-api 命名空间），
        # 必须在 do_POST 顶层接入而非 _handle_file_api_post（设计文档第 7 节）。
        if self._is_skill_sync_route():
            self._handle_skill_sync_post(parsed)
            return
        if self._is_file_api_route():
            try:
                self._handle_file_api_post(parsed)
            except _BadRequestError as exc:
                self._write_json(400, {"error": str(exc)})
            return
        if self._dispatch_proxy():
            return
        self.send_error(405, "method not allowed")

    def do_PUT(self) -> None:  # noqa: N802
        if self._dispatch_web_access():
            return
        if self._dispatch_proxy():
            return
        self.send_error(405, "method not allowed")

    def do_PATCH(self) -> None:  # noqa: N802
        if self._dispatch_web_access():
            return
        if self._dispatch_proxy():
            return
        self.send_error(405, "method not allowed")

    def do_DELETE(self) -> None:  # noqa: N802
        if self._dispatch_web_access():
            return
        if self._dispatch_proxy():
            return
        self.send_error(405, "method not allowed")

    def do_OPTIONS(self) -> None:  # noqa: N802
        if self._dispatch_web_access():
            return
        if self._dispatch_proxy():
            return
        self.send_error(405, "method not allowed")

    def do_HEAD(self) -> None:  # noqa: N802
        if self._dispatch_web_access():
            return
        parsed = urlparse(self.path)
        if self._dispatch_system_plugin_recovery(parsed):
            return
        if self.vite_managed and parsed.path == SPLASH_HINT_PATH:
            self._write_splash_hint()
            return
        if self._is_share_api_route():
            self._handle_share_api_get(parsed)
            return
        if self._is_file_api_route():
            try:
                self._handle_file_api_get(parsed)
            except _BadRequestError as exc:
                self._write_json(400, {"error": str(exc)})
            return
        if self._dispatch_proxy():
            return
        super().do_HEAD()

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        self.logger.info("%s - %s", self.address_string(), self._redact_desktop_token(format % args))

    def log_error(self, format: str, *args) -> None:  # noqa: A002
        self.logger.error("%s - %s", self.address_string(), self._redact_desktop_token(format % args))

    def _redact_desktop_token(self, message: str) -> str:
        message = re.sub(r"([?&]dt=)[^&\s\"#]*", r"\1[REDACTED]", message)
        message = re.sub(r"([?&]oauth_session=)[^&\s\"#]*", r"\1[REDACTED]", message)
        if self.desktop_token:
            message = message.replace(quote(self.desktop_token, safe=""), "[REDACTED]")
            message = message.replace(self.desktop_token, "[REDACTED]")
        return message

    # Vite 产物文件名携带内容哈希（assets/<name>-<hash>.<ext>），内容变更即
    # 换文件名，可安全长缓存（immutable 让浏览器跳过条件请求）；index.html
    # 与 SPA fallback 引用的是哈希名，必须每次回源验证才能拿到新版本引用。
    _IMMUTABLE_ASSET_RE = re.compile(r"^assets/.+-[A-Za-z0-9_-]{8,}\.[A-Za-z0-9]+$")
    _IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
    _REVALIDATE_CACHE_CONTROL = "no-cache"
    _STATIC_EXTENSIONS = frozenset({
        ".js", ".mjs", ".css", ".map", ".svg", ".png", ".jpg", ".jpeg",
        ".ico", ".webp", ".gif", ".woff", ".woff2", ".ttf", ".eot",
        ".json", ".webmanifest",
    })

    @classmethod
    def _cache_control_for_static(cls, rel_path: str) -> str:
        if cls._IMMUTABLE_ASSET_RE.match(rel_path):
            return cls._IMMUTABLE_CACHE_CONTROL
        return cls._REVALIDATE_CACHE_CONTROL

    @staticmethod
    def _resolve_route_relative_static(base_dir: Path, rel_path: str) -> Path | None:
        """Map a route-prefixed static request back onto the static root.

        The Electron build emits relative asset URLs, so a full page reload on a
        nested route (for example ``/chat/assets/app-xxx.js``) asks the server
        for the file with the route prefix attached. Serving the matching file
        keeps deep links working without changing the frontend ``base``.
        """
        parts = rel_path.split("/")
        if len(parts) < 2 or "." not in parts[-1]:
            return None
        for start in range(1, len(parts)):
            # SPA routes never end in a file name, so only file-like tails are
            # rewritten; anything else keeps the regular index.html fallback.
            candidate = (base_dir.joinpath(*parts[start:])).resolve()
            try:
                in_base = os.path.commonpath([str(base_dir), str(candidate)]) == str(base_dir)
            except ValueError:
                continue
            if in_base and candidate.is_file():
                return candidate
        return None

    def _package_document_policy(self, url: str) -> str:
        """Limit an embedded HTML surface to resources from this published activation."""
        from jiuwenswarm.channels.web.webui_startup import resolve_release_path, webui_deployment_path

        host = self._clean_outer_host()
        relative = resolve_release_path(url)
        if not host or not relative or len(relative.parts) < 7:
            return "sandbox; default-src 'none'; frame-ancestors 'none'"
        directory = "/".join(relative.parts[:6])
        assets = f"{host}{webui_deployment_path()}/webui/{directory}/"
        return (
            "sandbox allow-scripts; frame-ancestors 'self'; default-src 'none'; base-uri 'none'; "
            "form-action 'none'; connect-src 'none'; worker-src 'none'; "
            f"script-src 'unsafe-inline' {assets}; style-src 'unsafe-inline' {assets}; "
            f"img-src data: {assets}; font-src {assets}; media-src {assets}"
        )

    def _host_document_policy(self) -> str | None:
        from jiuwenswarm.enterprise import is_enterprise

        if is_enterprise():
            return None
        from jiuwenswarm.channels.web.memory_portal_proxy import PORTAL_DOCUMENT_CSP, is_portal_page

        resource = urlparse(self.path).path
        if resource.startswith("/webui/releases/") and unquote(resource).lower().endswith((".html", ".htm")):
            return self._package_document_policy(resource)
        if is_portal_page(urlparse(self.path).path):
            return PORTAL_DOCUMENT_CSP
        recovery_route = self._system_plugin_recovery_route(urlparse(self.path).path)
        if recovery_route in {"/", "/proxy"}:
            return self._RECOVERY_DOCUMENT_CSP
        # Bundled pages and the trusted login callback run top-level with their
        # original origin. All other documents on this origin stay sandboxed,
        # including proxied content and files opened outside an iframe.
        if getattr(self, "_static_cache_control", None) or urlparse(self.path).path == "/api/v1/auth/callback":
            return self._TOP_LEVEL_DOCUMENT_CSP
        return self._EMBEDDABLE_DOCUMENT_CSP

    def end_headers(self) -> None:
        # 缓存策略在 send_head 里决定、这里统一落头：super().send_head() 内部
        # 就会调用 end_headers，之后再追加头已来不及。非静态路径不设置该
        # 标记，API/代理响应仍走各自的 no-store。
        document_policy = self._host_document_policy()
        if document_policy:
            self.send_header("Content-Security-Policy", document_policy)
        cache_control = getattr(self, "_static_cache_control", None)
        if cache_control:
            self._static_cache_control = None
            self.send_header("Cache-Control", cache_control)
        super().end_headers()

    def send_head(self):
        from jiuwenswarm.channels.web.webui_startup import webui_deployment_path

        # 内嵌 NUL 必须在 resolve() 之前显式拦截：POSIX 上 Path.resolve() 会抛
        # ValueError，但 Windows 上各 Python 版本行为不一致（3.11 静默在 NUL 处截断、
        # 3.12 抛异常、3.13 原样返回含 NUL 的路径），靠捕获异常无法跨平台覆盖。
        # 跨盘符（/D:/x）则由下面的 os.path.commonpath 抛 ValueError。两类都要转成
        # 400：handle_one_request 只捕获 TimeoutError，异常会穿透到 socketserver，
        # 连接被直接关掉且客户端收不到任何 HTTP 响应。
        parsed = urlparse(self.path)
        deployment_path = webui_deployment_path()
        if deployment_path and (parsed.path == deployment_path or parsed.path.startswith(deployment_path + "/")):
            parsed = parsed._replace(path=parsed.path.removeprefix(deployment_path) or "/")
            self.path = parsed.geturl()
        req_path = unquote(parsed.path)
        if "\x00" in req_path:
            self._static_cache_control = None
            self._write_json(400, {"error": "invalid_path"})
            return None
        if req_path == "/webui/current.json":
            if self._check_desktop_access():
                return None
            if parsed.query == "view=first-paint":
                from jiuwenswarm.channels.web.webui_startup import webui_startup_for_html

                startup = webui_startup_for_html(
                    _get_user_workspace_dir(),
                    deployment_path=deployment_path,
                    builtin_conflicts=self.builtin_conflicts,
                )
                return self._webui_descriptor_head(startup)
            return self._webui_current_head()
        if req_path.startswith("/webui/releases/"):
            return self._webui_resource_head(parsed.path)
        if self.vite_managed:
            self.send_error(404)
            return None

        try:
            rel_path = req_path.lstrip("/") or "index.html"

            base_dir = Path(self.directory or os.getcwd()).resolve()
            target = (base_dir / rel_path).resolve()
            in_base = os.path.commonpath([str(base_dir), str(target)]) == str(base_dir)

            # Relative Vite URLs on nested SPA routes resolve to /chat/assets/...
            # (or deeper prefixes). Match the nginx deployment's assets alias.
            asset_request = "/assets/" in req_path
            if in_base and not target.exists() and asset_request:
                asset_rel_path = "assets/" + req_path.split("/assets/", 1)[1]
                asset_root = (base_dir / "assets").resolve()
                asset_target = (base_dir / asset_rel_path).resolve()
                in_assets = os.path.commonpath([str(asset_root), str(asset_target)]) == str(asset_root)
                asset_in_base = os.path.commonpath([str(base_dir), str(asset_target)]) == str(base_dir)
                if in_assets and asset_in_base and asset_target.is_file():
                    rel_path = asset_rel_path
                    target = asset_target
                    self.path = quote("/" + rel_path, safe="/")
                    if parsed.query:
                        self.path += "?" + parsed.query
            # Reuse dev-stable's static-prefix fallback for named public files.
            # Asset requests stay confined to assets/ and never fall back to public files.
            missing_public_path = in_base and not target.exists() and not asset_request
            if missing_public_path and Path(req_path).suffix.lower() in self._STATIC_EXTENSIONS:
                parts = rel_path.split('/')
                for index in range(1, len(parts)):
                    candidate_rel = '/'.join(parts[index:])
                    candidate = (base_dir / candidate_rel).resolve()
                    candidate_in_base = os.path.commonpath([str(base_dir), str(candidate)]) == str(base_dir)
                    if candidate_in_base and candidate.is_file():
                        rel_path = candidate_rel
                        target = candidate
                        self.path = quote('/' + rel_path, safe='/')
                        if parsed.query:
                            self.path += '?' + parsed.query
                        break
        except (OSError, ValueError):
            self._static_cache_control = None
            self._write_json(400, {"error": "invalid_path"})
            return None

        # Missing assets must never receive an HTML document with status 200.
        if (asset_request or Path(req_path).suffix.lower() in self._STATIC_EXTENSIONS) and not (
            in_base and target.is_file()
        ):
            self._static_cache_control = None
            self.send_error(404, "File not found")
            return None

        # 使用实际静态解析结果判定 SPA 入口, 覆盖 /、index.html 及路由回退。
        # 现存静态资源及其他 HTML 产物不需要桌面 Cookie。
        spa_index = (base_dir / "index.html").resolve()
        serves_spa = not (in_base and target.exists()) or target == spa_index
        if in_base and target.is_dir():
            serves_spa = (target / "index.html").resolve() == spa_index
        if serves_spa and self._check_desktop_access():
            return None

        if in_base and target.exists():
            index_file = target / "index.html" if target.is_dir() else target
            if index_file.is_file() and index_file.resolve() == spa_index:
                return self._injected_index(index_file)
            self._static_cache_control = self._cache_control_for_static(rel_path)
            return super().send_head()

        self._static_cache_control = self._REVALIDATE_CACHE_CONTROL
        route_static = self._resolve_route_relative_static(base_dir, rel_path)
        if route_static is not None:
            route_rel_path = route_static.relative_to(base_dir).as_posix()
            self._static_cache_control = self._cache_control_for_static(route_rel_path)
            self.path = "/" + route_rel_path
            return super().send_head()
        self.path = "/index.html"
        if spa_index.is_file():
            return self._injected_index(spa_index)
        return super().send_head()

    def _injected_index(self, file_path: Path):
        from jiuwenswarm.channels.web.webui_startup import inject_webui_startup, webui_deployment_path

        locale = "en" if self.headers.get("Accept-Language", "").lstrip().lower().startswith("en") else "zh"
        document = _inject_user_web_runtime_config(file_path.read_text(encoding="utf-8"))
        body = inject_webui_startup(
            document, _get_user_workspace_dir(), locale, deployment_path=webui_deployment_path(),
            builtin_conflicts=self.builtin_conflicts,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._static_cache_control = self._REVALIDATE_CACHE_CONTROL
        self.end_headers()
        return io.BytesIO(body)

    def _webui_current_head(self):
        from jiuwenswarm.channels.web.webui_startup import (
            public_webui_startup,
            read_webui_startup,
            wait_for_webui_startup,
            webui_deployment_path,
        )

        try:
            root = _get_user_workspace_dir()
            if self.builtin_conflicts:
                startup = {"schemaVersion": 1, "indexUrl": None, "builtin_conflicts": self.builtin_conflicts}
            elif self.command == "GET" and self.headers.get("Prefer") == "wait=15":
                startup = wait_for_webui_startup(root, timeout=15)
            else:
                startup = read_webui_startup(root)
        except (OSError, ValueError):
            self.send_error(503, "WebUI release unavailable")
            return None
        if startup is None:
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return None
        return self._webui_descriptor_head(public_webui_startup(startup, webui_deployment_path()))

    def _webui_descriptor_head(self, descriptor: dict) -> io.BytesIO:
        body = json.dumps(descriptor, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        return io.BytesIO(body)

    def _webui_resource_head(self, url: str):
        from jiuwenswarm.channels.web.webui_startup import is_release_index, published_resource

        resource = published_resource(_get_user_workspace_dir(), url)
        if resource is None:
            self._static_cache_control = "no-store"
            self.send_error(404, "File not found")
            return None
        data, content_type = resource
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self._static_cache_control = self._IMMUTABLE_CACHE_CONTROL if is_release_index(url) else "no-store"
        self.end_headers()
        return io.BytesIO(data)


def _normalize_api_target(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"api target must be http/https: {value}")
    return value.rstrip("/")


def _normalize_ws_target(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme in ("http", "https"):
        value = value.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
        parsed = urlparse(value)
    if parsed.scheme not in ("ws", "wss"):
        raise ValueError(f"ws target must be ws/wss/http/https: {value}")
    return value.rstrip("/")


def _setup_logger(logs_root: Path, log_level: str | None) -> logging.Logger:
    logs_root.mkdir(parents=True, exist_ok=True)
    log_file = logs_root / "ws-dev.log"
    lg = logging.getLogger(__name__)
    if log_level:
        # The startup argument sets the level of the logger and of the file, as before.
        file_level = getattr(logging, log_level.upper(), logging.INFO)
        lg.setLevel(file_level)
    else:
        # Without the argument the file takes the level configured for ws-dev.log in config.yaml; the
        # console keeps INFO.
        from jiuwenswarm.common.paths import log_level_for_file

        file_level = log_level_for_file(log_file, fallback="channel")
        lg.setLevel(min(logging.INFO, file_level))
    lg.propagate = True
    for h in lg.handlers[:]:
        h.close()
        lg.removeHandler(h)

    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # ws-dev.log 会原样记录前端↔后端业务报文（含 config.validate 等 method 的
    # model_params，其中带 api_key/api_base 等敏感字段），必须挂脱敏 filter，
    # 否则 api_key 明文落盘。propagate 到根 logger 的 handler 虽已脱敏，
    # 但本 handler 自身需独立挂载，才能保证 ws-dev.log 也脱敏。
    from jiuwenswarm.common.utils import create_service_log_handler

    file_handler = create_service_log_handler(
        log_file, "channel", level=file_level, formatter=formatter,
    )
    lg.addHandler(file_handler)
    return lg


def _wait_for_gateway(ws_target: str, logger: logging.Logger) -> None:
    """Wait for the gateway WebSocket target to become available."""
    parsed = urlparse(ws_target)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme in ("wss", "https") else 80)
    logger.info("[jiuwenswarm-web] waiting for gateway %s:%s ...", host, port)
    if _wait_for_tcp_port(host, port, timeout=15.0, max_attempts=15):
        logger.info("[jiuwenswarm-web] gateway available")
    else:
        logger.warning("[jiuwenswarm-web] gateway not available after 15 seconds")


def _wait_for_tcp_port(
    host: str,
    port: int,
    *,
    timeout: float,
    max_attempts: int,
) -> bool:
    """Small Web-only probe; avoid importing the full runtime utility module."""
    deadline = time.monotonic() + timeout
    attempts = 0
    while attempts < max_attempts and time.monotonic() < deadline:
        attempts += 1
        try:
            with socket.create_connection((host, port), timeout=0.25):
                return True
        except OSError:
            if attempts < max_attempts:
                time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    return False


def create_enterprise_app() -> Any:
    """Create the enterprise user backend served by this module."""
    from jiuwenswarm.enterprise import is_enterprise

    if not is_enterprise():
        raise RuntimeError("The enterprise user backend requires JIUWENSWARM_EDITION=enterprise")

    from jiuwenswarm.channels.web.enterprise_web_server.enterprise_backend import create_app

    return create_app()


def _serve_for_vite(server: ThreadingHTTPServer) -> None:
    """Report the bound port and retire the listener when Vite closes its pipe."""
    with server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # Vite expects a single numeric line regardless of application log settings.
            record = logging.LogRecord(__name__, logging.INFO, __file__, 0, "%d", (server.server_port,), None)
            with closing(logging.StreamHandler(sys.stdout)) as handler:
                handler.setFormatter(logging.Formatter("%(message)s"))
                handler.emit(record)
            sys.stdin.buffer.read(1)
        finally:
            server.shutdown()
            thread.join()


async def _prepare_webui_packages() -> tuple[dict[str, str], ...]:
    """Publish WebUI resources independently of both backend registries."""
    from jiuwenswarm.extensions_v2.installation import prepare_packages
    from jiuwenswarm.extensions_v2.webui_loading import publish_webui_packages

    data = await prepare_packages()
    issues = [{"zh": item["zh"], "en": item["en"]} for item in data.get("builtin_conflicts", ())]
    try:
        await publish_webui_packages(data)
    except Exception:
        logging.exception("Could not publish the WebUI package selection")
    return tuple(issues)


def main() -> None:
    from jiuwenswarm.dotenv_early import get_parsed_dotenv

    # Check if --name bootstrap .env was loaded successfully
    # (parse_dotenv_early() already processed it at module import time)
    # This is just a fallback check for error handling
    _early_name = None
    for i, arg in enumerate(sys.argv):
        if arg == "--name" and i + 1 < len(sys.argv):
            _early_name = sys.argv[i + 1]

    if _early_name and get_parsed_dotenv() is None:
        # Early parsing failed - error was already printed
        raise SystemExit(1)

    parser = argparse.ArgumentParser(description="Serve JiuwenSwarm frontend static files.")
    parser.add_argument("--vite", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--host", default=os.getenv("FRONTEND_HOST", "localhost"), help="Host to bind.")
    parser.add_argument("--port", type=int, help="Port to bind.")
    parser.add_argument(
        "--dist",
        default=str(_default_dist_dir()),
        help="Path to frontend dist directory.",
    )
    parser.add_argument(
        "--proxy-target",
        help="Backend base URL for proxy (used as default for api/ws).",
    )
    parser.add_argument(
        "--api-target",
        default="",
        help="Override backend target for /api (http/https).",
    )
    parser.add_argument(
        "--ws-target",
        default="",
        help="Override backend target for /ws (ws/wss/http/https).",
    )
    parser.add_argument(
        "--log-level",
        default=None,
        help=(
            "Log level for static web server. e.g. DEBUG/INFO/WARNING/ERROR; "
            "default: the level of ws-dev.log in config.yaml"
        ),
    )
    parser.add_argument(
        "--ws-disable-compress",
        action="store_true",
        help="Disable websocket compression for easier ws req/res/event debug logging.",
    )
    parser.add_argument(
        "--desktop-token",
        default=None,
        metavar="TOKEN",
        help="Desktop lock token: enable desktop-only access control "
        "(default: JIUWENSWARM_DESKTOP_TOKEN env, empty = disabled).",
    )
    parser.add_argument(
        "--name",
        metavar="<name>",
        help="Start a named instance from instances.yaml.",
    )
    parser.add_argument(
        "--dotenv",
        metavar="<path>",
        help="Load environment from .env file (processed at startup, not used here).",
    )
    args = parser.parse_args()

    class _ConfiguredHandler(_SpaStaticHandler):
        pass

    # Vite reads the bound port from stdout. Keep startup diagnostics on stderr.
    with redirect_stdout(sys.stderr if args.vite else sys.stdout):
        _ConfiguredHandler.builtin_conflicts = asyncio.run(_prepare_webui_packages())

    desktop_token = (
        args.desktop_token
        if args.desktop_token is not None
        else os.getenv("JIUWENSWARM_DESKTOP_TOKEN", "")
    ).strip()
    _ConfiguredHandler.desktop_token = desktop_token

    if args.vite:
        # Vite owns the public port and the Gateway proxy. Only bind the internal listener.
        _ConfiguredHandler.vite_managed = True
        server = ThreadingHTTPServer(("127.0.0.1", 0), _ConfiguredHandler)
        _ConfiguredHandler.desktop_cookie_name = f"__wsdt{server.server_port}"
        _serve_for_vite(server)
        return

    # Keep standalone port validation and CLI overrides independent of Vite.
    default_port = int(os.getenv("FRONTEND_PORT", "5173"))
    if args.port is None:
        args.port = default_port
    dist_dir = Path(args.dist).expanduser().resolve()
    if not dist_dir.exists():
        raise SystemExit(f"dist directory not found: {dist_dir}")
    if not dist_dir.is_dir():
        raise SystemExit(f"dist path is not a directory: {dist_dir}")

    if args.proxy_target is None:
        web_port = os.getenv("WEB_PORT", "19000")
        args.proxy_target = os.getenv("GATEWAY_URL", f"http://127.0.0.1:{web_port}")
    try:
        proxy_target = args.proxy_target.strip()
        api_target = _normalize_api_target(args.api_target.strip() or proxy_target)
        ws_target = _normalize_ws_target(args.ws_target.strip() or proxy_target)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    project_root = _get_user_workspace_dir()
    workspace_root = (_profile_data_root() / "agent").resolve()
    agent_teams_root = _get_agent_teams_root()
    logs_root = _get_logs_dir().resolve()
    # Start with the process logger.  The file handler and diagnostic hook are
    # installed in a post-listen worker below, so static HTML/CSS/JS can be
    # served without waiting for the agent-runtime logging module to import.
    logger = logging.getLogger(__name__)

    _ConfiguredHandler.api_target = api_target
    _ConfiguredHandler.ws_target = ws_target
    _ConfiguredHandler.ws_disable_compress = args.ws_disable_compress
    _ConfiguredHandler.desktop_cookie_name = f"__wsdt{args.port}"
    _ConfiguredHandler.project_root = project_root
    _ConfiguredHandler.workspace_root = workspace_root
    _ConfiguredHandler.agent_teams_root = agent_teams_root
    _ConfiguredHandler.logs_root = logs_root
    _ConfiguredHandler.logger = logger
    handler = partial(_ConfiguredHandler, directory=str(dist_dir))

    def _cleanup_stale_skill_uploads() -> None:
        try:
            # Importing the skill modules loads openjiuwen; say where its logs go first.
            _ensure_agentcore_logging()
            from jiuwenswarm.server.runtime.skill.skills_multipart_http import (
                cleanup_stale_skill_uploads,
            )

            removed = cleanup_stale_skill_uploads()
            if removed:
                logger.info(
                    "[jiuwenswarm-web] removed %s stale skill uploads", removed
                )
        except Exception as exc:  # noqa: BLE001 - 清理失败不应阻断启动
            logger.debug("[jiuwenswarm-web] skill upload cleanup skipped: %s", exc)

    # 技能导入临时上传的兜底回收放到后台线程，避免拖慢 Web 启动。
    threading.Thread(
        target=_cleanup_stale_skill_uploads,
        name="skill-upload-cleanup",
        daemon=True,
    ).start()
    server = _WebHTTPServer((args.host, args.port), handler)
    office_listener = None
    # The add-ins change this machine, so only a server that is this machine's alone offers them: the desktop's, or
    # one that listens on the loopback only (jiuwenswarm-start and jiuwenswarm-web by default; a deployment for
    # others listens elsewhere).
    if desktop_token or _is_loopback_name(args.host):
        from jiuwenswarm.channels.desktop.office_addins import OfficeAddins
        from jiuwenswarm.channels.desktop.office_addins.listener import TlsListener

        # Office loads task panes only over HTTPS: the same handler, on its own port. WPS loads them from this server.
        office_listener = TlsListener(int(os.getenv("OFFICE_TLS_PORT", "5443")), handler)
        _ConfiguredHandler.office_addins = OfficeAddins.for_this_machine(
            project_root, office_listener, f"http://127.0.0.1:{args.port}", dist_dir / "office",
        )

    # Windows has no SIGUSR1, so avoid importing debug_dump (which itself
    # imports the runtime utility module) in the EXE's critical Web path.
    # On Unix the handler must be registered from the main thread.
    if hasattr(signal, "SIGUSR1"):
        from jiuwenswarm.common.debug_dump import install_async_dump_handler

        install_async_dump_handler("web")

    _web_info_file: Path | None = None

    def _finish_after_listen() -> None:
        """Complete optional observability after the static listener is live."""
        nonlocal logger, _web_info_file
        try:
            logger = _setup_logger(logs_root, args.log_level)
            _ConfiguredHandler.logger = logger
        except Exception as exc:  # noqa: BLE001 - preserve serving on logging failure
            logger.warning("Failed to configure web file logging: %s", exc)

        logger.info("[jiuwenswarm-web] serving %s", dist_dir)
        logger.info("[jiuwenswarm-web] http://%s:%s", args.host, args.port)
        logger.info("[jiuwenswarm-web] /api -> %s", api_target)
        logger.info("[jiuwenswarm-web] /ws  -> %s", ws_target)
        logger.info("[jiuwenswarm-web] ws disable compress: %s", args.ws_disable_compress)
        logger.info(
            "[jiuwenswarm-web] desktop lock: %s",
            "enabled" if desktop_token else "disabled",
        )
        logger.info("[jiuwenswarm-web] /file-api roots -> %s, %s, %s", workspace_root, agent_teams_root, logs_root)

        from jiuwenswarm.common.paths import get_updates_dir

        _web_info_path = get_updates_dir().resolve()
        _web_info_path.mkdir(parents=True, exist_ok=True)
        _web_info_file = _web_info_path / "web_process.json"
        try:
            _web_info_file.write_text(
                json.dumps({"pid": os.getpid(), "argv": sys.argv[:]}, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to write web process info: %s", exc)

        # Gateway 未就绪不阻塞静态页服务；前端会自行重连。
        threading.Thread(
            target=_wait_for_gateway,
            args=(ws_target, logger),
            name="web-wait-gateway",
            daemon=True,
        ).start()

        if _ConfiguredHandler.office_addins is not None:
            try:
                _ConfiguredHandler.office_addins.ensure_registered()
            except OSError as exc:
                # The status route reports what is still wrong; the panes are optional.
                logger.warning("[office-addins] could not restore the installed add-ins: %s", exc)

    threading.Thread(
        target=_finish_after_listen,
        name="web-post-listen-setup",
        daemon=True,
    ).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if _web_info_file is not None:
                _web_info_file.unlink(missing_ok=True)
        except Exception as exc:
            logger.warning("Failed to remove web process info: %s", exc)
        server.server_close()
        if office_listener is not None:
            office_listener.close()
        logger.info("[jiuwenswarm-web] server closed")


if __name__ == "__main__":
    main()
