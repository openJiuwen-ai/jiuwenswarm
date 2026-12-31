# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Helpers for converting ``config.yaml`` MCP entries to runtime configs."""

from __future__ import annotations

import asyncio
import copy
import functools
import hashlib
import ipaddress
import json
import os
import re
import threading
import time
import weakref
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field as dataclass_field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping
from urllib.parse import urlparse
import anyio

from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.common.exception.errors import build_error
from openjiuwen.core.common.logging import logger
from openjiuwen.core.foundation.tool import McpServerConfig, Tool, ToolCard

try:
    # 较新版本 openjiuwen（agent-core）提供；旧版本无此模块时降级为 None——
    # 此时上游不清洗工具名，清洗名回退匹配无需启用（见
    # resolve_active_office_claw_tool_id），保证 jiuwenswarm 对新旧
    # agent-core 前后兼容、CI 不强依赖上游合入顺序。
    from openjiuwen.core.foundation.tool.name_sanitize import sanitize_llm_tool_name
except ImportError:  # pragma: no cover - depends on agent-core revision
    sanitize_llm_tool_name = None  # type: ignore[assignment]

try:
    from openjiuwen.core.foundation.tool.mcp.client import (
        sse_client as _sse_client,  # noqa: F401
        stdio_client as _stdio_client,  # noqa: F401
        streamable_http_client as _streamable_http_client,  # noqa: F401
    )
except ImportError as exc:
    logger.debug("mcp_config SDK client import ignored ImportError: %s", type(exc).__name__)

from jiuwenswarm.common.mcp_http_hook import (
    current_mcp_request_scope,
    reset_mcp_request_scope,
    set_mcp_request_scope,
)
from jiuwenswarm.edition import is_enterprise

_HTTP_MCP_TRANSPORTS = frozenset({"sse", "http", "streamable-http", "streamable_http"})


def _positive_timeout_s(raw: Any, *, minimum: float = 0.0) -> float | None:
    """Return a normalized positive timeout, rejecting bool and invalid values."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > minimum:
        return float(raw)
    return None


#: ``mcp.servers`` 条目上的 TLS 校验开关字段名。只允许服务端配置写入
#: （``build_mcp_server_config``）；请求级连接器经 ``create_mcp_tool`` 逐字段白名单
#: 过滤，永不带该字段，避免前端/连接器描述自行把出站 TLS 降级。
_MCP_VERIFY_SSL_PARAM = "verify_ssl"

#: 已提示过"关闭校验"的 server，避免每次探活/每次建连刷同一条 warning。
_insecure_tls_warned: set[str] = set()


def _coerce_verify_ssl(raw: Any) -> bool | None:
    """把条目上的 ``verify_ssl`` 归一为 bool。

    缺省返回 ``None``（不覆盖默认的严格校验）；非法值同样返回 ``None`` 并告警——
    TLS 开关拼错时宁可继续校验，也不能把错误配置当成"关闭校验"。
    """
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return None
    logger.warning(
        "ignoring invalid mcp server verify_ssl=%r: expected boolean, keep verifying",
        raw,
    )
    return None


def decide_mcp_verify_ssl(explicit: bool | None = None) -> bool:
    """TLS 校验裁决的纯函数（无日志副作用），探活与传输层共用。

    优先级：显式值（条目 ``verify_ssl`` / client 印章）> 全局
    ``JIUWENSWARM_SSL_VERIFY``（与 ``requests`` / 网页工具同一开关）> 严格校验。
    """
    if isinstance(explicit, bool):
        return explicit
    # 延迟导入：http_proxy_config 依赖 local_env_config，避免配置层反向依赖本模块。
    from jiuwenswarm.common.http_proxy_config import ssl_verify_enabled

    return ssl_verify_enabled(default=True)


def resolve_mcp_verify_ssl(
    params: Mapping[str, Any] | None,
    *,
    server_name: str = "",
) -> bool:
    """该 MCP server 本次连接是否校验 TLS 证书（带"已关闭校验"告警的入口）。

    探活（``preflight_mcp_server_reachable``）用本函数；传输层经
    ``decide_mcp_verify_ssl`` 复用同一优先级。
    """
    explicit: bool | None = None
    if isinstance(params, Mapping):
        raw = params.get(_MCP_VERIFY_SSL_PARAM)
        if isinstance(raw, bool):
            explicit = raw
    verify = decide_mcp_verify_ssl(explicit)
    if not verify:
        name = server_name or str((params or {}).get("server_name") or "") or "<unknown>"
        if name not in _insecure_tls_warned:
            _insecure_tls_warned.add(name)
            logger.warning(
                "MCP server %s 已关闭 TLS 证书校验（verify_ssl=false 或 "
                "JIUWENSWARM_SSL_VERIFY=0），该连接无法抵御中间人攻击",
                name,
            )
    return verify


def extract_enabled_mcp_server_entries(
    config_base: dict[str, Any],
) -> list[dict[str, Any]]:
    """Return enabled ``mcp.servers`` entries from a resolved config mapping."""
    if not isinstance(config_base, dict):
        return []
    mcp_cfg = config_base.get("mcp", {})
    if not isinstance(mcp_cfg, dict):
        return []
    servers = mcp_cfg.get("servers", [])
    if not isinstance(servers, list):
        return []

    result: list[dict[str, Any]] = []
    for item in servers:
        if not isinstance(item, dict):
            continue
        if not bool(item.get("enabled", True)):
            continue
        result.append(item)
    return result


def _coerce_str_dict(raw: Any) -> dict[str, str] | None:
    """将 JSON 对象规范为 ``dict[str, str]``；非 dict 返回 ``None``。"""
    if not isinstance(raw, dict):
        return None
    return {str(k): str(v) for k, v in raw.items()}


def _resolve_remote_mcp_auth(
    entry: dict[str, Any],
) -> tuple[dict[str, str], dict[str, str]]:
    """把配置条目里的鉴权字段映射到 SDK ``McpServerConfig`` 顶层字段。

    openjiuwen 的 SSE / Streamable HTTP 客户端只读 ``auth_headers`` /
    ``auth_query_params``，不读 ``params.headers``。

    字段别名（后者为兼容名）：
    - headers ←→ auth_headers（企业 MCP 模板 / config.yaml 多用 ``headers``）
    - query_params ←→ auth_query_params

    同组两个键都有时，以 SDK 标准名（``auth_*``）为准。
    """
    auth_headers = _coerce_str_dict(entry.get("auth_headers"))
    if not auth_headers:
        auth_headers = _coerce_str_dict(entry.get("headers"))
    auth_query = _coerce_str_dict(entry.get("auth_query_params"))
    if not auth_query:
        auth_query = _coerce_str_dict(entry.get("query_params"))
    return auth_headers or {}, auth_query or {}


def _mcp_auth_kwargs(entry: Mapping[str, Any]) -> dict[str, Any]:
    auth = entry.get("auth")
    if auth is None:
        return {}
    if "auth" not in McpServerConfig.model_fields:
        raise ValueError("当前 SDK 不支持该 MCP 鉴权方式，请升级 agent-core")
    # 在 SDK 模型边界完成规则校验，传递层不复制 IAM 算法或校验逻辑。
    from openjiuwen.core.common.exception.errors import BaseError

    try:
        validated = McpServerConfig(
            server_name=str(entry.get("name") or entry.get("server_name") or "mcp"),
            server_path=str(entry.get("url") or entry.get("server_path") or ""),
            client_type=_normalize_mcp_client_type(
                entry.get("type") or entry.get("transport") or entry.get("client_type")
            ),
            auth=auth,
        )
    except BaseError as exc:
        raise ValueError(str(exc)) from None
    return {"auth": validated.auth.model_dump(exclude_none=True)}


def build_mcp_server_config(
    entry: dict[str, Any],
    *,
    server_id_scope: str | None = None,
) -> McpServerConfig | None:
    """Build a ``McpServerConfig`` from one ``mcp.servers`` entry.

    Args:
        entry: One config entry under ``mcp.servers``.
        server_id_scope: Optional scope used to derive a stable ``server_id``.
            When omitted, openjiuwen's default random id behavior is preserved.

    Note:
        Remote MCP 的 Bearer 等鉴权必须进 ``auth_headers``（SDK 建连字段），
        不能只塞进 ``params.headers``——否则客户端不带凭证，服务端会 401。
    """
    name = str(entry.get("name", "")).strip()
    if not name:
        return None
    raw_transport = str(entry.get("transport", "")).strip().lower()
    if raw_transport not in {
        "stdio",
        "sse",
        "http",
        "streamable-http",
        "streamable_http",
    }:
        return None
    # 别名归一后再交给 SDK（http → streamable-http），避免 Unsupported MCP client type
    transport = _normalize_mcp_client_type(raw_transport)

    payload: dict[str, Any] = {
        "server_name": name,
        "client_type": transport,
    }
    explicit_server_id = str(entry.get("server_id", "") or "").strip()
    if explicit_server_id:
        payload["server_id"] = explicit_server_id

    if transport == "stdio":
        # 个人版可用本地 stdio（mcp.servers / mcp.server）；企业版仅远程模板。
        if is_enterprise():
            logger.warning(
                "enterprise edition rejects local stdio MCP server %r; "
                "use remote MCP template from management console",
                name,
            )
            return None
        command = str(entry.get("command", "")).strip()
        if not command:
            return None
        params: dict[str, Any] = {"command": command}
        args = entry.get("args")
        if isinstance(args, list):
            params["args"] = [str(item) for item in args]
        cwd = entry.get("cwd")
        if isinstance(cwd, str) and cwd.strip():
            params["cwd"] = cwd.strip()
        env = entry.get("env")
        if isinstance(env, dict):
            params["env"] = {str(k): str(v) for k, v in env.items()}
        timeout_s = _positive_timeout_s(entry.get("timeout_s"))
        if timeout_s is not None:
            params["timeout_s"] = timeout_s
        payload["server_path"] = f"stdio://{name}"
        payload["params"] = params
    else:
        if transport not in {"sse", "streamable-http"}:
            return None
        url = str(entry.get("url", "")).strip()
        if not url:
            return None
        payload["server_path"] = url
        auth_headers, auth_query = _resolve_remote_mcp_auth(entry)
        if auth_headers:
            payload["auth_headers"] = auth_headers
        if auth_query:
            payload["auth_query_params"] = auth_query
        params = {}
        timeout_s = _positive_timeout_s(entry.get("timeout_s"))
        if timeout_s is not None:
            params["timeout_s"] = timeout_s
        if params:
            payload["params"] = params

    payload.update(_mcp_auth_kwargs({**entry, "type": transport}))
    if server_id_scope and "server_id" not in payload:
        payload["server_id"] = _stable_mcp_server_id(server_id_scope, name, payload)

    # TLS 校验开关只进 ``params``：SDK ``McpServerConfig`` 没有这个字段（旧版本
    # pydantic 默认 extra=ignore 会把顶层多余字段静默丢掉），而 ``params`` 会被
    # ``_build_remote_mcp_config`` 原样带走，发现/worker 重建都不丢配置。
    # 注入必须在 server_id 计算之后：server_id 参与 worker 池与工具标识，不能因为
    # 多写一个安全开关而漂移。
    if transport in {"sse", "streamable-http"}:
        verify_ssl = _coerce_verify_ssl(entry.get(_MCP_VERIFY_SSL_PARAM))
        if verify_ssl is not None:
            payload.setdefault("params", {})[_MCP_VERIFY_SSL_PARAM] = verify_ssl

    return McpServerConfig(**payload)


def build_enabled_mcp_server_configs(
    config_base: dict[str, Any],
    *,
    server_id_scope: str | None = None,
) -> list[McpServerConfig]:
    """Build all enabled MCP server configs, skipping invalid entries."""
    configs: list[McpServerConfig] = []
    for entry in extract_enabled_mcp_server_entries(config_base):
        try:
            cfg = build_mcp_server_config(entry, server_id_scope=server_id_scope)
        except ValueError:
            logger.warning("skipping invalid MCP server config %r", entry.get("name"))
            continue
        if cfg is not None:
            configs.append(cfg)
    return configs


async def preflight_mcp_server_reachable(
    cfg: McpServerConfig, *, timeout: float | None = None
) -> tuple[bool, str]:
    """Probe HTTP MCP reachability and authentication without entering its SDK task group.

    TLS 校验口径与真实建连共用 ``resolve_mcp_verify_ssl``：条目显式
    ``verify_ssl: false`` 或全局 ``JIUWENSWARM_SSL_VERIFY=0`` 时本探活才放宽，
    默认仍严格校验（证书链 + 主机名）。
    """
    transport = (getattr(cfg, "client_type", "") or "").strip().lower()
    if transport not in _HTTP_MCP_TRANSPORTS:
        return True, ""

    import httpx

    url = (getattr(cfg, "server_path", "") or "").strip()
    if not url:
        return False, "invalid url: empty"

    params = getattr(cfg, "params", None) or {}
    verify_ssl = resolve_mcp_verify_ssl(
        params, server_name=str(getattr(cfg, "server_name", "") or "")
    )
    configured_timeout = _positive_timeout_s(params.get("timeout_s"))
    read_timeout = configured_timeout or _positive_timeout_s(timeout) or 10.0
    http_timeout = httpx.Timeout(
        connect=min(read_timeout, 5.0),
        read=read_timeout,
        write=5.0,
        pool=5.0,
    )

    headers = {"Accept": "text/event-stream"}
    if transport != "sse":
        headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        })
    param_headers = params.get("headers") if isinstance(params, dict) else None
    if isinstance(param_headers, dict):
        headers.update({str(key): str(value) for key, value in param_headers.items()})
    auth_headers = getattr(cfg, "auth_headers", None)
    if isinstance(auth_headers, dict):
        headers.update({str(key): str(value) for key, value in auth_headers.items()})
    auth_query = getattr(cfg, "auth_query_params", None)
    query_params = (
        {str(key): str(value) for key, value in auth_query.items()}
        if isinstance(auth_query, dict)
        else None
    )

    try:
        from mcp.types import LATEST_PROTOCOL_VERSION
    except ImportError:  # pragma: no cover - depends on the installed MCP SDK
        LATEST_PROTOCOL_VERSION = "2025-06-18"
    body = {
        "jsonrpc": "2.0",
        "method": "initialize",
        "id": 0,
        "params": {
            "protocolVersion": LATEST_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "mcp", "version": "0.1.0"},
        },
    }

    try:
        async with httpx.AsyncClient(
            timeout=http_timeout, follow_redirects=False, verify=verify_ssl
        ) as client:
            if transport == "sse":
                # Legacy MCP SSE establishes the event stream with GET.  Only
                # wait for response headers here; consuming the stream would
                # block until the configured read timeout.
                async with client.stream(
                    "GET", url, headers=headers, params=query_params
                ) as response:
                    status_code = response.status_code
            else:
                response = await client.post(
                    url, headers=headers, params=query_params, json=body
                )
                status_code = response.status_code
    except httpx.TimeoutException as exc:
        return False, f"http probe timed out after {read_timeout}s: {type(exc).__name__}"
    except (httpx.ConnectError, httpx.NetworkError, httpx.UnsupportedProtocol) as exc:
        return False, f"unreachable: {type(exc).__name__}: {exc}"
    except httpx.InvalidURL as exc:
        return False, f"invalid url: {exc}"
    except Exception as exc:  # noqa: BLE001 - preflight must never break startup
        return False, f"probe failed: {type(exc).__name__}: {exc}"

    if status_code >= 400:
        return False, f"http {status_code} from server"
    return True, f"ok (http {status_code})"


def is_asyncio_outer_cancellation() -> bool:
    """Return True when the current task has a pending outer cancel request.

    Used to distinguish real interrupt / WebSocket disconnect cancels from
    anyio TaskGroup connect-failure paths that cancel()+uncancel() the host
    task (leaving ``cancelling()`` at 0 when ``CancelledError`` reaches the
    caller). Requires Python 3.11+ (``Task.cancelling()``).
    """
    current = asyncio.current_task()
    return bool(current is not None and current.cancelling())


def _stable_mcp_server_id(scope: str, name: str, payload: dict[str, Any]) -> str:
    stable_payload = {
        key: value for key, value in payload.items() if key != "server_id"
    }
    raw = json.dumps(
        {"scope": scope, "payload": stable_payload},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    safe_scope = _safe_id_part(scope, default="scope")
    safe_name = _safe_id_part(name, default="server")
    return f"mcp_{safe_scope}_{safe_name}_{digest}"


def _safe_id_part(value: str, *, default: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_]+", "_", value).strip("_").lower()
    return (normalized or default)[:48]


_PYTHON_COMMAND_RE = re.compile(r"pythonw?(\d+(\.\d+)*t?)?(\.exe|\.cmd|\.bat)?")


def _normalize_stdio_command_kind(command: str) -> str:
    """将 command 归一化为 'node'、'python'、'npx' 或 'uvx'。

    支持绝对路径如 /usr/local/bin/node、C:\\Program Files\\node.exe 等。
    npx/uvx为包运行器，参数为包名而非本地脚本路径，安全模型与 node/python 不同。
    """
    raw = str(command or "").strip()
    if not raw:
        raise ValueError("工具配置缺少 'command' 字段")

    normalized = raw.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if normalized in ("node", "node.exe"):
        return "node"
    if _PYTHON_COMMAND_RE.fullmatch(normalized):
        return "python"
    if normalized in ("npx", "npx.exe", "npx.cmd", "npx.bat"):
        return "npx"
    if normalized in ("uvx", "uvx.exe"):
        return "uvx"
    raise ValueError(
        f"不支持的 command 类型: '{command}'，目前仅支持 node/python/npx/uvx 及其绝对路径"
    )


def _normalize_mcp_client_type(raw_type: object) -> str:
    """归一 MCP transport / client_type 到 SDK 注册名。

    Gateway 模板与 config.yaml 允许别名 ``http`` / ``streamable_http``；
    openjiuwen ResourceMgr 只认 ``streamable-http``（见 StreamableHttpClient.__client_name__）。
    缺省 type 仍为 ``stdio``（方案 §5.2 用户连接器）。
    """
    if raw_type is None:
        return "stdio"
    s = str(raw_type).strip().lower().replace("_", "-")
    if not s:
        return "stdio"
    if s in {"http", "streamable-http", "streamablehttp"} or "streamable" in s:
        return "streamable-http"
    if s == "sse":
        return "sse"
    if s == "stdio":
        return "stdio"
    return s


def _pick_mcp_url(tool_config: dict) -> str:
    v = tool_config.get("url")
    if isinstance(v, str) and v.strip():
        return v.strip()
    return ""


def _optional_auth_dict(tool_config: dict, key: str) -> dict | None:
    raw = tool_config.get(key)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"字段 {key!r} 必须是 JSON 对象")
    return dict(raw)


_DANGEROUS_ARGS_PATTERN = frozenset(
    {
        "-e",
        "--eval",
        "-c",
        "--command",
        "-i",
    }
)


def _check_dangerous_args(tool_name: str, args: list) -> None:
    if not isinstance(args, list):
        return
    for arg in args:
        arg_str = str(arg).strip()
        if arg_str in _DANGEROUS_ARGS_PATTERN:
            raise ValueError(
                f"MCP 配置校验未通过：工具 '{tool_name}' 的 args 包含不允许的标志 '{arg_str}'，"
                "不支持通过参数内联执行代码。"
            )
        for dangerous_prefix in ("-e=", "--eval=", "-c=", "--command="):
            if arg_str.lower().startswith(dangerous_prefix):
                raise ValueError(
                    f"MCP 配置校验未通过：工具 '{tool_name}' 的 args 包含不允许的标志 '{arg_str}'，"
                    "不支持通过参数内联执行代码。"
                )


_REQUEST_REMOTE_BLOCKED_HOSTS = frozenset(
    {
        "localhost",
        "metadata.google.internal",
        "metadata",
        "metadata.azure.com",
    }
)

_REQUEST_REMOTE_METADATA_HOSTS = frozenset(
    {
        "metadata.google.internal",
        "metadata",
        "metadata.azure.com",
    }
)


def _loopback_mcp_allowed() -> bool:
    return (os.getenv("JIUWENSWARM_ALLOW_LOOPBACK_MCP") or "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def _is_blocked_host(host: str) -> bool:
    if not host:
        return False
    host = host.lower().strip()
    allow_loopback = _loopback_mcp_allowed()
    if allow_loopback and host == "localhost":
        return False
    if host in _REQUEST_REMOTE_METADATA_HOSTS:
        return True
    if not allow_loopback and host in _REQUEST_REMOTE_BLOCKED_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if allow_loopback and ip.is_loopback:
        return False
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _validate_request_scoped_remote_mcp(tool_name: str, cfg: dict) -> None:
    if not isinstance(cfg, dict):
        return
    if _loopback_mcp_allowed():
        logger.warning(
            "[mcp-config][WARN] JIUWENSWARM_ALLOW_LOOPBACK_MCP 已启用，"
            "loopback/localhost 地址放行（仅开发测试用，生产环境勿设此变量）"
        )
    url = cfg.get("url")
    if isinstance(url, str) and url:
        try:
            host = urlparse(url).hostname or ""
        except Exception:
            host = ""
        if _is_blocked_host(host):
            raise ValueError(
                f"安全拦截阻断：请求级 sse/http MCP ({tool_name!r}) 的 url 指向"
                f"内网/元数据地址 ({host})，疑似 SSRF 攻击。"
            )
    for field in ("auth_headers", "auth_query_params"):
        val = cfg.get(field)
        if not isinstance(val, dict):
            continue
        for k, v in val.items():
            if not isinstance(v, str):
                continue
            try:
                host = (urlparse(v).hostname or "") if "://" in v else v.strip()
            except Exception:
                host = v.strip()
            if _is_blocked_host(host):
                raise ValueError(
                    f"安全拦截阻断：请求级 sse/http MCP ({tool_name!r}) 的 "
                    f"{field}[{k!r}] 值指向内网/元数据地址，疑似凭证外泄/SSRF。"
                )


def create_mcp_tool(config_str: str) -> McpServerConfig:
    """从 JSON 字符串解析并构造 ``McpServerConfig``。

    个人版用户连接器支持本地 stdio（node/python/npx/uvx 白名单，供
    ``mcp.server`` / 请求级连接器）以及远程 sse / streamable-http /
    playwright / openapi（方案 §5.2 / §10.1）。
    企业版禁止用户可配本地 stdio，仅允许远程类型（本地 /mcp 与
    ``mcp.server.*`` 管理面另有入口拦截）。
    远程鉴权经 ``_resolve_remote_mcp_auth`` 写入 SDK ``auth_headers``。
    OfficeClaw Relay 自带 bundle 走 ``validate_office_claw_mcp_config``，
    不经过本入口的 stdio 分支。
    """
    try:
        config = json.loads(config_str)
    except json.JSONDecodeError as e:
        raise ValueError(f"无效的 JSON 配置") from e

    if isinstance(config, list):
        if len(config) == 0:
            raise ValueError("工具配置数组不能为空")
        tool_config = config[0]
    elif isinstance(config, dict):
        tool_config = config
    else:
        raise ValueError("配置必须是字典或数组类型")

    if not isinstance(tool_config, dict):
        raise ValueError("工具配置必须是字典类型")

    tool_name = tool_config.get("name")
    server_id = str(tool_config.get("server_id") or tool_name or "").strip()
    command = tool_config.get("command")
    args = tool_config.get("args", [])
    env = tool_config.get("env")
    cwd = tool_config.get("cwd")
    # timeout_s 兼容两种下发形状：顶层（config.yaml 风格）与嵌套 params.timeout_s
    # （前端下发的 {"params": {"timeout_s": N}}）。
    timeout_s = tool_config.get("timeout_s")
    if timeout_s is None:
        nested_params = tool_config.get("params")
        if isinstance(nested_params, dict):
            timeout_s = nested_params.get("timeout_s")

    if not tool_name:
        raise ValueError("工具配置缺少 'name' 字段")

    url = _pick_mcp_url(tool_config)
    client_type = _normalize_mcp_client_type(tool_config.get("type"))
    auth_kwargs = _mcp_auth_kwargs(tool_config)
    params = {}
    # 前端下发的单连接器调用超时（秒）：透传到 params，
    # 供 _run_mcp_worker 按 call_tool 超时使用；非法值忽略，回落到默认 300s。
    timeout_value = _positive_timeout_s(timeout_s)
    if timeout_value is not None:
        params["timeout_s"] = timeout_value
    if isinstance(env, dict) and env:
        params["env"] = {
            str(k): str(v) for k, v in env.items() if k is not None and v is not None
        }
    if client_type == "sse":
        if not url:
            raise ValueError(f"工具 '{tool_name}'（'{client_type}'）需要 url")
        headers, query = _resolve_remote_mcp_auth(tool_config)
        return McpServerConfig(
            server_id=server_id or tool_name,
            server_name=tool_name,
            server_path=url,
            client_type="sse",
            auth_headers=headers,
            auth_query_params=query,
            **auth_kwargs,
            params=params,
        )

    if client_type == "streamable-http":
        if not url:
            raise ValueError(f"工具 '{tool_name}'（'{client_type}'）需要 url")
        headers, query = _resolve_remote_mcp_auth(tool_config)
        return McpServerConfig(
            server_id=server_id or tool_name,
            server_name=tool_name,
            server_path=url,
            client_type="streamable-http",
            auth_headers=headers,
            auth_query_params=query,
            params=params,
        )

    if client_type == "playwright":
        if not url:
            raise ValueError(f"工具 '{tool_name}'（'{client_type}'）需要 url")
        return McpServerConfig(
            server_id=server_id or tool_name,
            server_name=tool_name,
            server_path=url,
            client_type="playwright",
            params=params,
        )

    if client_type == "openapi":
        if not url:
            raise ValueError(f"工具 '{tool_name}'（'{client_type}'）需要 url")
        return McpServerConfig(
            server_id=server_id or tool_name,
            server_name=tool_name,
            server_path=url,
            client_type="openapi",
            params=params,
        )

    # 仅缺省 type / 显式 stdio 才走本地进程；未知 type 单独报错，避免企业版误报成 stdio。
    if client_type != "stdio":
        if is_enterprise():
            raise ValueError(
                f"工具 '{tool_name}' 不支持 type={tool_config.get('type')!r}；"
                "企业版仅支持 sse / streamable-http / playwright / openapi"
            )
        raise ValueError(
            f"工具 '{tool_name}' 不支持 type={tool_config.get('type')!r}；"
            "请使用 sse / streamable-http / playwright / openapi / stdio"
        )

    if not isinstance(args, list):
        raise ValueError(f"工具 '{tool_name}' 的 args 必须是列表类型")

    if is_enterprise():
        raise ValueError(
            f"工具 '{tool_name}' 不支持本地 stdio；"
            "企业版仅允许远程 MCP（sse / streamable-http / playwright / openapi），"
            "请通过管理端模板下发"
        )

    _check_dangerous_args(tool_name, args)

    normalized_command = str(command or "").strip()
    _normalize_stdio_command_kind(normalized_command)
    params["command"] = normalized_command
    params["args"] = args
    if isinstance(cwd, str) and cwd.strip():
        params["cwd"] = cwd.strip()
    return McpServerConfig(
        server_id=server_id or tool_name,
        server_name=tool_name,
        server_path=f"stdio://{tool_name}",
        client_type="stdio",
        params=params,
    )


_OFFICE_CLAW_MCP_ENV_KEYS = frozenset(
    {
        "OFFICE_CLAW_API_URL",
        "OFFICE_CLAW_INVOCATION_ID",
        "OFFICE_CLAW_CALLBACK_TOKEN",
        "OFFICE_CLAW_USER_ID",
        "OFFICE_CLAW_AGENT_ID",
        "OFFICE_CLAW_SIGNAL_USER",
        "OFFICE_CLAW_MCP_EXCLUDED_TOOLS",
        "NODE_EXTRA_CA_CERTS",
    }
)

_OFFICE_CLAW_MCP_SCHEMA_CACHE_ENV = "JIUWENSWARM_MCP_SCHEMA_CACHE"
_OFFICE_CLAW_MCP_SCHEMA_CACHE_OFF = frozenset({"0", "false", "no", "off"})
_office_claw_mcp_schema_cache: dict[str, list[dict[str, Any]]] = {}
_office_claw_mcp_schema_inflight: dict[
    tuple[int, int, str], asyncio.Task[list[dict[str, Any]]]
] = {}
_office_claw_mcp_schema_cache_lock = threading.Lock()
_office_claw_mcp_schema_generation = 0
# Orphaned entries (keys nobody computes anymore after a bundle upgrade) are
# bounded by this cap instead of an invalidation signal. Realistic cardinality
# is <20 (agent/toolset configs); clearing on overflow costs one re-discovery.
_OFFICE_CLAW_MCP_SCHEMA_CACHE_MAX_ENTRIES = 128


def _office_claw_mcp_schema_cache_enabled() -> bool:
    return (
        str(os.environ.get(_OFFICE_CLAW_MCP_SCHEMA_CACHE_ENV, "") or "").strip().lower()
        not in _OFFICE_CLAW_MCP_SCHEMA_CACHE_OFF
    )


_OFFICE_CLAW_MCP_BUNDLE_MAX_FILES = 256
# Node 启动参数中“取文件/模块值”的 flag:其值为启动辅助脚本(--require
# polyfill 等),只做单文件指纹;第一个位置参数才是 MCP 入口,做目录树扫描。
_NODE_FILE_VALUED_FLAGS = frozenset(
    {"--require", "-r", "--import", "--experimental-loader", "--loader"}
)


def _fingerprint_bundle_tree(root: Path) -> list[dict[str, Any]] | None:
    """Stat every file under ``root`` recursively, skipping node_modules and
    source maps. Returns ``None`` when the tree exceeds the file cap so the
    caller can refuse to cache rather than fingerprint an unbounded tree."""
    entries: list[dict[str, Any]] = []
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            children = sorted(current.iterdir(), key=lambda item: item.name)
        except OSError:
            continue
        for child in children:
            if child.name == "node_modules":
                continue
            try:
                if child.is_dir():
                    stack.append(child)
                    continue
            except OSError:
                continue
            if child.name.endswith(".map"):
                continue
            if len(entries) >= _OFFICE_CLAW_MCP_BUNDLE_MAX_FILES:
                logger.warning(
                    "OfficeClaw MCP bundle tree exceeded %d files under %s; "
                    "bypassing the schema cache for this config",
                    _OFFICE_CLAW_MCP_BUNDLE_MAX_FILES,
                    root,
                )
                return None
            try:
                stat = child.stat()
            except OSError:
                continue
            entries.append(
                {
                    "path": _normalized_path(str(child)),
                    "size": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                }
            )
    return sorted(entries, key=lambda entry: entry["path"])


def _office_claw_mcp_build_fingerprint(
    params: Mapping[str, Any],
) -> list[dict[str, Any]] | None:
    """Fingerprint the MCP bundle so a rebuild rotates the cache key.

    Relative script paths in ``command``/``args`` are resolved against
    ``params["cwd"]`` first — the stdio MCP process is spawned with that cwd,
    so it is the directory that actually owns the bundle — and only fall back
    to the sidecar process cwd. Resolving against the process cwd alone would
    either miss the real bundle or stat the wrong file, so a bundle rebuild
    would not change the fingerprint and the cache would serve a stale schema.

    The interpreter (``command``) is fingerprinted as a single file. The
    first positional script arg (the Node entry) additionally fingerprints
    its owning directory tree: the entry file is typically a thin shell that
    imports the toolset modules next to it, so a rebuild that only touches
    those imports must still rotate the key. ``node_modules`` and ``*.map``
    files are skipped. File-valued Node flags (``--require``/``--import``
    startup polyfills) are single-file fingerprinted instead — their owning
    directory (e.g. a full-source ``scripts/`` checkout with hundreds of
    files) must not trip the bundle cap and silently disable the cache.

    Returns ``None`` when a bundle tree exceeds ``_OFFICE_CLAW_MCP_BUNDLE_MAX_FILES``
    files — the caller then bypasses the cache instead of trusting a
    fingerprint it could not fully compute.
    """
    fingerprints: list[dict[str, Any]] = []
    base_dirs: list[Path] = []
    cwd_raw = str(params.get("cwd") or "").strip()
    if cwd_raw:
        base_dirs.append(Path(cwd_raw).expanduser())
    base_dirs.append(Path.cwd())
    seen_paths: set[str] = set()
    expanded_dirs: set[str] = set()

    def _resolve(raw: str) -> Path | None:
        probe = Path(raw).expanduser()
        if probe.is_absolute():
            return probe
        for base in base_dirs:
            candidate_path = base / probe
            if candidate_path.is_file():
                return candidate_path
        try:
            return probe.resolve(strict=False)
        except OSError:
            return None

    def _stat_once(resolved: Path) -> None:
        normalized = _normalized_path(str(resolved))
        if normalized in seen_paths:
            return
        try:
            stat = resolved.stat()
        except OSError:
            return
        seen_paths.add(normalized)
        fingerprints.append(
            {
                "path": normalized,
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
            }
        )

    command_raw = str(params.get("command") or "").strip()
    if command_raw:
        resolved = _resolve(command_raw)
        if resolved is not None and resolved.is_file():
            _stat_once(resolved)

    args = [str(value or "").strip() for value in params.get("args") or []]
    entry_scanned = False
    saw_positional = False
    index = 0
    while index < len(args):
        raw = args[index]
        index += 1
        if not raw:
            continue
        if raw.startswith("-"):
            flag, _, inline_value = raw.partition("=")
            value_raw = inline_value or None
            if (
                value_raw is None
                and flag in _NODE_FILE_VALUED_FLAGS
                and index < len(args)
            ):
                value_raw = args[index]
                index += 1
            if value_raw is None:
                continue
            resolved = _resolve(value_raw)
            if resolved is not None and resolved.is_file():
                # --require/--import 启动辅助脚本:单文件指纹(同 #5347 基线)。
                # 其所在目录(如完整源码的 scripts/,数百个受版本管理文件)
                # 不做树扫描,否则会撞 _OFFICE_CLAW_MCP_BUNDLE_MAX_FILES 把
                # 整个缓存废掉(OpenHarmony 启动形态,见 !9045 评审复现)。
                _stat_once(resolved)
            continue
        resolved = _resolve(raw)
        resolves_to_file = resolved is not None and resolved.is_file()
        if not saw_positional:
            # 首个位置参数(node 入口)是唯一的 entry 候选
            saw_positional = True
            if resolves_to_file:
                entry_scanned = True
                parent_key = _normalized_path(str(resolved.parent))
                if parent_key in expanded_dirs:
                    _stat_once(resolved)
                else:
                    expanded_dirs.add(parent_key)
                    tree = _fingerprint_bundle_tree(resolved.parent)
                    if tree is None:
                        return None
                    for entry in tree:
                        if entry["path"] in seen_paths:
                            continue
                        seen_paths.add(entry["path"])
                        fingerprints.append(entry)
            # 首个位置参数解析失败(相对路径漂移/CLI 占位符):entry 缺失,
            # 循环结束后拒绝缓存——后续位置参数(脚本参数)不顶替 entry,
            # 其父目录树不得进入指纹顶缺(见 !9045 CR-1)。
            continue
        if resolves_to_file:
            # 入口之后的位置参数是传给脚本的参数,单文件指纹
            _stat_once(resolved)
    if saw_positional and not entry_scanned:
        # 首个位置参数未解析成文件 → 真实 bundle 目录不在指纹内。基于不完整
        # 指纹的键会让 bundle 变化永不轮换(永久 stale 且无日志),此处直接
        # 返回 None 拒绝缓存,不依赖 command 单文件指纹形成键。
        return None
    return sorted(fingerprints, key=lambda entry: entry["path"])


def _office_claw_mcp_schema_cache_key(params: Mapping[str, Any]) -> str | None:
    raw_excluded = str(
        (params.get("env") or {}).get("OFFICE_CLAW_MCP_EXCLUDED_TOOLS") or ""
    )
    build_files = _office_claw_mcp_build_fingerprint(params)
    if not build_files:
        # No local bundle files (remote-style config), an unresolved entry
        # positional, or an oversized bundle tree: the key could never
        # rotate on a change, so refuse to cache.
        return None
    payload = {
        "command": _normalized_path(str(params.get("command") or "")),
        "args": [str(value) for value in params.get("args") or []],
        "cwd": _normalized_path(str(params.get("cwd") or "")),
        "excluded_tools": sorted(
            {item.strip() for item in raw_excluded.split(",") if item.strip()}
        ),
        "build_files": build_files,
    }
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


def invalidate_office_claw_mcp_schema_cache() -> None:
    """Drop the entire OfficeClaw MCP schema cache and abort coalesced discovery.

    Manual/test hook: production no longer calls this automatically. The
    cache key embeds the bundle tree fingerprint, so a rebuilt bundle or a
    changed excluded-tool set rotates the key on its own; orphaned entries
    are bounded by the entry-count cap. Bumping
    ``_office_claw_mcp_schema_generation`` also prevents any in-flight
    discovery task from writing back into a newer generation.
    """
    global _office_claw_mcp_schema_generation
    with _office_claw_mcp_schema_cache_lock:
        _office_claw_mcp_schema_generation += 1
        _office_claw_mcp_schema_cache.clear()
        _office_claw_mcp_schema_inflight.clear()


def _clear_office_claw_mcp_schema_cache_for_tests() -> None:
    invalidate_office_claw_mcp_schema_cache()


@dataclass(frozen=True)
class OfficeClawMcpRegistration:
    """Tools installed on one session agent for one Relay request."""

    request_id: str
    tool_ids: tuple[str, ...]
    tool_names: tuple[str, ...]
    tool_instances: tuple[RequestScopedOfficeClawMcpTool, ...] = ()
    # Relay callback invocation id pinned into the MCP subprocess env for this
    # request (OFFICE_CLAW_INVOCATION_ID). Empty when unknown / not office-claw.
    invocation_id: str = ""
    # Owning chat session. Request-scoped Team rails use this stable key to
    # discover the current registration without serializing tools into TeamSpec.
    session_id: str = ""


# Request-scoped long-lived MCP worker pool
# ----------------------------------------------------------------------------
# 旧实现每次 call_tool 都 fork+kill 一个 stdio 进程，对 chrome-devtools-mcp 这类
# 有状态连接器会反复开关浏览器（"flash-open"）。这里按 (request_id, server_name)
# 池化一个长生命周期 session。
# stdio 的 anyio cancel scope 是 task-local，跨 task 调 call_tool 会报"Attempted
# to exit a cancel scope that isn't the current tasks's current cancel scope"。
# 故 session 必须驻留在专用 owner task：调用方把请求投队列并 await Future，
# owner task 排干队列在自身上下文里跑 session.call_tool。请求清理时销毁 owner task
# （cancel 关闭 stdio 进程/浏览器）。

# Request-scoped worker defaults: this 300s ceiling covers connector
# discovery/startup and call_tool. Process-level ToolMgr clients use the
# separate 30s ``mcp_call_timeout_patch.DEFAULT_CALL_TIMEOUT`` fallback.
_MCP_CALL_TOOL_TIMEOUT_S = 300.0
# 经活动 worker 复扫列工具的上限：列工具与调用共用一个串行 owner，不能让它按调用超时占着队列。
_MCP_WORKER_LIST_TOOLS_TIMEOUT_S = 30.0
_MCP_CONNECTOR_DISCOVERY_TIMEOUT_S = 300.0


class McpWorkerRetiringError(RuntimeError):
    """Raised when a new call targets a worker that is being retired."""


class McpWorkerStoppedError(RuntimeError):
    """Raised when a worker stops for internal lifecycle reasons."""


class _McpCallRequest:
    """One call_tool request handed from an invoke task to the owner task."""

    __slots__ = ("tool_name", "arguments", "meta", "list_tools", "future", "request_scope", "discovery_timeout")

    def __init__(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        meta: dict[str, str] | None = None,
        *,
        list_tools: bool = False,
        discovery_timeout: float | None = None,
        request_scope: tuple[str, str] | None = None,
    ) -> None:
        self.tool_name = tool_name
        self.list_tools = list_tools
        self.discovery_timeout = discovery_timeout
        self.arguments = arguments
        self.meta = meta
        self.request_scope = request_scope
        self.future: asyncio.Future = asyncio.get_running_loop().create_future()


class _PooledMcpWorker:
    """Owns one stdio MCP process+session in a dedicated asyncio task.

    Exposes ``call_tool`` so callers can treat it like a ``ClientSession``.
    """

    __slots__ = (
        "queue",
        "task",
        "server_name",
        "last_used",
        "params_fingerprint",
        "retiring",
        "inflight",
        "close_reason",
        "call_timeout_s",
        "on_tools_changed",
    )

    def __init__(self, server_name: str, params_fingerprint: str = "") -> None:
        self.on_tools_changed: Callable[[], None] | None = None
        self.queue: asyncio.Queue[_McpCallRequest | None] = asyncio.Queue()
        self.task: asyncio.Task | None = None
        self.server_name = server_name
        self.last_used = time.monotonic()
        self.params_fingerprint = params_fingerprint
        self.retiring = False
        self.inflight = 0
        self.close_reason = ""
        self.call_timeout_s = 0.0

    @property
    def alive(self) -> bool:
        return self.task is not None and not self.task.done()

    @property
    def busy(self) -> bool:
        return self.inflight > 0

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        meta: Mapping[str, str] | None = None,
        reserved: bool = False,
    ) -> Any:
        """Submit a call_tool to the owner task and await its result.

        ``reserved`` 表示分组池选中本 worker 时已替这次调用占了一个 inflight 名额，
        这里只负责归还。调用方用 ``set_mcp_request_scope()`` 绑定的
        ``(request_id, session_id)`` 会随这次调用带给 owner task，供
        ``before_mcp_http`` 扩展识别请求归属。
        """
        if not reserved:
            self.inflight += 1
        try:
            if self.retiring:
                raise McpWorkerRetiringError(
                    f"MCP worker for '{self.server_name}' is retiring"
                )
            if not self.alive:
                raise RuntimeError(
                    f"request-scoped MCP worker for '{self.server_name}' is not running"
                )
            self.last_used = time.monotonic()
            req = _McpCallRequest(
                name,
                arguments,
                dict(meta) if meta else None,
                request_scope=current_mcp_request_scope(),
            )
            await self.queue.put(req)
            return await req.future
        finally:
            self.inflight -= 1

    async def list_tools(self, *, discovery_timeout: float | None = None) -> list[dict[str, Any]]:
        """经本 worker 的会话列工具，返回与工具发现相同形状的定义。"""
        if self.retiring or not self.alive:
            raise McpWorkerStoppedError(f"MCP worker unavailable: server={self.server_name}")
        req = _McpCallRequest("tools/list", {}, list_tools=True, discovery_timeout=discovery_timeout)
        self.inflight += 1
        try:
            await self.queue.put(req)
            return await req.future
        finally:
            self.inflight -= 1


# 按 (request_id, server_name) 池化：同 key 并发 invoke 共享一个进程/浏览器，跨请求不共享。
_request_scoped_mcp_sessions: dict[tuple[str, str], _PooledMcpWorker] = {}
# 串行化 (re)build：同 key 并发首调只起一个 owner task，避免竞态泄漏失败者。
_request_scoped_mcp_build_lock = asyncio.Lock()


async def _run_mcp_worker(
    params: Mapping[str, Any],
    worker: _PooledMcpWorker,
) -> None:
    """Owner task：持有 MCP client 句柄，排干调用队列。

    按 ``params["_mcp_client_type"]`` 分派：
    - stdio（默认/缺省）：起 ``stdio_client`` + ``ClientSession`` 进程。
      仅供 OfficeClaw Relay 身份 pin 后的 worker 使用；用户可配连接器入口已切断。
    - sse / streamable-http：复用 openjiuwen 的 ``SseClient`` / ``StreamableHttpClient``，
      connect 后长连接复用；HTTP 上下文由本 worker 持有，SSE 由 SDK owner 持有。

    全程在本 task 内执行，使 stdio 的 anyio task group / cancel scope 不逃逸到
    外来 task。task 被 cancel（清理）或队列收到 ``None`` 哨兵时退出（关闭 stdio 进程 / 远端连接）。
    """

    client_type = str(params.get("_mcp_client_type") or "").lower() or "stdio"
    # 单连接器调用超时：前端下发的 timeout_s 经 create_mcp_tool
    # 透传进 params；未下发或非法时回落到 300s 默认值。
    call_timeout_s = (
        _positive_timeout_s(params.get("timeout_s"))
        or _MCP_CALL_TOOL_TIMEOUT_S
    )
    worker.call_timeout_s = call_timeout_s

    async with AsyncExitStack() as stack:
        # queue.get 被取消或清理期间新入队，也必须解除等待者；此回调最后执行。
        stack.push_async_callback(
            _drain_queue_with_error, worker,
            McpWorkerStoppedError(f"MCP worker stopped: server={worker.server_name}"),
        )
        try:
            if client_type in ("sse", "streamable-http"):
                session = await _enter_remote_mcp_session(stack, params, client_type)
            else:
                session = await _enter_stdio_mcp_session(stack, params, worker)
        except BaseException as exc:
            # 初始化失败：失败已排队的 caller，退出以便下次 invoke 时 acquire 重建。
            logger.warning(
                "request-scoped MCP worker init failed: server=%s transport=%s error=%s",
                worker.server_name,
                client_type,
                exc,
            )
            # worker 自身仍传播取消，但排队 caller 应收到工具失败而非用户取消。
            mapped = exc if isinstance(exc, Exception) else McpWorkerStoppedError(
                f"MCP worker initialization interrupted: server={worker.server_name}"
            )
            await _drain_queue_with_error(worker, mapped)
            if not isinstance(exc, Exception):
                raise
            return
        while True:
            req = await worker.queue.get()
            if req is None:
                break
            scope_token = set_mcp_request_scope(getattr(req, "request_scope", None))
            try:
                # remote 的 patch 可能在调用中重连，因此整个调用也留在 owner。
                try:
                    if getattr(req, "discovery_timeout", None) is not None:
                        # Initial discovery retains its own timeout, distinct from registry rescans.
                        async with asyncio.timeout(req.discovery_timeout):
                            result = await session.list_tools(timeout=req.discovery_timeout)
                    elif getattr(req, "list_tools", False):
                        with anyio.fail_after(min(call_timeout_s, _MCP_WORKER_LIST_TOOLS_TIMEOUT_S)):
                            listed = await session.list_tools()
                        result = listed if isinstance(listed, list) else _extract_mcp_tool_defs(listed)
                    elif client_type in ("sse", "streamable-http"):
                        async with asyncio.timeout(call_timeout_s):
                            result = await session.call_tool(
                                req.tool_name, arguments=req.arguments
                            )
                    elif getattr(req, "meta", None):
                        with anyio.fail_after(call_timeout_s):
                            result = await session.call_tool(
                                req.tool_name, arguments=req.arguments, meta=req.meta
                            )
                    else:
                        with anyio.fail_after(call_timeout_s):
                            result = await session.call_tool(
                                req.tool_name, arguments=req.arguments
                            )
                except TimeoutError as exc:
                    if not req.future.done():
                        req.future.set_exception(exc)
                    worker.queue.task_done()
                    logger.warning(
                        "request-scoped MCP worker call_tool timed out: "
                        "server=%s tool=%s timeout=%.0fs",
                        worker.server_name,
                        req.tool_name,
                        call_timeout_s,
                    )
                    # 超时后退出 remote worker，在 owner 上关闭连接；下次 acquire 重建。
                    if client_type in ("sse", "streamable-http"):
                        await _drain_queue_with_error(worker, exc)
                        break
                    continue
            except BaseException as exc:
                # 即使 cancel/keyboard 也要解除 caller，避免 invoke 永挂死 worker。
                mapped: BaseException = exc
                if isinstance(exc, asyncio.CancelledError):
                    mapped = McpWorkerStoppedError(
                        "MCP worker stopped: "
                        f"server={worker.server_name} reason={worker.close_reason}"
                        if worker.close_reason
                        else f"MCP transport cancelled internally: server={worker.server_name}"
                    )
                if not req.future.done():
                    req.future.set_exception(mapped)
                worker.queue.task_done()
                if not isinstance(exc, Exception):
                    # Cancelled/KeyboardInterrupt/SystemExit：worker 被销毁，先排干队列再 raise。
                    await _drain_queue_with_error(worker, mapped)
                    raise
                # 普通调用失败：保留循环，让 invoke 的 force_rebuild 重建 worker。
                continue
            finally:
                reset_mcp_request_scope(scope_token)
            if not req.future.done():
                req.future.set_result(result)
            worker.queue.task_done()


async def _enter_stdio_mcp_session(
    stack: AsyncExitStack, params: Mapping[str, Any], worker: _PooledMcpWorker | None = None
) -> Any:
    """stdio transport：起子进程 ClientSession，生命周期交由 stack 管理。"""
    from mcp import ClientSession, types
    from mcp.client.stdio import stdio_client

    async def on_message(message: Any) -> None:
        root = getattr(message, "root", None)
        callback = worker.on_tools_changed if worker is not None else None
        if callback is not None and isinstance(root, types.ToolListChangedNotification):
            try:
                callback()
            except Exception:  # noqa: BLE001
                # 回调出错不能冒到 SDK 的收消息循环里，否则这条会话的后续响应都收不到。
                logger.warning("MCP tools/list_changed callback failed", exc_info=True)

    read, write = await stack.enter_async_context(
        stdio_client(_stdio_server_parameters(params))
    )
    session = await stack.enter_async_context(
        ClientSession(read, write, sampling_callback=None, message_handler=on_message)
    )
    await session.initialize()
    return session


def _build_remote_mcp_config(
    server_name: str,
    params: Mapping[str, Any],
    client_type: str,
) -> Any:
    """从 worker params（或 connect_params）重建 ``McpServerConfig``。

    discovery（``_list_remote_mcp_connector_tools``）与 worker（``_enter_remote_mcp_session``）
    都要 new 一个 remote client，配置字段手工重复易漂移，集中在此。字段口径：
    server_id 缺省回退 server_name，再回退传入的 server_name，避免空 id。
    """

    return McpServerConfig(
        server_id=str(params.get("server_id") or params.get("server_name") or server_name),
        server_name=str(params.get("server_name") or server_name),
        server_path=str(params.get("server_path") or ""),
        client_type=client_type,
        params=dict(params.get("params") or {}),
        auth_headers=dict(params.get("auth_headers") or {}),
        auth_query_params=dict(params.get("auth_query_params") or {}),
        **_mcp_auth_kwargs({**params, "client_type": client_type}),
    )


async def _enter_remote_mcp_session(
    stack: AsyncExitStack,
    params: Mapping[str, Any],
    client_type: str,
) -> Any:
    """sse/streamable-http transport：复用 openjiuwen 高层 client，长连接复用。

    connect 时 ``Runner.callback_framework.trigger(TOOL_AUTH)`` 注入 auth_headers
    （前端下发的 ``Authorization: Bearer xxx`` 经 HeaderQueryAuthStrategy 加到请求头）。
    把 disconnect 注册进 stack，使 worker 退出时统一关连接。
    """
    client_cls = _remote_mcp_client_cls(client_type)
    if client_cls is None:
        raise ValueError(f"unsupported remote MCP transport: {client_type}")

    rebuild_cfg = _build_remote_mcp_config(params.get("server_name") or "", params, client_type)
    client = client_cls(rebuild_cfg)
    # 自建 client 不经 ToolMgr._create_client，TLS 决策与调用超时都要在这里补打印章，
    # 由 mcp_call_timeout_patch 的 SDK 工厂包装读取。
    from jiuwenswarm.common.mcp_call_timeout_patch import stamp_mcp_client_verify_ssl

    stamp_mcp_client_verify_ssl(client, getattr(rebuild_cfg, "params", None) or {})
    if client_type == "sse":
        from jiuwenswarm.common.mcp_call_timeout_patch import manage_sse_owner_cleanup

        manage_sse_owner_cleanup(client)
    # 自建 client 不经 ToolMgr._create_client，需补打调用超时印章。
    call_timeout_s = (
        _positive_timeout_s(params.get("timeout_s"))
        or _MCP_CALL_TOOL_TIMEOUT_S
    )
    setattr(client, "_jws_call_timeout", call_timeout_s)
    discovery_timeout = max(
        _MCP_CONNECTOR_DISCOVERY_TIMEOUT_S,
        call_timeout_s,
    )
    # worker 就是生命周期 owner；不能只把 connect 移到 wait_for 的子任务。
    from jiuwenswarm.common.mcp_call_timeout_patch import disconnect_remote_mcp_client

    # 提前登记，覆盖 initialize 中断等半连接路径。SDK 已成功关闭时 helper 不重复关闭。
    stack.push_async_exit(lambda *exc: disconnect_remote_mcp_client(client, *exc))
    async with asyncio.timeout(discovery_timeout):
        connected = await client.connect(timeout=discovery_timeout)
    if not connected:
        raise RuntimeError(
            f"remote MCP client connect returned false: {rebuild_cfg.server_path}"
        )
    return _RemoteMcpCallAdapter(client)


#: 每个 client 类型只告警一次：旧版 openjiuwen 没有 ``call_tool_with_meta``，
#: 回退 ``call_tool`` 会静默丢弃 ``isError``。回退是刻意的兼容（不误报），但现场
#: 需要能区分"工具真的成功"与"依赖没升级导致失败检测静默失效"。
_META_FALLBACK_WARNED_CLIENTS: set[str] = set()


def _meta_pairs_with_call_tool(client: Any) -> bool:
    """``call_tool_with_meta`` 是否与生效的 ``call_tool`` 同源。

    只看类 MRO，不看 ``__getattr__`` 动态生成的属性：MagicMock / 代理客户端会
    凭空响应 ``call_tool_with_meta``，把它当真实实现会绕过真正的 ``call_tool``
    （超时、取消、断连路径全部失效）。判据与 agent-core
    ``openjiuwen.core.foundation.tool.mcp.base._meta_pairs_with_call_tool`` 一致：
    子类只覆写 ``call_tool`` 时必须继续走子类实现，不能被继承的 meta 版本绕过。
    """
    mro = type(client).__mro__
    meta_owner = next(
        (klass for klass in mro if "call_tool_with_meta" in vars(klass)), None
    )
    if meta_owner is None:
        return False
    call_owner = next((klass for klass in mro if "call_tool" in vars(klass)), None)
    # 只实现 meta 的客户端没有可绕过的 call_tool。
    return call_owner is None or meta_owner is call_owner


class _RemoteMcpCallAdapter:
    """让 remote MCP client 的 call_tool 返回形状对齐 stdio ClientSession。

    openjiuwen 的 ``SseClient`` / ``StreamableHttpClient`` 已经把
    ``CallToolResult`` 抽成裸文本/值返回（见 ``extract_mcp_tool_result_content``）；
    而 ``_run_mcp_worker`` 的消费端（``RequestScopedOfficeClawMcpTool.invoke``）
    按 stdio ``ClientSession.call_tool`` 的契约读 ``result.content[-1].text``。
    本适配器把 remote 的裸返回值重新包成 ``CallToolResult(content=[TextContent])``，
    使两条路径在 invoke 处统一，避免 ``'str' object has no attribute 'content'``。

    ``isError`` 必须一并保留：上游客户端用 ``call_tool_with_meta`` 暴露该标志，
    这里丢了就会让 ``RequestScopedOfficeClawMcpTool.invoke`` 的失败补偿层
    （``getattr(result, "isError", False)``）永远不触发，MCP 工具失败被上报为成功。
    """

    def __init__(self, client: Any) -> None:
        self._client = client

    async def list_tools(self, *, timeout: float | None = None) -> list[dict[str, Any]]:
        if timeout is not None:
            listed = await self._client.list_tools(timeout=timeout)
        else:
            listed = await self._client.list_tools()
        # openjiuwen 客户端返回 McpToolCard 列表；也兼容 ListToolsResult 与 dict 列表。
        items = listed if isinstance(listed, list) else getattr(listed, "tools", None) or []
        defs: list[dict[str, Any]] = []
        for tool in items:
            read = tool.get if isinstance(tool, Mapping) else functools.partial(getattr, tool)
            name = str(read("name", "") or "").strip()
            if not name:
                logger.warning("remote MCP list_tools returned a tool without name, skipped")
                continue
            defs.append({
                "name": name,
                "description": read("description", "") or "",
                "input_params": read("input_params", None) or read("inputSchema", None) or {},
            })
        return defs

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        from mcp.types import CallToolResult, TextContent

        raw, is_error = await self._call_with_meta(name, arguments)
        # 失败标志必须保留：消费端按 ``getattr(result, "isError", False)`` 补
        # 失败信封，丢在这里等于把工具失败伪装成成功。
        is_error = bool(is_error)
        # extract_mcp_tool_result_content 对空结果返回 None。
        if raw is None:
            return CallToolResult(content=[], isError=is_error)
        # 按 extract_mcp_tool_result_content 的实际返回形状分类型装箱，
        # 避免 str(dict) 产出 Python repr 让 LLM 难解析。
        text = _remote_mcp_result_to_text(raw)
        return CallToolResult(content=[TextContent(type="text", text=text)], isError=is_error)

    async def _call_with_meta(
        self, name: str, arguments: dict[str, Any]
    ) -> tuple[Any, bool]:
        """Prefer the client's ``call_tool_with_meta``; fall back to plain text."""
        call_with_meta = getattr(self._client, "call_tool_with_meta", None)
        if callable(call_with_meta) and _meta_pairs_with_call_tool(self._client):
            raw, is_error = await call_with_meta(name, arguments)
            return raw, bool(is_error)
        self._warn_meta_fallback()
        return await self._client.call_tool(name, arguments), False

    def _warn_meta_fallback(self) -> None:
        """旧 client 无 meta API 时按 client 类型告警一次。

        回退是刻意的兼容（旧版 openjiuwen 不误报），但这条路径上 ``isError``
        恒丢失；没有可观测信号，现场无法发现"依赖没升级导致失败检测静默失效"。
        每次回退留 debug，warning 只发一次，避免逐请求刷日志。
        """
        client_cls = type(self._client)
        key = f"{client_cls.__module__}.{client_cls.__qualname__}"
        logger.debug("remote MCP client %s has no usable call_tool_with_meta; using call_tool", key)
        if key in _META_FALLBACK_WARNED_CLIENTS:
            return
        _META_FALLBACK_WARNED_CLIENTS.add(key)
        logger.warning(
            "remote MCP client %s does not provide a paired call_tool_with_meta; isError is "
            "dropped and MCP tool failures may be reported as success. Upgrade the "
            "openjiuwen/agent-core dependency to restore failure detection.",
            key,
        )


def _remote_mcp_result_to_text(raw: Any) -> str:
    """把 extract_mcp_tool_result_content 的裸返回值规整成可读文本。

    返回形状：str（文本/image 占位串）/ dict（model_dump）/ 原始 data（base64 等）/ 其它。
    - str：原样用。
    - dict：JSON 序列化（ensure_ascii=False 保留中文），比 str() 的 repr 可读。
    - 其它：str() 兜底。
    """
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        try:
            return json.dumps(raw, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(raw)
    return str(raw)


_MCP_SUMMARY_MAX_CHARS = 4_000


def _mcp_binary_summary(mime_type: Any, data: Any) -> str:
    label = str(mime_type) if mime_type else "unknown"
    unit = "base64 chars" if isinstance(data, str) else "bytes"
    return f"[binary content: {label}, {len(data)} {unit}]"


def _redact_mcp_binary_fields(value: Any) -> Any:
    if isinstance(value, dict):
        for key, item in list(value.items()):
            if key in {"data", "blob"} and isinstance(item, (str, bytes, bytearray)):
                mime_type = value.get("mimeType") or value.get("mime_type")
                value[key] = _mcp_binary_summary(mime_type, item)
                continue
            value[key] = _redact_mcp_binary_fields(item)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            value[index] = _redact_mcp_binary_fields(item)
    return value


def _mcp_non_text_summary(item: Any) -> Any:
    mime_type = getattr(item, "mimeType", None) or getattr(item, "mime_type", None)
    data = getattr(item, "data", None)
    if data is not None:
        if mime_type and str(mime_type).startswith("image/"):
            unit = "base64 chars" if isinstance(data, str) else "bytes"
            return f"[image content: {mime_type}, {len(data)} {unit}]"
        return _mcp_binary_summary(mime_type, data)
    if hasattr(item, "model_dump"):
        dumped = item.model_dump(exclude_none=True)
        return _redact_mcp_binary_fields(dumped)
    return str(item)


def _stringify_mcp_summary(value: Any) -> str:
    text = str(value)
    if len(text) <= _MCP_SUMMARY_MAX_CHARS:
        return text
    return text[:_MCP_SUMMARY_MAX_CHARS] + "...[truncated]"


def _extract_mcp_result_text(result: Any) -> str | None:
    """合并 CallToolResult 的全部 text block，并保留非 text block 摘要。

    remote 路径已经由 openjiuwen 的 ``extract_mcp_tool_result_content`` 处理；
    stdio 路径直接拿到原生 ``CallToolResult``，不能只取 ``content[-1]``，
    否则正文后追加的元数据块、图片或二进制资源会让前面的文本丢失。
    非 text block 一律生成有界摘要，禁止把 base64/blob 原文塞进模型上下文。
    """
    content = getattr(result, "content", None)
    if not content:
        return None
    parts: list[str] = []
    for item in content:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            if text:
                parts.append(text)
            continue
        summary = _mcp_non_text_summary(item)
        if summary is not None:
            parts.append(
                summary if isinstance(summary, str) else _stringify_mcp_summary(summary)
            )
    if parts:
        return "\n".join(parts)
    if all(isinstance(getattr(item, "text", None), str) for item in content):
        return getattr(content[-1], "text", None)
    return None


async def _drain_queue_with_error(worker: _PooledMcpWorker, exc: BaseException) -> None:
    """Fail any already-queued callers when the worker cannot start."""
    while not worker.queue.empty():
        req = worker.queue.get_nowait()
        if req is None:
            continue
        if not req.future.done():
            req.future.set_exception(exc)
        worker.queue.task_done()


async def acquire_request_scoped_mcp_session(
    request_id: str,
    server_name: str,
    params: Mapping[str, Any],
    *,
    force_rebuild: bool = False,
    _discovery: _DiscoveryScope | None = None,
) -> Any:
    """Return a long-lived ``_PooledMcpWorker`` for this request+connector.

    owner task 首次用时起、后续 invoke 复用；死掉时透明重建。
    force_rebuild=True 丢弃缓存 worker 起新的（invoke 重试路径在死进程后用）。
    """

    key = (str(request_id or ""), str(server_name or ""))
    worker = _request_scoped_mcp_sessions.get(key)
    if force_rebuild and worker is not None:
        await _close_pooled_worker(worker, key)
        worker = None
    if worker is not None and worker.alive:
        return worker
    # (re)build：旧 worker 缺失或已死。串行化 build 以免同 key 并发首调起多个 owner task。
    async with _request_scoped_mcp_build_lock:
        worker = _request_scoped_mcp_sessions.get(key)
        if worker is not None and worker.alive:
            return worker
        if not force_rebuild:
            prepared = _take_discovery_worker(key, params, _discovery or _request_discovery.get())
            if prepared is not None:
                _request_scoped_mcp_sessions[key] = prepared
                return prepared
        worker = _PooledMcpWorker(server_name)
        _request_scoped_mcp_sessions[key] = worker
        # create_task 会复制当前 context，但 stdio 的 task group 在 owner task 内进入，
        # cancel scope 属于 owner task，跨 invoke task 安全。
        worker.task = asyncio.create_task(_run_mcp_worker(params, worker))
    return worker


async def shutdown_pooled_mcp_worker(
    worker: _PooledMcpWorker,
    *,
    reason: str = "shutdown",
) -> None:
    """Best-effort stop of one pooled worker (kills the stdio process)."""

    worker.close_reason = worker.close_reason or reason
    task = worker.task
    if task is None:
        return
    # Ask the owner loop to exit gracefully, then await (cancel as fallback).
    # 等待既有 owner task 不会改变上下文归属；超时取消后仍等它完成 finally。
    try:
        worker.queue.put_nowait(None)
    except Exception as exc:
        logger.warning(
            "MCP worker close: put_nowait(None) failed server=%s error=%s "
            "(will fall back to task.cancel)",
            worker.server_name,
            exc,
        )
    try:
        with anyio.fail_after(5.0):
            await task
    except TimeoutError:
        # anyio.fail_after 抛内置 TimeoutError（asyncio.TimeoutError 的父类）。
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception) as exc:
            logger.debug(
                "mcp_config.shutdown_pooled_mcp_worker timed-out task cleanup ignored: %s",
                type(exc).__name__,
            )
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if task.done() and not (current is not None and current.cancelling()):
            logger.warning(
                "MCP worker owner task ended cancelled server=%s reason=%s",
                worker.server_name,
                worker.close_reason,
            )
            return
        # 清理路径自身被 cancel：仍 cancel worker 以免 stdio 进程/浏览器泄漏。
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception) as exc:
            logger.debug(
                "mcp_config.shutdown_pooled_mcp_worker cancelled cleanup ignored: %s",
                type(exc).__name__,
            )
        raise
    except Exception as exc:
        # owner task 抛了非超时/非 cancel 的异常（多数是已结束），记录一下根因。
        logger.warning(
            "MCP worker owner task exited with error server=%s error=%s",
            worker.server_name,
            exc,
        )


_retire_tasks: set[asyncio.Task] = set()


def _retire_grace_s(worker: _PooledMcpWorker) -> float:
    raw = str(os.environ.get("MCP_REGISTRY_WORKER_RETIRE_GRACE_S", "") or "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = 0.0
        if value > 0:
            return value
    base = worker.call_timeout_s or _MCP_CALL_TOOL_TIMEOUT_S
    return base + 30.0


async def retire_pooled_mcp_worker(
    worker: _PooledMcpWorker,
    *,
    reason: str = "",
    grace_s: float | None = None,
) -> None:
    """Stop accepting new calls; let in-flight calls finish, then close."""

    worker.retiring = True
    if reason:
        worker.close_reason = reason
    task = worker.task
    if task is None:
        return
    try:
        worker.queue.put_nowait(None)
    except Exception as exc:
        logger.warning(
            "MCP worker retire: put_nowait(None) failed server=%s reason=%s error=%s",
            worker.server_name,
            reason,
            exc,
        )
    grace = grace_s if grace_s is not None else _retire_grace_s(worker)
    reaper = asyncio.create_task(_reap_retired_mcp_worker(worker, grace, reason))
    _retire_tasks.add(reaper)
    reaper.add_done_callback(_retire_tasks.discard)


async def _reap_retired_mcp_worker(
    worker: _PooledMcpWorker,
    grace_s: float,
    reason: str,
) -> None:
    task = worker.task
    if task is None:
        return
    try:
        with anyio.fail_after(grace_s):
            await task
    except TimeoutError:
        logger.warning(
            "MCP worker retire timeout, force cancel server=%s reason=%s inflight=%s",
            worker.server_name,
            reason,
            worker.inflight,
        )
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception) as exc:
            logger.debug(
                "mcp_config._reap_retired_mcp_worker timeout cleanup ignored: %s",
                type(exc).__name__,
            )
    except asyncio.CancelledError:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception) as exc:
            logger.debug(
                "mcp_config._reap_retired_mcp_worker cancelled cleanup ignored: %s",
                type(exc).__name__,
            )
        raise
    except Exception as exc:
        logger.warning(
            "MCP worker retired with error server=%s reason=%s error=%r",
            worker.server_name,
            reason,
            exc,
        )
    else:
        logger.info(
            "MCP worker retired server=%s reason=%s",
            worker.server_name,
            reason,
        )


async def _close_pooled_worker(
    worker: _PooledMcpWorker,
    key: tuple[str, str],
) -> None:
    """Best-effort stop+remove one request-scoped pooled worker."""

    _request_scoped_mcp_sessions.pop(key, None)
    await shutdown_pooled_mcp_worker(worker)


async def release_request_scoped_mcp_sessions(request_id: str) -> None:
    """Stop every long-lived MCP worker for one request (cleanup hook)."""

    rid = str(request_id or "")
    keys = [k for k in _request_scoped_mcp_sessions if k[0] == rid]
    for key in keys:
        worker = _request_scoped_mcp_sessions.get(key)
        if worker is None:
            continue
        await _close_pooled_worker(worker, key)


OFFICE_CLAW_REQUEST_TOOL_ID_PREFIX = "office-claw-request-"
MCP_REGISTRY_REQUEST_TOOL_ID_PREFIX = "mcp-registry-request-"
REQUEST_SCOPED_MCP_TOOL_ID_PREFIXES = (
    OFFICE_CLAW_REQUEST_TOOL_ID_PREFIX,
    MCP_REGISTRY_REQUEST_TOOL_ID_PREFIX,
)
OFFICE_CLAW_EXPECTED_TOOL_IDS_KWARG = "_office_claw_expected_tool_ids"


def is_request_scoped_mcp_tool_id(tool_id: str) -> bool:
    """True for request-scoped MCP tool ids (legacy office-claw or registry)."""

    normalized = str(tool_id or "").strip()
    return any(normalized.startswith(prefix) for prefix in REQUEST_SCOPED_MCP_TOOL_ID_PREFIXES)

# Attribute name used to store the request-scoped OfficeClaw tool id allowlist.
# The allowlist must cross the asyncio task boundary between the caller's task
# (where ``bind_active_office_claw_mcp_tools`` sets a ContextVar) and the
# DeepAgent's supervisor / round task (created at session startup, before the
# ContextVar is set).  Storing the ids on the shared ability_manager gives the
# round task a reliable source to re-bind the ContextVar before invoking an
# OfficeClaw MCP tool.
_OFFICE_CLAW_TOOL_IDS_ATTR = "_active_office_claw_tool_ids"

# Task-local allowlist for request-scoped OfficeClaw tool ids. Set for the
# duration of one Relay chat.send so a concurrent session cannot invoke this
# request's MCP tools (or vice versa) via a polluted short-name AbilityManager.
_active_office_claw_tool_ids: ContextVar[frozenset[str] | None] = ContextVar(
    "active_office_claw_tool_ids",
    default=None,
)

# Process-local live registrations. DeepAgent runs tools on an interaction
# round task created by the supervisor, which does not inherit the facade
# task's ContextVar. ProgressiveToolRail / Tool.invoke re-bind from here.
_live_office_claw_allowlists_by_tool_id: dict[str, frozenset[str]] = {}
_live_office_claw_registration_count_by_tool_name: dict[str, int] = {}
_live_office_claw_tool_instances: weakref.WeakKeyDictionary[Any, frozenset[str]] = (
    weakref.WeakKeyDictionary()
)
_live_request_scoped_mcp_registrations_by_session: dict[
    str, OfficeClawMcpRegistration
] = {}
_live_office_claw_allowlist_lock = threading.Lock()


def _office_claw_tool_name_from_tool_id(tool_id: str) -> str:
    normalized = str(tool_id or "").strip()
    marker = ".office-claw."
    if marker in normalized:
        return normalized.split(marker, 1)[1]
    return normalized.rsplit(".", 1)[-1]


def publish_live_office_claw_allowlist(tool_ids: Iterable[str]) -> None:
    """Publish a request's OfficeClaw tool ids for interaction-round re-bind."""

    ids = frozenset(str(tool_id).strip() for tool_id in tool_ids if str(tool_id).strip())
    seen_names: set[str] = set()
    with _live_office_claw_allowlist_lock:
        for tool_id in ids:
            _live_office_claw_allowlists_by_tool_id[tool_id] = ids
            tool_name = _office_claw_tool_name_from_tool_id(tool_id)
            if tool_name in seen_names:
                continue
            seen_names.add(tool_name)
            _live_office_claw_registration_count_by_tool_name[tool_name] = (
                _live_office_claw_registration_count_by_tool_name.get(tool_name, 0) + 1
            )


def revoke_live_office_claw_allowlist(tool_ids: Iterable[str]) -> None:
    """Drop live allowlist entries after request-scoped MCP cleanup."""

    seen_names: set[str] = set()
    with _live_office_claw_allowlist_lock:
        for tool_id in tool_ids:
            normalized = str(tool_id or "").strip()
            if normalized:
                _live_office_claw_allowlists_by_tool_id.pop(normalized, None)
                tool_name = _office_claw_tool_name_from_tool_id(normalized)
                if tool_name in seen_names:
                    continue
                seen_names.add(tool_name)
                count = _live_office_claw_registration_count_by_tool_name.get(tool_name, 0)
                if count <= 1:
                    _live_office_claw_registration_count_by_tool_name.pop(tool_name, None)
                else:
                    _live_office_claw_registration_count_by_tool_name[tool_name] = count - 1


def get_live_office_claw_allowlist_for_tool_id(tool_id: str) -> frozenset[str] | None:
    """Return the live allowlist that currently owns ``tool_id``, if any."""

    normalized = str(tool_id or "").strip()
    if not normalized:
        return None
    with _live_office_claw_allowlist_lock:
        return _live_office_claw_allowlists_by_tool_id.get(normalized)


def is_office_claw_tool_name_live_concurrent(tool_name: str) -> bool:
    """True when more than one live request-scoped registration owns ``tool_name``."""

    normalized = str(tool_name or "").strip()
    if not normalized:
        return False
    with _live_office_claw_allowlist_lock:
        return _live_office_claw_registration_count_by_tool_name.get(normalized, 0) > 1


def register_live_office_claw_tool_instance(
    tool: RequestScopedOfficeClawMcpTool,
    tool_ids: Iterable[str],
) -> None:
    """Track one request-scoped tool object for safe unbound re-bind."""

    ids = frozenset(str(tool_id).strip() for tool_id in tool_ids if str(tool_id).strip())
    if ids:
        with _live_office_claw_allowlist_lock:
            _live_office_claw_tool_instances[tool] = ids


def unregister_live_office_claw_tool_instance(tool: RequestScopedOfficeClawMcpTool) -> None:
    """Drop a request-scoped tool object from the live instance registry."""

    with _live_office_claw_allowlist_lock:
        _live_office_claw_tool_instances.pop(tool, None)


def get_live_office_claw_allowlist_for_tool_instance(
    tool: RequestScopedOfficeClawMcpTool,
) -> frozenset[str] | None:
    """Return the allowlist registered for this tool object, if still live."""

    with _live_office_claw_allowlist_lock:
        return _live_office_claw_tool_instances.get(tool)


def publish_request_scoped_mcp_registration(
    registration: OfficeClawMcpRegistration,
) -> None:
    """Expose the current request's MCP tools to in-process Team members."""

    session_id = str(registration.session_id or "").strip()
    if not session_id:
        return
    with _live_office_claw_allowlist_lock:
        _live_request_scoped_mcp_registrations_by_session[session_id] = registration


def get_request_scoped_mcp_registration(
    session_id: str,
) -> OfficeClawMcpRegistration | None:
    """Return the current in-process request-scoped MCP registration for a session."""

    normalized = str(session_id or "").strip()
    if not normalized:
        return None
    with _live_office_claw_allowlist_lock:
        return _live_request_scoped_mcp_registrations_by_session.get(normalized)


def replace_request_scoped_mcp_registration(
    expected: OfficeClawMcpRegistration,
    replacement: OfficeClawMcpRegistration,
) -> bool:
    """Replace one session state only while *expected* still owns it."""

    session_id = str(expected.session_id or "").strip()
    replacement_session_id = str(replacement.session_id or "").strip()
    if not session_id or replacement_session_id != session_id:
        return False
    with _live_office_claw_allowlist_lock:
        if _live_request_scoped_mcp_registrations_by_session.get(session_id) is not expected:
            return False
        _live_request_scoped_mcp_registrations_by_session[session_id] = replacement
        return True


def revoke_request_scoped_mcp_registration(
    registration: OfficeClawMcpRegistration,
) -> None:
    """Revoke *registration* without clearing a newer request for the session."""

    session_id = str(registration.session_id or "").strip()
    if not session_id:
        return
    with _live_office_claw_allowlist_lock:
        current = _live_request_scoped_mcp_registrations_by_session.get(session_id)
        if current is registration:
            _live_request_scoped_mcp_registrations_by_session.pop(session_id, None)


def office_claw_tool_identity_value(tool: Any, key: str) -> str:
    """读取工具绑定的调用身份：注册面条目在本轮执行时参数里，旧通道在进程 env 里。"""

    runtime = getattr(tool, "_runtime_params", None)
    if isinstance(runtime, Mapping):
        value = str(runtime.get(key) or "").strip()
        if value:
            return value
    params = getattr(tool, "_params", None)
    env = params.get("env") if isinstance(params, Mapping) else None
    if not isinstance(env, Mapping):
        return ""
    return str(env.get(key) or "").strip()


def _office_claw_tool_invocation_id(tool: Any) -> str:
    return office_claw_tool_identity_value(tool, "OFFICE_CLAW_INVOCATION_ID")


def office_claw_thread_id_from_tools(tools: Iterable[Any] | None) -> str:
    """Return the first OFFICE_CLAW_THREAD_ID pinned into request-scoped MCP tools."""

    for tool in tools or ():
        thread_id = office_claw_tool_identity_value(tool, "OFFICE_CLAW_THREAD_ID")
        if thread_id:
            return thread_id
    return ""


def resolve_active_office_claw_invocation_id() -> str | None:
    """Return the callback invocation id owned by the active allowlist, if known.

    Looks up live request-scoped tool instances whose registered allowlist matches
    the ContextVar binding. Used to refuse invokes whose subprocess env was pinned
    to a different Relay invocation (cross-session credential mix-ups).
    """

    allowed = get_active_office_claw_mcp_tool_ids()
    if not allowed:
        return None
    allowed_ids = frozenset(allowed)
    exact_match: str | None = None
    card_match: str | None = None
    with _live_office_claw_allowlist_lock:
        for tool, ids in _live_office_claw_tool_instances.items():
            inv = _office_claw_tool_invocation_id(tool)
            if not inv:
                continue
            if ids == allowed_ids:
                exact_match = inv
                break
            tool_id = str(getattr(getattr(tool, "_card", None), "id", "") or "")
            if card_match is None and tool_id in allowed_ids:
                card_match = inv
    return exact_match or card_match


def _clear_live_office_claw_allowlists_for_tests() -> None:
    with _live_office_claw_allowlist_lock:
        _live_office_claw_allowlists_by_tool_id.clear()
        _live_office_claw_registration_count_by_tool_name.clear()
        _live_office_claw_tool_instances.clear()
        _live_request_scoped_mcp_registrations_by_session.clear()


def _office_claw_tool_ids_carrier(agent: Any) -> Any:
    """Return the object that carries the request-scoped allowlist.

    The DeepAgent and its inner ReActAgent share the same ``ability_manager``
    (openjiuwen wires ``agent.ability_manager = deep_agent.ability_manager``),
    so storing the allowlist on the ability_manager makes it visible to
    whichever agent object runs the round (``ctx.agent`` may be either the
    DeepAgent or the ReActAgent).
    """

    if agent is None:
        return None
    ability_manager = getattr(agent, "ability_manager", None)
    if ability_manager is not None:
        return ability_manager
    return agent


@contextmanager
def bind_active_office_claw_mcp_tools(
    tool_ids: Iterable[str] | None,
) -> Iterator[None]:
    """Bind the request-scoped OfficeClaw tool id allowlist for this task."""

    allowed = frozenset(str(tool_id) for tool_id in (tool_ids or ()) if str(tool_id))
    token = _active_office_claw_tool_ids.set(allowed)
    try:
        yield
    finally:
        _active_office_claw_tool_ids.reset(token)


def set_agent_office_claw_tool_ids(agent: Any, tool_ids: Iterable[str] | None) -> None:
    """Store the request-scoped OfficeClaw tool id allowlist on the shared ability_manager.

    The ContextVar ``_active_office_claw_tool_ids`` cannot propagate to the
    DeepAgent's supervisor task because that task is created (via
    ``asyncio.create_task``) at session startup — before the caller enters
    ``bind_active_office_claw_mcp_tools``.  Storing the ids on the shared
    ability_manager gives the round task a way to re-bind the ContextVar
    before invoking an OfficeClaw MCP tool.
    """

    carrier = _office_claw_tool_ids_carrier(agent)
    if carrier is None:
        return
    ids = frozenset(str(tid) for tid in (tool_ids or ()) if str(tid))
    if ids:
        setattr(carrier, _OFFICE_CLAW_TOOL_IDS_ATTR, ids)
    else:
        try:
            delattr(carrier, _OFFICE_CLAW_TOOL_IDS_ATTR)
        except AttributeError as exc:
            logger.debug(
                "mcp_config.set_agent_office_claw_tool_ids ignored AttributeError: %s",
                type(exc).__name__,
            )


def clear_agent_office_claw_tool_ids(
    agent: Any,
    expected_tool_ids: Iterable[str] | None = None,
) -> None:
    """Remove the allowlist, optionally only when it still matches expected ids."""

    carrier = _office_claw_tool_ids_carrier(agent)
    if carrier is None:
        return
    if expected_tool_ids is not None:
        expected = frozenset(
            str(tool_id) for tool_id in expected_tool_ids if str(tool_id)
        )
        current = getattr(carrier, _OFFICE_CLAW_TOOL_IDS_ATTR, None)
        if current != expected:
            return
    try:
        delattr(carrier, _OFFICE_CLAW_TOOL_IDS_ATTR)
    except AttributeError as exc:
        logger.debug(
            "mcp_config.clear_agent_office_claw_tool_ids ignored AttributeError: %s",
            type(exc).__name__,
        )


@contextmanager
def bind_office_claw_from_agent(agent: Any) -> Iterator[None]:
    """Re-bind the ContextVar from the shared ability_manager for the current task.

    Call this inside the round task (e.g. in ``ProgressiveToolRail``) right
    before invoking an OfficeClaw MCP tool.  If the shared ability_manager
    carries a stored allowlist, the ContextVar is set for the duration of the
    call so that ``ensure_request_scoped_office_claw_tool_allowed`` passes.
    """

    carrier = _office_claw_tool_ids_carrier(agent)
    ids = getattr(carrier, _OFFICE_CLAW_TOOL_IDS_ATTR, None) if carrier is not None else None
    if not ids:
        logger.debug(
            "OfficeClaw request-scoped allowlist not found on carrier; "
            "leaving ContextVar unbound for this invoke (agent_type=%s)",
            type(agent).__name__ if agent is not None else None,
        )
        yield
        return
    token = _active_office_claw_tool_ids.set(ids)
    try:
        yield
    finally:
        _active_office_claw_tool_ids.reset(token)


def ensure_request_scoped_mcp_tool_allowed(tool_id: str) -> None:
    """Refuse request-scoped MCP tools outside the active request allowlist."""

    normalized = str(tool_id or "").strip()
    if not is_request_scoped_mcp_tool_id(normalized):
        return
    allowed = _active_office_claw_tool_ids.get()
    if allowed is None:
        raise RuntimeError(
            "MCP tool invoked without an active request binding; "
            "refusing unbound request-scoped invoke"
        )
    if normalized not in allowed:
        raise RuntimeError(
            "MCP tool is bound to another request; refusing cross-request invoke"
        )


def ensure_request_scoped_office_claw_tool_allowed(tool_id: str) -> None:
    """Backward-compatible alias of :func:`ensure_request_scoped_mcp_tool_allowed`."""

    ensure_request_scoped_mcp_tool_allowed(tool_id)


def ensure_office_claw_tool_invocation_matches_active(
    tool: RequestScopedOfficeClawMcpTool,
) -> None:
    """Refuse when the tool's MCP env invocation disagrees with the active allowlist."""

    expected = resolve_active_office_claw_invocation_id()
    if not expected:
        return
    actual = _office_claw_tool_invocation_id(tool)
    if actual and actual != expected:
        raise RuntimeError(
            "OfficeClaw MCP tool env invocation mismatches active request binding; "
            "refusing cross-request invoke"
        )


def get_active_office_claw_mcp_tool_ids() -> frozenset[str] | None:
    """Return the request-local OfficeClaw tool id allowlist, if bound."""

    return _active_office_claw_tool_ids.get()


def resolve_active_office_claw_tool_id(tool_name: str) -> str | None:
    """Map a short tool name to this request's OfficeClaw tool id.

    Request-scoped ids look like
    ``office-claw-request-<hash>.office-claw.<tool_name>``. ProgressiveToolRail
    may hold a stale AbilityManager card whose id points at another request's
    (already cleaned-up) registration; the active allowlist is the authority
    for *this* chat.send.
    """

    name = str(tool_name or "").strip()
    if not name:
        return None
    allowed = _active_office_claw_tool_ids.get()
    if not allowed:
        return None
    suffix = f".{name}"
    matches = [
        tool_id
        for tool_id in allowed
        if tool_id.endswith(suffix) or tool_id.rsplit(".", 1)[-1] == name
    ]
    if not matches and sanitize_llm_tool_name is not None:
        # Fallback for sanitized model-facing names: AbilityManager may expose a
        # raw tool name (embedded after the ``<scope>.<server>.`` part of the id)
        # in an LLM-safe form, e.g. ``aippt.doc_beautify`` -> ``aippt_doc_beautify``
        # (OpenAI-compatible providers reject dots). Scan every dot position so
        # dotted raw names still match their sanitized exposed name. Requires
        # the newer agent-core; without it no sanitized names exist upstream,
        # so exact matching above is authoritative and this stays skipped.
        for tool_id in allowed:
            _, sep, remainder = tool_id.partition(".")
            if not sep or "." not in remainder:
                continue
            position = remainder.find(".")
            while position != -1:
                candidate = remainder[position + 1:]
                if candidate and sanitize_llm_tool_name(candidate) == name:
                    matches.append(tool_id)
                    break
                position = remainder.find(".", position + 1)
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]
    # Prefer the canonical request-scoped shape when multiple ids match.
    preferred = [
        tool_id
        for tool_id in matches
        if is_request_scoped_mcp_tool_id(tool_id) and tool_id.endswith(suffix)
    ]
    return preferred[0] if preferred else matches[0]


def extract_office_claw_mcp(params: Any) -> dict[str, Any] | None:
    """Return only the legacy ``office_claw_mcp`` request field."""

    if not isinstance(params, dict):
        return None
    raw = params.get("office_claw_mcp")
    if not isinstance(raw, dict) or not raw:
        return None
    return dict(raw)


def extract_request_mcp_servers(params: Any) -> dict[str, dict[str, Any]] | None:
    """取 ``request_mcp_servers.mcpServers`` 的用户连接器 map。

    前端 的 buildMcpRequestFields 把用户配置的连接器放这里，值仅含启动配置
    （stdio: {command,args,cwd,env?}；remote: {type,url,auth_headers?}），无 tool schema，
    需由 list_request_mcp_server_tools 发现。无该字段返回 None。
    """

    if not isinstance(params, dict):
        return None
    raw = params.get("request_mcp_servers")
    if not isinstance(raw, dict):
        return None
    servers = raw.get("mcpServers")
    if not isinstance(servers, dict) or not servers:
        return None
    cleaned: dict[str, dict[str, Any]] = {}
    for name, cfg in servers.items():
        server_name = str(name or "").strip()
        if not server_name or not isinstance(cfg, dict):
            continue
        cleaned[server_name] = dict(cfg)
    return cleaned or None


def filter_request_mcp_servers_by_template(
    request_mcp_servers: Mapping[str, Mapping[str, Any]] | None,
    template_entries: Iterable[Mapping[str, Any]],
) -> tuple[dict[str, dict[str, Any]] | None, dict[str, str]]:
    """企业版边界：只保留与管理端 MCP 模板一致的请求级连接器。

    匹配规则为「名称精确 + 归一化传输类型一致 + URL（strip 后）完全一致」。
    名称不在模板中记 ``CONNECTOR_NOT_IN_TEMPLATE``；同名但传输类型或 URL
    不一致记 ``CONNECTOR_TEMPLATE_MISMATCH``。模板为空时全部拒绝
    （fail-closed），调用方据此不建立连接、也不暴露任何工具。

    Returns:
        ``(kept, rejected)``：kept 为空时返回 ``None``，与
        ``extract_request_mcp_servers`` 的「无连接器」语义一致；
        rejected 为 ``server_name -> 原因``。
    """
    if not request_mcp_servers:
        return None, {}

    template_matches: dict[str, set[tuple[str, str]]] = {}
    for entry in template_entries or ():
        if not isinstance(entry, Mapping):
            continue
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        # 与 build_mcp_server_config 对齐：模板以 ``transport`` 为准，``type`` 仅作兼容。
        transport = _normalize_mcp_client_type(
            entry.get("transport") or entry.get("type")
        )
        # 企业版模板只支持远程连接器：stdio 条目不参与匹配，避免同名请求以任意
        # command 借模板名通过（否则匹配键退化为 (name, "stdio")，构成命令执行面）。
        if transport == "stdio":
            continue
        url = str(entry.get("url") or "").strip()
        template_matches.setdefault(name, set()).add((transport, url))

    kept: dict[str, dict[str, Any]] = {}
    rejected: dict[str, str] = {}
    for raw_name, raw_config in request_mcp_servers.items():
        name = str(raw_name or "").strip()
        if not name or not isinstance(raw_config, Mapping):
            continue
        matches = template_matches.get(name)
        if not matches:
            rejected[name] = CONNECTOR_NOT_IN_TEMPLATE
            continue
        transport = _normalize_mcp_client_type(
            raw_config.get("type") or raw_config.get("transport")
        )
        url = str(raw_config.get("url") or "").strip()
        if (transport, url) not in matches:
            rejected[name] = CONNECTOR_TEMPLATE_MISMATCH
            continue
        kept[name] = dict(raw_config)
    return (kept or None), rejected


def _normalized_path(value: str) -> str:
    return os.path.normcase(str(Path(value).expanduser().resolve(strict=False)))


def validate_office_claw_mcp_config(
    config: Mapping[str, Any],
    *,
    environ: Mapping[str, str] | None = None,
    extra_env_keys: Iterable[str] = (),
) -> dict[str, Any]:
    """Validate request config against Relay's startup-time MCP identity.

    The request may choose only callback-related environment values. The
    executable, arguments, and working directory must exactly match the values
    with which Relay started Jiuwen, preventing this request field from
    becoming a general-purpose subprocess execution surface.
    """

    env_source = os.environ if environ is None else environ
    expected_command = str(env_source.get("OFFICE_CLAW_MCP_COMMAND") or "").strip()
    expected_args_raw = str(env_source.get("OFFICE_CLAW_MCP_ARGS_JSON") or "").strip()
    expected_cwd = str(env_source.get("OFFICE_CLAW_MCP_CWD") or "").strip()
    if not expected_command or not expected_args_raw or not expected_cwd:
        raise ValueError("Relay OfficeClaw MCP startup identity is incomplete")

    try:
        expected_args = json.loads(expected_args_raw)
    except json.JSONDecodeError as exc:
        raise ValueError("OFFICE_CLAW_MCP_ARGS_JSON is invalid") from exc
    if not isinstance(expected_args, list):
        raise ValueError("OFFICE_CLAW_MCP_ARGS_JSON must contain a list")
    expected_args = [str(item) for item in expected_args]

    command = str(config.get("command") or "").strip()
    args = config.get("args")
    cwd = str(config.get("cwd") or "").strip()
    request_env = config.get("env")
    if not command:
        raise ValueError("office_claw_mcp command is required")
    if not isinstance(args, list):
        raise ValueError("office_claw_mcp args must be a list")
    if not cwd:
        raise ValueError("office_claw_mcp cwd is required")
    if not isinstance(request_env, dict):
        raise ValueError("office_claw_mcp env must be an object")

    normalized_args = [str(item) for item in args]
    if _normalized_path(command) != _normalized_path(expected_command):
        raise ValueError(
            "office_claw_mcp command does not match Relay startup identity"
        )
    if normalized_args != expected_args:
        raise ValueError("office_claw_mcp args do not match Relay startup identity")
    if _normalized_path(cwd) != _normalized_path(expected_cwd):
        raise ValueError("office_claw_mcp cwd does not match Relay startup identity")

    unknown_env_keys = {str(key) for key in request_env}.difference(
        _OFFICE_CLAW_MCP_ENV_KEYS, extra_env_keys
    )
    if unknown_env_keys:
        raise ValueError(
            "office_claw_mcp env contains unsupported keys: "
            + ", ".join(sorted(unknown_env_keys))
        )

    return {
        "command": command,
        "args": normalized_args,
        "cwd": cwd,
        "env": {
            str(key): str(value)
            for key, value in request_env.items()
            if key is not None and value is not None
        },
    }


def _stdio_server_parameters(params: Mapping[str, Any]):
    from mcp import StdioServerParameters

    raw_cwd = params.get("cwd")
    cwd = str(raw_cwd).strip() if isinstance(raw_cwd, str) and str(raw_cwd).strip() else None
    raw_env = params.get("env")
    env = dict(raw_env) if isinstance(raw_env, dict) and raw_env else None
    return StdioServerParameters(
        command=str(params["command"]),
        args=list(params.get("args") or []),
        env=env,
        cwd=cwd,
        encoding_error_handler="strict",
    )


async def _list_office_claw_mcp_tools_uncached(
    params: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Start OfficeClaw MCP once, collect its tool schemas, then stop it."""

    from mcp import ClientSession
    from mcp.client.stdio import stdio_client

    stack = AsyncExitStack()
    try:
        read, write = await stack.enter_async_context(
            stdio_client(_stdio_server_parameters(params))
        )
        session = await stack.enter_async_context(
            ClientSession(read, write, sampling_callback=None)
        )
        await session.initialize()
        response = await session.list_tools()
        return [
            {
                "name": tool.name,
                "description": getattr(tool, "description", "") or "",
                "input_params": getattr(tool, "inputSchema", {}) or {},
            }
            for tool in response.tools
        ]
    finally:
        await stack.aclose()


def _apply_tool_filter(
    tool_defs: list[dict[str, Any]],
    config: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """按 config.tool_filter（启用工具名白名单）裁剪 tool defs。

    缺省/非 list → 全量返回（兼容旧载荷）；空 list → 空列表（server 保留在册，
    注入零工具）。工具名与 OA 侧 mcp_connector_tools.tool_name 同源（均来自
    MCP tools/list 的 name），两侧天然一致。
    """
    raw = config.get("tool_filter")
    if not isinstance(raw, list):
        return tool_defs
    allow = {str(name).strip() for name in raw if str(name).strip()}
    if not allow:
        return []
    return [
        tool for tool in tool_defs
        if str(tool.get("name") or "").strip() in allow
    ]


@dataclass
class _RequestDiscovery:
    config: dict
    task: asyncio.Task
    worker: _PooledMcpWorker
    consumed: bool = False


@dataclass
class _DiscoveryScope:
    request_id: str
    pending: dict[tuple[str, str], _RequestDiscovery] = dataclass_field(default_factory=dict)


_request_discovery: ContextVar[_DiscoveryScope | None] = ContextVar("request_mcp_discovery", default=None)


def ensure_mcp_transport_patches() -> None:
    """首次远程预取可能早于 Adapter 构造，两条入口共用幂等的传输层装配。"""
    from jiuwenswarm.common.mcp_call_timeout_patch import apply_mcp_call_timeout_patch
    from jiuwenswarm.common.mcp_http_hook import apply_mcp_http_auth_patch

    apply_mcp_call_timeout_patch()
    apply_mcp_http_auth_patch()


def start_request_mcp_discovery(request, *, exclude_names: Iterable[str] | None = None) -> None:
    """Pick up connectors added after the request hook without querying registry-owned names.

    ``exclude_names``：chat prep 已离线发现并暂存结果的连接器。这些名字在锁内
    只会从 stash 消费，prefetch 再建连纯属浪费，故跳过。
    """
    scope = _request_discovery.get()
    if not scope or not scope.request_id or request.request_id != scope.request_id:
        return
    params = request.params
    servers = extract_request_mcp_servers(params)
    if not servers or len(scope.pending) >= 4:
        return
    covered = params.get("mcp_server_list")
    if covered is not None and not isinstance(covered, list):
        return  # Registration reports malformed lists.
    excluded = {str(name or "").strip() for name in covered or ()}
    excluded.add("office-claw")
    if exclude_names:
        excluded.update(str(name or "").strip() for name in exclude_names)
    for name, config in servers.items():
        key = (scope.request_id, name)
        if name in excluded or key in scope.pending or key in _request_scoped_mcp_sessions:
            continue
        if _normalize_mcp_client_type(config.get("type")) not in {"sse", "streamable-http"}:
            continue
        if not scope.pending:
            ensure_mcp_transport_patches()
        snapshot = copy.deepcopy(config)
        worker = _PooledMcpWorker(name)
        task = asyncio.create_task(list_request_mcp_server_tools(name, snapshot, _worker=worker))
        scope.pending[key] = _RequestDiscovery(snapshot, task, worker)
        if len(scope.pending) == 4:
            break


@asynccontextmanager
async def prefetch_request_mcp_tools(request):
    """Keep discovery workers private until the matching request actually uses a tool."""
    if not request.request_id:
        yield
        return
    scope = _DiscoveryScope(request.request_id)
    token = _request_discovery.set(scope)
    try:
        start_request_mcp_discovery(request)
        yield
    finally:
        try:
            await close_request_mcp_discovery(scope.request_id)
        finally:
            _request_discovery.reset(token)


async def close_request_mcp_discovery(request_id: str) -> None:
    """Drain unclaimed workers before publishing the request's terminal chunk."""
    scope = _request_discovery.get()
    if scope is None or not scope.request_id or scope.request_id != request_id:
        return
    scope.request_id = ""  # Invalidate copies inherited by long-lived session tasks.
    entries = list(scope.pending.values())
    if entries:
        for entry in entries:
            entry.task.cancel()
        try:
            await asyncio.gather(*(entry.task for entry in entries), return_exceptions=True)
        finally:
            await asyncio.gather(*(shutdown_pooled_mcp_worker(e.worker) for e in entries if e.worker.alive))
            scope.pending.clear()


def take_request_mcp_discovery(request_id: str, name: str, config: dict) -> asyncio.Task | None:
    scope = _request_discovery.get()
    key = (request_id, name)
    entry = scope.pending.get(key) if scope and scope.request_id == request_id else None
    if entry and not entry.consumed and entry.config == config:
        entry.consumed = True
        return entry.task
    return None


def _discovery_fingerprint(params: Mapping[str, Any]) -> str:
    # The registry may modify nested auth headers in place after discovery.
    try:
        payload = json.dumps(dict(params), sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        return ""
    return hashlib.sha256(payload.encode()).hexdigest()


def _take_discovery_worker(
    key: tuple[str, str], params: Mapping[str, Any], scope: _DiscoveryScope | None,
) -> _PooledMcpWorker | None:
    if scope is None or scope.request_id != key[0]:
        return None
    entry = scope.pending.get(key)
    if not entry or not entry.consumed:
        return None
    if not entry.worker.alive or not entry.task.done():
        return None
    if entry.task.cancelled() or entry.task.exception() is not None:
        return None
    tools, _ = entry.task.result()
    fingerprint = entry.worker.params_fingerprint
    if not tools or not fingerprint or fingerprint != _discovery_fingerprint(params):
        return None
    # Transfer ownership only here. Normal request cleanup now closes this worker.
    return scope.pending.pop(key).worker


async def list_request_mcp_server_tools(
    server_name: str,
    config: Mapping[str, Any],
    *,
    _worker: _PooledMcpWorker | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """发现单个用户连接器的 tool schema，并按 config.tool_filter 裁剪。

    本函数是所有工具发现的唯一入口（McpServerRegistry._discover / 周期扫描 /
    旧路径 request-scoped 注册均调用），在入口统一过滤即可让三条消费路径
    同时只暴露启用工具。过滤只影响工具列表，不影响 connect_params。

    空名单（[] / 全空白项）短路：全关工具不依赖连接器可达性
    （「全关工具 ≠ 断开连接器」）——不建立 MCP 连接、不调 tools/list，
    返回最小 connect_params 供 registry 入册占位（零工具，不会被 acquire；
    filter 变化触发 update 重扫时会走真实发现覆盖）。
    """
    raw = config.get("tool_filter")
    if isinstance(raw, list) and not {str(name).strip() for name in raw if str(name).strip()}:
        client_type = _normalize_mcp_client_type(config.get("type")) or "stdio"
        return [], {"_mcp_client_type": client_type}
    if _worker is not None:
        tool_defs, params = await _list_request_mcp_server_tools_inner(server_name, config, _worker)
    else:
        tool_defs, params = await _list_request_mcp_server_tools_inner(server_name, config)
    return _apply_tool_filter(tool_defs, config), params


async def _list_request_mcp_server_tools_inner(
    server_name: str,
    config: Mapping[str, Any],
    worker: _PooledMcpWorker | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """发现单个用户连接器的 tool schema（未过滤）。

    config 是 Relay 的启动载荷（无 tool schema），需起一次服务调 list_tools() 收集，
    对齐 _list_office_claw_mcp_tools_uncached。支持 stdio / sse / streamable-http。
    返回 (tool_defs, connect_params)：connect_params 是经 create_mcp_tool 安全层过滤后的
    连接描述，带 ``_mcp_client_type`` 字段供 ``_run_mcp_worker`` 按 transport 分派，
    交给 RequestScopedOfficeClawMcpTool。任意失败返回 ([], {}) 以免单个坏连接器中断注册。
    """

    # 经 create_mcp_tool 安全层（危险参数过滤/stdio 命令校验/SSRF 主机屏蔽），
    # 而非 office-claw 身份 pin（validate_office_claw_mcp_config，专用于 Relay 自带 office-claw）。
    config_with_name = {**dict(config), "name": server_name}
    try:
        server_cfg = create_mcp_tool(json.dumps(config_with_name))
    except ValueError as exc:
        logger.warning(
            "request-scoped MCP connector '%s' rejected by create_mcp_tool: %s",
            server_name,
            exc,
        )
        return [], {}

    client_type = str(getattr(server_cfg, "client_type", "") or "").lower()
    if client_type == "sse" or client_type == "streamable-http":
        try:
            _validate_request_scoped_remote_mcp(server_name, dict(config))
        except ValueError as exc:
            logger.warning(
                "request-scoped MCP connector '%s' rejected by SSRF check: %s",
                server_name,
                exc,
            )
            return [], {}
        if worker is not None:
            return await _list_remote_mcp_connector_tools(server_name, server_cfg, client_type, worker)
        return await _list_remote_mcp_connector_tools(server_name, server_cfg, client_type)

    if client_type != "stdio":
        logger.warning(
            "request-scoped MCP connector '%s' transport '%s' not supported; skipping",
            server_name,
            client_type or "unknown",
        )
        return [], {}

    # stdio：起一次进程，list_tools 后关闭。
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client

    params = dict(getattr(server_cfg, "params", {}) or {})
    if "command" not in params or "args" not in params:
        logger.warning(
            "request-scoped MCP connector '%s' stdio params incomplete: %s",
            server_name,
            params,
        )
        return [], {}

    # 发现阶段超时：连接器下发 timeout_s 时取 max(下发值, 300s)——下发值只放宽不收紧
    # （npx 冷启动首次 initialize/list_tools 可远超 300s；下发值过小则仍以 300s 兜底）。
    _discovery_timeout = _MCP_CONNECTOR_DISCOVERY_TIMEOUT_S
    _timeout_raw = params.get("timeout_s")
    if (
        isinstance(_timeout_raw, (int, float))
        and not isinstance(_timeout_raw, bool)
        and _timeout_raw > _discovery_timeout
    ):
        _discovery_timeout = float(_timeout_raw)

    stack = AsyncExitStack()
    try:
        read, write = await stack.enter_async_context(
            stdio_client(_stdio_server_parameters(params))
        )
        session = await stack.enter_async_context(
            ClientSession(read, write, sampling_callback=None)
        )
        # 防护 connector 启动卡死（用户配置的连接器是任意命令，不像可信的 office-claw）。
        # 同样用 anyio.fail_after 而非 asyncio.wait_for（破坏 stdio cancel-scope 不变量）。
        try:
            with anyio.fail_after(_discovery_timeout):
                await session.initialize()
                response = await session.list_tools()
        except TimeoutError:
            logger.warning(
                "request-scoped MCP connector '%s' discovery timed out after "
                "%.0fs (initialize/list_tools hung)",
                server_name,
                _discovery_timeout,
            )
            return [], {}
        tool_defs = _extract_mcp_tool_defs(response)
        # 标记 transport，供 _run_mcp_worker 分派（默认 None 等价 stdio）。
        params["_mcp_client_type"] = "stdio"
        return tool_defs, params
    except Exception as exc:
        logger.warning(
            "request-scoped MCP connector '%s' tool discovery failed: %s",
            server_name,
            exc,
        )
        return [], {}
    finally:
        await stack.aclose()


def _remote_connector_connect_params(
    server_name: str, server_cfg: Any, client_type: str,
) -> tuple[dict[str, Any], float | None]:
    """由已解析的 server_cfg 组装 remote 连接的 connect_params（无网络 IO）。

    返回 ``(connect_params, connector_timeout)``：connector_timeout 是连接器
    下发的 timeout_s（发现路径据此放宽发现超时，见调用方）。发现路径
    （_list_remote_mcp_connector_tools）与去重成员的离线推导
    （_build_remote_connector_connect_params）共用本函数，保证两侧字段一致。"""
    _connector_params = dict(getattr(server_cfg, "params", {}) or {})
    connect_params: dict[str, Any] = {
        "_mcp_client_type": client_type,
        "server_name": str(getattr(server_cfg, "server_name", "") or server_name),
        "server_id": str(getattr(server_cfg, "server_id", "") or ""),
        "server_path": str(getattr(server_cfg, "server_path", "") or ""),
        "auth_headers": dict(getattr(server_cfg, "auth_headers", {}) or {}),
        "auth_query_params": dict(getattr(server_cfg, "auth_query_params", {}) or {}),
        "params": _connector_params,
    }
    auth = getattr(server_cfg, "auth", None)
    if auth is not None:
        connect_params["auth"] = auth.model_dump(exclude_none=True)
    _connector_timeout = _positive_timeout_s(_connector_params.get("timeout_s"))
    if _connector_timeout is not None:
        connect_params["timeout_s"] = _connector_timeout
    return connect_params, _connector_timeout


def _build_remote_connector_connect_params(
    server_name: str,
    config: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, str]:
    """离线推导 remote 连接器的 connect_params（指纹去重的成员复用）。

    与发现路径共用 create_mcp_tool / SSRF 校验 / 参数组装；返回
    ``(params, "")`` 或 ``(None, 原因)``。仅做配置解析与校验，无网络 IO。"""
    try:
        server_cfg = create_mcp_tool(json.dumps({**dict(config), "name": server_name}))
    except ValueError as exc:
        return None, f"rejected by create_mcp_tool: {exc}"
    client_type = str(getattr(server_cfg, "client_type", "") or "").lower()
    if client_type not in ("sse", "streamable-http"):
        return None, f"transport '{client_type or 'unknown'}' is not a remote connector"
    try:
        _validate_request_scoped_remote_mcp(server_name, dict(config))
    except ValueError as exc:
        return None, f"rejected by SSRF check: {exc}"
    connect_params, _connector_timeout = _remote_connector_connect_params(
        server_name, server_cfg, client_type,
    )
    return connect_params, ""


async def _list_remote_mcp_connector_tools(
    server_name: str,
    server_cfg: Any,
    client_type: str,
    worker: _PooledMcpWorker | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """sse/streamable-http 连接器发现：复用 openjiuwen 的高层 MCP client。

    ``SseClient`` / ``StreamableHttpClient`` 自带 owner-task/cancel-scope/超时/重连，
    且 connect 时经 ``Runner.callback_framework.trigger(TOOL_AUTH)`` 注入 auth_headers
    （由 ``auth_callback`` 的 ``HeaderQueryAuthStrategy`` 转 ``AuthHeaderAndQueryProvider``，
    把 前端 下发的 ``Authorization: Bearer xxx`` 加到请求头）。import 链自动注册 handler。
    """
    client_cls = _remote_mcp_client_cls(client_type)
    if client_cls is None:
        logger.warning(
            "request-scoped MCP connector '%s' transport '%s' has no client class; skipping",
            server_name,
            client_type,
        )
        return [], {}

    # timeout_s 由 create_mcp_tool 透传进 params，提升到顶层供 _run_mcp_worker
    # 按连接器超时调用 call_tool（与 stdio 分支的顶层 params 语义一致）。
    connect_params, _connector_timeout = _remote_connector_connect_params(
        server_name, server_cfg, client_type,
    )

    # 发现阶段超时：连接器下发 timeout_s 时取 max(下发值, 300s)——下发值只放宽不收紧
    # （与 stdio 分支的发现超时语义一致）。
    discovery_timeout = _MCP_CONNECTOR_DISCOVERY_TIMEOUT_S
    timeout_override = _positive_timeout_s(
        _connector_timeout, minimum=discovery_timeout
    )
    if timeout_override is not None:
        discovery_timeout = timeout_override

    async def _discover() -> tuple[list[dict[str, Any]], dict[str, Any]]:
        if worker is not None:
            worker.params_fingerprint = _discovery_fingerprint(connect_params)
            worker.task = asyncio.create_task(_run_mcp_worker(connect_params, worker))
            try:
                tools = await worker.list_tools(discovery_timeout=discovery_timeout)
                return tools, connect_params
            except BaseException:
                worker.task.cancel()
                await asyncio.gather(worker.task, return_exceptions=True)
                raise

        async with AsyncExitStack() as stack:
            session = await _enter_remote_mcp_session(stack, connect_params, client_type)
            async with asyncio.timeout(discovery_timeout):
                tool_defs = await session.list_tools(timeout=discovery_timeout)
        return tool_defs, connect_params

    try:
        # 外层限制包含清理的完整生命周期，不拆分 connect/disconnect 所属任务。
        return await asyncio.wait_for(_discover(), timeout=2 * discovery_timeout + 10.0)
    except asyncio.CancelledError:
        if is_asyncio_outer_cancellation():
            raise
        logger.warning(
            "请求级 MCP 连接器 '%s' (%s) 发现阶段内部取消，跳过当前连接器",
            server_name,
            client_type,
        )
        return [], {}
    except Exception as exc:
        logger.warning(
            "request-scoped MCP connector '%s' (%s) tool discovery failed: %s",
            server_name,
            client_type,
            exc,
        )
        return [], {}


# ---------------------------------------------------------------------------
# Chat 路径连接器发现前置（prep）：把「请求级连接器发现」挪到会话 MCP 生命周期锁之外
# ----------------------------------------------------------------------------
# 背景：register_request_scoped_office_claw_mcp 在扩展的会话 MCP 生命周期锁内
# 串行真实发现全部内联连接器（remote 单个上限 300s/610s），一个绑定 ~100 个
# 连接器的线程实测 ~169s，期间同会话新 chat.send 等锁 5s 即被拒
# （jiuwen_session_busy）。发现本身不触碰适配器共享状态，不需要锁：prep 在
# 进锁之前并行完成发现并暂存结果，锁内只剩缓存命中与安装（毫秒级）。
_MCP_CHAT_DISCOVERY_ENV_PREFIX = "OFFICE_CLAW_MCP_CHAT_DISCOVERY"
_MCP_CHAT_DISCOVERY_FLAG_OFF = frozenset({"0", "false", "no", "off"})
# remote 连接器单任务发现超时：与注册面周期扫描的 30s 同量级再放宽一档，
# 覆盖慢网关握手 + tools/list；超时仅跳过该连接器（unavailable），不阻塞整轮。
_MCP_CHAT_DISCOVERY_REMOTE_TIMEOUT_S = 45.0
# 全局预算只约束 remote 任务；stdio 任务沿用发现函数自身的 300s（npx 冷启动
# 可远超预算，见 _list_request_mcp_server_tools_inner 的注释）。
_MCP_CHAT_DISCOVERY_BUDGET_S = 90.0
_MCP_CHAT_DISCOVERY_CONCURRENCY = 6
# 指纹剔除的字段：name 由调用点注入、timeout_s 只影响超时，均不影响 tool schema。
_MCP_CHAT_DISCOVERY_FINGERPRINT_VOLATILE_KEYS = frozenset({"name", "timeout_s"})


def chat_discovery_prep_enabled() -> bool:
    raw = str(os.environ.get("OFFICE_CLAW_MCP_CHAT_PREPARE", "") or "").strip().lower()
    return raw not in _MCP_CHAT_DISCOVERY_FLAG_OFF


def _chat_discovery_env_number(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = str(os.environ.get(f"{_MCP_CHAT_DISCOVERY_ENV_PREFIX}_{name}", "") or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    # 仅拒绝非法值（负数/低于下限）：静默回退默认值会让小数值配置失效且难排查。
    return value if value > minimum else default


def chat_discovery_settings() -> dict[str, float | int | bool]:
    """读取 chat 发现 prep 参数（实时读 env，便于运行期调整与测试注入）。

    下限一律为正数（0 视为非法回退默认），允许小数秒（快网关/测试场景）。
    """
    remote_timeout_s = _chat_discovery_env_number(
        "REMOTE_TIMEOUT_S", _MCP_CHAT_DISCOVERY_REMOTE_TIMEOUT_S,
    )
    budget_s = _chat_discovery_env_number("BUDGET_S", _MCP_CHAT_DISCOVERY_BUDGET_S)
    concurrency = int(min(
        max(_chat_discovery_env_number(
            "CONCURRENCY", _MCP_CHAT_DISCOVERY_CONCURRENCY, minimum=1.0,
        ), 1.0),
        12.0,
    ))
    dedup = (
        str(os.environ.get(f"{_MCP_CHAT_DISCOVERY_ENV_PREFIX}_DEDUP", "") or "").strip().lower()
        not in _MCP_CHAT_DISCOVERY_FLAG_OFF
    )
    return {
        "remote_timeout_s": remote_timeout_s,
        "budget_s": budget_s,
        "concurrency": concurrency,
        "dedup": dedup,
    }


def chat_connector_discovery_fingerprint(config: Mapping[str, Any]) -> str:
    """指纹去重：同指纹连接器只发现一次（tool schema 复用，params 各自推导）。

    指纹包含凭据/auth（tools/list 结果可能随身份不同），剔除 name 与
    timeout_s 两个不影响 schema 的字段；tool_filter 保留在指纹里，保证成员
    与代表的过滤结果一致。解析失败返回 ""，调用方不参与去重。
    """
    payload = {
        str(key): value
        for key, value in dict(config).items()
        if str(key) not in _MCP_CHAT_DISCOVERY_FINGERPRINT_VOLATILE_KEYS
    }
    try:
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return ""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


CHAT_DISCOVERY_STATUS_OK = "ok"
CHAT_DISCOVERY_STATUS_TIMEOUT = "timeout"
CHAT_DISCOVERY_STATUS_FAILED = "failed"
CHAT_DISCOVERY_STATUS_INTERRUPTED = "interrupted"


# prep 阶段单个内联连接器的发现结果：
# ok → tool_defs/params 即 ``list_request_mcp_server_tools`` 的返回（已按该连接器
# 自身 tool_filter 裁剪）；timeout/failed 语义与既有 unavailable_connectors 一致
# （本轮跳过该连接器，目录工具按既有注解告知模型）；interrupted 表示发现被
# chat.interrupt 取消（用户停止/新消息抢占），调用方应终止本轮。
@dataclass
class ChatConnectorDiscoveryOutcome:
    status: str = CHAT_DISCOVERY_STATUS_FAILED
    tool_defs: list[dict[str, Any]] = dataclass_field(default_factory=list)
    params: dict[str, Any] = dataclass_field(default_factory=dict)
    error: str = ""


async def drain_request_mcp_connector_discovery(
    request: Any,
    server_configs: Mapping[str, Mapping[str, Any]],
    *,
    register_tasks: Callable[[Iterable[asyncio.Task]], None] | None = None,
    unregister_tasks: Callable[[Iterable[asyncio.Task]], None] | None = None,
) -> dict[str, ChatConnectorDiscoveryOutcome]:
    """并行完成内联连接器发现（chat prep，锁外）。

    - remote 连接器按指纹分组共享一次发现；成员离线推导各自 connect_params
      （_build_remote_connector_connect_params），tool schema 复用代表结果；
    - 复用 prefetch scope 已启动的任务（不重复建连），其余现场建任务；
    - 并行度/单任务超时/总预算见 chat_discovery_settings；预算到点取消未完成
      的 remote 任务（记 timeout）；stdio 外层兜底为
      2*max(300, 下发 timeout_s)+10，内层 anyio 超时先触发（保留 cancel-scope
      不变量，见 _list_request_mcp_server_tools_inner 注释）；
    - 任务经 register_tasks 挂到调用方的会话中断注册表，chat.interrupt 可取消；
    - 不向调用方抛业务异常：失败折算为对应 status 的 outcome。仅当调用协程
      自身被取消时向上传播 CancelledError（走既有清理路径）。
    """
    ensure_mcp_transport_patches()
    settings = chat_discovery_settings()
    configs = {
        str(name): dict(config or {})
        for name, config in (server_configs or {}).items()
        if str(name or "").strip()
    }
    outcomes: dict[str, ChatConnectorDiscoveryOutcome] = {}
    if not configs:
        return outcomes

    scope = _request_discovery.get()
    reuse_tasks: dict[str, asyncio.Task] = {}
    if scope is not None and getattr(scope, "request_id", "") == request.request_id:
        for name, config in configs.items():
            entry = scope.pending.get((scope.request_id, name))
            if entry is None or entry.consumed or entry.task.done():
                continue
            if entry.config != config:
                # 配置在预取快照之后被改写（如请求钩子后注入/更新连接器）：
                # 过期发现结果不可复用，现场按新配置重新发现（与锁内
                # take_request_mcp_discovery 的守卫对齐）。
                continue
            reuse_tasks[name] = entry.task

    semaphore = asyncio.Semaphore(max(1, int(settings["concurrency"])))

    async def _discover(name: str, config: Mapping[str, Any]) -> ChatConnectorDiscoveryOutcome:
        client_type = _normalize_mcp_client_type(config.get("type"))
        if client_type == "stdio":
            # 外层兜底取 2*max(300, 下发 timeout_s)+10：内层 anyio.fail_after 先触发，
            # 保留 stdio cancel-scope 不变量（见 _list_request_mcp_server_tools_inner
            # 的注释——asyncio 层取消会打进 anyio cancel scope），同时兜住进程
            # spawn 阶段的挂起；连接器下发的 timeout_s 语义为「只放宽不收紧」。
            declared = config.get("timeout_s")
            declared_s = (
                float(declared)
                if isinstance(declared, (int, float)) and not isinstance(declared, bool)
                and declared > 0
                else 0.0
            )
            timeout_s = 2.0 * max(_MCP_CONNECTOR_DISCOVERY_TIMEOUT_S, declared_s) + 10.0
        else:
            timeout_s = settings["remote_timeout_s"]
        async with semaphore:
            try:
                tool_defs, params = await asyncio.wait_for(
                    list_request_mcp_server_tools(name, config), timeout=timeout_s,
                )
            except TimeoutError:
                return ChatConnectorDiscoveryOutcome(
                    CHAT_DISCOVERY_STATUS_TIMEOUT,
                    error=f"discovery timed out after {timeout_s:.0f}s",
                )
            except Exception as exc:  # noqa: BLE001 - 单连接器失败折算为本轮 unavailable
                return ChatConnectorDiscoveryOutcome(
                    CHAT_DISCOVERY_STATUS_FAILED,
                    error=f"{type(exc).__name__}: {exc}",
                )
        return ChatConnectorDiscoveryOutcome(
            CHAT_DISCOVERY_STATUS_OK,
            tool_defs=list(tool_defs or []),
            params=dict(params or {}),
        )

    tasks: dict[str, asyncio.Task] = dict(reuse_tasks)
    representative_by_name: dict[str, str] = {}
    if settings["dedup"]:
        groups: dict[str, list[str]] = {}
        for name, config in configs.items():
            # stdio 不参与共享：各自保留独立冷启动语义与超时；且离线 params
            # 推导仅实现了 remote 分支。
            if _normalize_mcp_client_type(config.get("type")) == "stdio":
                continue
            if name in reuse_tasks:
                continue  # prefetch 任务已是独立发现，不再并组
            fingerprint = chat_connector_discovery_fingerprint(config)
            if fingerprint:
                groups.setdefault(fingerprint, []).append(name)
        for members in groups.values():
            for member in members[1:]:
                representative_by_name[member] = members[0]
    for name, config in configs.items():
        if name in tasks or name in representative_by_name:
            continue
        tasks[name] = asyncio.get_running_loop().create_task(
            _discover(name, config),
            name=f"mcp-chat-discovery:{name}",
        )
    if register_tasks is not None and tasks:
        register_tasks(tasks.values())
    budget_cancelled: set[asyncio.Task] = set()
    try:
        remote_futures = [
            task
            for name, task in tasks.items()
            if _normalize_mcp_client_type(configs[name].get("type")) != "stdio"
        ]
        if settings["budget_s"] > 0 and remote_futures:
            _done, pending = await asyncio.wait(set(remote_futures), timeout=settings["budget_s"])
            for future in pending:
                budget_cancelled.add(future)
                future.cancel()
        for name, task in tasks.items():
            try:
                result = await task
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise  # 调用协程自身被取消：向上传播，走既有清理路径
                outcome = ChatConnectorDiscoveryOutcome(
                    CHAT_DISCOVERY_STATUS_TIMEOUT if task in budget_cancelled
                    else CHAT_DISCOVERY_STATUS_INTERRUPTED,
                    error="discovery cancelled",
                )
            except Exception as exc:  # noqa: BLE001 - 防御：发现协程不应外泄业务异常
                outcome = ChatConnectorDiscoveryOutcome(
                    CHAT_DISCOVERY_STATUS_FAILED, error=f"{type(exc).__name__}: {exc}",
                )
            else:
                if isinstance(result, ChatConnectorDiscoveryOutcome):
                    outcome = result
                else:
                    # prefetch 任务（start_request_mcp_discovery 创建）成功返回
                    # (tool_defs, params) 二元组：归一化为 outcome，保证与自建
                    # 任务及 stash 消费契约一致（检视 CR-001）。
                    try:
                        tool_defs, params = result
                        outcome = ChatConnectorDiscoveryOutcome(
                            CHAT_DISCOVERY_STATUS_OK,
                            tool_defs=list(tool_defs or []),
                            params=dict(params or {}),
                        )
                    except Exception as exc:  # noqa: BLE001 - 归一化失败按 FAILED 降级
                        outcome = ChatConnectorDiscoveryOutcome(
                            CHAT_DISCOVERY_STATUS_FAILED, error=f"{type(exc).__name__}: {exc}",
                        )
            outcomes[name] = outcome
    finally:
        # 兜底回收：异常/取消路径上取消并等待所有未完成任务，避免孤儿任务继续
        # 占用连接或脱管于会话中断注册表（检视意见）。
        stragglers = [task for task in tasks.values() if not task.done()]
        for task in stragglers:
            task.cancel()
        if stragglers:
            await asyncio.gather(*stragglers, return_exceptions=True)
        if unregister_tasks is not None and tasks:
            unregister_tasks(tasks.values())

    # 去重成员复用代表结果：tool schema 原样共享（指纹含 tool_filter，过滤
    # 结果一致），params 离线按各自配置推导（凭证不共用）。
    for name, representative in representative_by_name.items():
        rep_outcome = outcomes.get(representative)
        if rep_outcome is None or rep_outcome.status != CHAT_DISCOVERY_STATUS_OK:
            status = rep_outcome.status if rep_outcome is not None else CHAT_DISCOVERY_STATUS_FAILED
            error = rep_outcome.error if rep_outcome is not None else "representative outcome missing"
            outcomes[name] = ChatConnectorDiscoveryOutcome(status, error=error)
            continue
        params, error = _build_remote_connector_connect_params(name, configs[name])
        if params is None:
            outcomes[name] = ChatConnectorDiscoveryOutcome(CHAT_DISCOVERY_STATUS_FAILED, error=error)
            continue
        outcomes[name] = ChatConnectorDiscoveryOutcome(
            CHAT_DISCOVERY_STATUS_OK,
            tool_defs=list(rep_outcome.tool_defs),
            params=params,
        )

    # prefetch 任务发现成功后标记 consumed：worker 仍可在首次 invoke 时转移
    # 复用（_take_discovery_worker 要求 consumed=True），未转移的由请求收尾
    # close_request_mcp_discovery 统一关闭。
    if scope is not None and getattr(scope, "request_id", "") == request.request_id:
        for name, task in reuse_tasks.items():
            outcome = outcomes.get(name)
            if outcome is None or outcome.status != CHAT_DISCOVERY_STATUS_OK:
                continue
            entry = scope.pending.get((scope.request_id, name))
            if entry is not None:
                entry.consumed = True
    return outcomes


def _remote_mcp_client_cls(client_type: str) -> Any | None:
    """返回 sse/streamable-http 对应的高层 MCP client 类（openjiuwen 提供）。"""
    try:
        if client_type == "sse":
            from openjiuwen.core.foundation.tool.mcp.client.sse_client import SseClient

            return SseClient
        if client_type == "streamable-http":
            from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import (
                StreamableHttpClient,
            )

            return StreamableHttpClient
    except ImportError as exc:
        logger.warning(
            "remote MCP client class for transport '%s' import failed: %s",
            client_type,
            exc,
        )
    return None


def _extract_mcp_tool_defs(response: Any) -> list[dict[str, Any]]:
    """从 mcp ClientSession.list_tools() 的响应里抽 tool schema（stdio 发现复用）。"""
    tools = getattr(response, "tools", None) or []
    return [
        {
            "name": getattr(tool, "name", "") or "",
            "description": getattr(tool, "description", "") or "",
            "input_params": getattr(tool, "inputSchema", {}) or {},
        }
        for tool in tools
    ]


async def _discover_and_cache_office_claw_mcp_schema(
    params: Mapping[str, Any],
    cache_key: str,
    loop_key: tuple[int, int, str],
    generation: int,
) -> list[dict[str, Any]]:
    """Producer: run one discovery, write the cache, then clean up in-flight.

    The cache write and the in-flight removal are bound to THIS task's own
    completion (its ``finally``), never to whichever waiter happened to start
    it. A cancelled waiter cannot abort the shared discovery or orphan its
    result, because ``asyncio.shield`` keeps this task alive regardless of
    waiter cancellation; this task owns both the write-back and the cleanup.
    """
    started_at = time.monotonic()
    try:
        tools = await _list_office_claw_mcp_tools_uncached(params)
        frozen = copy.deepcopy(tools)
        with _office_claw_mcp_schema_cache_lock:
            if generation == _office_claw_mcp_schema_generation:
                if (
                    len(_office_claw_mcp_schema_cache)
                    >= _OFFICE_CLAW_MCP_SCHEMA_CACHE_MAX_ENTRIES
                ):
                    _office_claw_mcp_schema_cache.clear()
                _office_claw_mcp_schema_cache[cache_key] = frozen
        logger.info(
            "OfficeClaw MCP schema cache filled: key=%s tools=%s duration_ms=%.1f",
            cache_key[:12],
            len(frozen),
            (time.monotonic() - started_at) * 1000,
        )
        return frozen
    finally:
        current = asyncio.current_task()
        with _office_claw_mcp_schema_cache_lock:
            if _office_claw_mcp_schema_inflight.get(loop_key) is current:
                _office_claw_mcp_schema_inflight.pop(loop_key, None)


async def list_office_claw_mcp_tools(
    params: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Return immutable OfficeClaw tool schemas, coalescing identical discovery.

    The tool list / name / description / JSON Schema is static while the MCP
    bundle file is unchanged; only callback tokens, credentials and call
    results are per-request. When ``JIUWENSWARM_MCP_SCHEMA_CACHE`` is enabled
    (Relay default), the first discovery fills a process-local cache keyed by
    the command/args/cwd/excluded-tools and the bundle build fingerprint
    (size + mtime_ns); subsequent identical discoveries return a deep copy so
    callers cannot mutate the frozen schema. Concurrent discoveries for the
    same event loop + generation + key are coalesced into one in-flight
    producer task; waiters are pure consumers wrapped in ``asyncio.shield``,
    so a cancelled waiter cannot abort the shared discovery or evict it from
    the in-flight table. Freshness is decided by the key itself (it embeds
    the bundle tree fingerprint), not by any external invalidation signal;
    orphaned entries are bounded by an entry-count cap, and configs with no
    local bundle files (remote-style) are never cached. Setting the env var to
    ``0/false/no/off`` falls back to the uncached path.
    """

    if not _office_claw_mcp_schema_cache_enabled():
        return await _list_office_claw_mcp_tools_uncached(params)

    cache_key = _office_claw_mcp_schema_cache_key(params)
    if cache_key is None:
        # No local bundle files (remote-style config) or an oversized bundle
        # tree: the key could never rotate on a change, so bypass the cache.
        return await _list_office_claw_mcp_tools_uncached(params)
    with _office_claw_mcp_schema_cache_lock:
        generation = _office_claw_mcp_schema_generation
        loop_key = (id(asyncio.get_running_loop()), generation, cache_key)
        cached = _office_claw_mcp_schema_cache.get(cache_key)
        if cached is not None:
            logger.debug("OfficeClaw MCP schema cache hit: key=%s", cache_key[:12])
            return copy.deepcopy(cached)
        task = _office_claw_mcp_schema_inflight.get(loop_key)
        if task is None:
            task = asyncio.create_task(
                _discover_and_cache_office_claw_mcp_schema(
                    params, cache_key, loop_key, generation
                ),
                name=f"office-claw-mcp-schema-{cache_key[:12]}",
            )
            _office_claw_mcp_schema_inflight[loop_key] = task

    # Pure consumer: a cancelled waiter must not affect the shared producer
    # task. The producer owns the cache write and its own in-flight cleanup.
    tools = await asyncio.shield(task)
    return copy.deepcopy(tools)


_LIST_CONNECTORS_TOOL = "office_claw_list_connectors"
_GET_CONNECTOR_TOOLS_TOOL = "office_claw_get_connector_tools"
_CONNECTOR_CATALOG_TOOL_NAMES = frozenset({_LIST_CONNECTORS_TOOL, _GET_CONNECTOR_TOOLS_TOOL})
CONNECTOR_DISCOVERY_FAILED = "工具发现失败（连接器进程未能启动或连接被关闭）"
CONNECTOR_NO_TOOLS = "未提供任何可用工具（工具可能已全部停用）"
CONNECTOR_NOT_IN_TEMPLATE = "不在管理端下发的 MCP 模板中，本轮不加载"
CONNECTOR_TEMPLATE_MISMATCH = "与 MCP 模板的名称、传输类型或地址不一致，本轮不加载"
CONNECTOR_RUNTIME_PARAMS_INVALID = "本轮调用凭证缺失或不合法"
CONNECTOR_DISCOVERY_TIMEOUT = "工具发现超时（本轮已跳过该连接器）"


def annotate_connector_catalog_result(
    tool_name: str,
    arguments: Mapping[str, Any],
    text: str | None,
    unavailable: Mapping[str, str],
    *,
    is_error: bool = False,
) -> str | None:
    if tool_name not in _CONNECTOR_CATALOG_TOOL_NAMES or not unavailable:
        return text
    queried = ""
    if tool_name == _GET_CONNECTOR_TOOLS_TOOL:
        queried = str(arguments.get("connectorName") or "").strip().casefold()
    # 查询参数名由宿主 MCP 服务定义；取不到查询名时按列出连接器全量标注，避免参数名变化后静默失效
    if queried:
        hits = {name: reason for name, reason in unavailable.items() if name.casefold() == queried}
    else:
        hits = dict(unavailable)
    if not hits:
        return text
    lines = "\n".join(f"- {name}：{reason}" for name, reason in sorted(hits.items()))
    # 宿主返回的错误文本原样保留，但不能称作"目录记录"
    preface = "以上为连接器目录记录，不代表本轮可调用。" if text and not is_error else ""
    note = (
        f"[本次请求的连接器实际加载结果] {preface}"
        "以下连接器本次请求没有加载任何工具，目录中列出的它们的工具在本轮均不可调用：\n"
        f"{lines}\n"
        f"不要再重复调用 {_LIST_CONNECTORS_TOOL} / {_GET_CONNECTOR_TOOLS_TOOL} 重试；"
        "请直接告知用户该连接器当前不可用（可稍后重试，或在连接器页面重新连接、检查网络与代理），"
        "并继续完成不依赖它的部分。"
    )
    return f"{text}\n\n{note}" if text else note


class RequestScopedOfficeClawMcpTool(Tool):
    """Invoke one OfficeClaw tool through a long-lived request-scoped process.

    A stdio MCP process (and the browser it drives, for chrome-devtools-mcp)
    is spawned once per ``(request_id, server_name)`` on first invoke and kept
    alive for the rest of the request so a stateful browser session does not
    flash-open/close on every tool call. The process is torn down by
    ``release_request_scoped_mcp_sessions`` during request cleanup.
    """

    def __init__(
        self,
        card: ToolCard,
        params: Mapping[str, Any],
        request_id: str = "",
        server_name: str = "",
        *,
        use_global_pool: bool = False,
        remote_tool_name: str = "",
        runtime_params: Mapping[str, str] | None = None,
        runtime_via: str = "",
        runtime_group: str = "",
        request_owned_worker: bool = False,
        catalog_host: bool = False,
        session_id: str = "",
    ) -> None:
        super().__init__(card)
        # Deep-copy env so concurrent registrations cannot mutate each other's
        # OFFICE_CLAW_INVOCATION_ID via a shared nested dict reference.
        copied = dict(params)
        env = copied.get("env")
        if isinstance(env, Mapping):
            copied["env"] = dict(env)
        self._params = copied
        self._request_id = str(request_id or "")
        # 只用于 before_mcp_http 的请求归属，不参与连接身份。
        self._session_id = str(session_id or "")
        self._server_name = str(server_name or "")
        self._use_global_pool = bool(use_global_pool)
        # 常驻 supervisor 只继承首轮上下文。工具携带本轮弱引用，所有权仍由请求管理。
        scope = _request_discovery.get()
        key = (self._request_id, self._server_name)
        self._discovery = weakref.ref(scope) if scope and key in scope.pending else None
        self._unavailable_connectors: dict[str, str] = {}
        # 对外可改名（避免遮蔽内置工具），但远程 MCP 服务器只认原始工具名。
        self._remote_tool_name = str(remote_tool_name or getattr(card, "name", "") or "")
        # 本轮执行时参数只绑定在工具对象上，随请求注销；不进注册表、不落盘、不记日志。
        self._runtime_params = dict(runtime_params or {})
        self._runtime_via = str(runtime_via or "")
        self._runtime_group = str(runtime_group or "")
        self._request_owned_worker = bool(request_owned_worker)
        self._catalog_host = bool(catalog_host)

    @property
    def server_name(self) -> str:
        """只读暴露工具所属来源，不改变请求级连接身份。"""
        return self._server_name

    @property
    def catalog_host(self) -> bool:
        """是否承载连接器目录查询（系统条目），目录结果要按本轮装载情况注解。"""
        return self._catalog_host

    @property
    def request_owned_worker(self) -> str:
        """随请求关闭的连接在全局池里的键后缀；不是这类连接时为空。"""
        return self._runtime_group if self._request_owned_worker else ""

    def set_unavailable_connectors(self, unavailable: Mapping[str, str]) -> None:
        self._unavailable_connectors = dict(unavailable)

    async def _acquire_mcp_session(self, *, force_rebuild: bool = False):
        if self._use_global_pool:
            from jiuwenswarm.common.mcp_server_registry import get_mcp_server_registry

            if self._runtime_via in ("header", "env"):
                return await get_mcp_server_registry().acquire_worker(
                    self._server_name, force_rebuild=force_rebuild, via=self._runtime_via,
                    values=self._runtime_params, variant=self._runtime_group,
                )
            return await get_mcp_server_registry().acquire_worker(
                self._server_name, force_rebuild=force_rebuild
            )
        return await acquire_request_scoped_mcp_session(
            self._request_id,
            self._server_name,
            self._params,
            force_rebuild=force_rebuild,
            _discovery=self._discovery() if self._discovery else None,
        )

    async def _call_through_group_pool(self, remote_name: str, arguments: dict[str, Any]) -> Any:
        """meta 方式：进程跨请求共享，本轮参数随每次调用的 _meta 下发。"""
        from jiuwenswarm.common.mcp_server_registry import get_mcp_server_registry

        registry = get_mcp_server_registry()
        worker = await registry.acquire_group_worker(self._server_name, self._runtime_group)
        try:
            return await worker.call_tool(
                remote_name, arguments, meta=self._runtime_params, reserved=True
            )
        except Exception:  # noqa: BLE001
            # 与非分组路径一致：换掉出错的 worker 重试一次。
            worker = await registry.acquire_group_worker(
                self._server_name, self._runtime_group, replace=worker
            )
            return await worker.call_tool(
                remote_name, arguments, meta=self._runtime_params, reserved=True
            )

    async def stream(self, inputs: Any, **kwargs: Any):
        raise build_error(StatusCode.TOOL_STREAM_NOT_SUPPORTED, card=self._card)

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict[str, Any]:
        tool_id = str(getattr(self._card, "id", "") or "")
        if get_active_office_claw_mcp_tool_ids() is None and is_request_scoped_mcp_tool_id(
            tool_id
        ):
            live = self._resolve_unbound_office_claw_allowlist(tool_id, kwargs)
            if live is not None:
                with bind_active_office_claw_mcp_tools(live):
                    return await self._invoke_with_active_binding(inputs, **kwargs)
        return await self._invoke_with_active_binding(inputs, **kwargs)

    def _resolve_unbound_office_claw_allowlist(
        self,
        tool_id: str,
        kwargs: Mapping[str, Any],
    ) -> frozenset[str] | None:
        """Re-bind only when the caller or live registry proves ownership."""

        expected_raw = kwargs.get(OFFICE_CLAW_EXPECTED_TOOL_IDS_KWARG)
        if expected_raw is not None:
            expected = frozenset(
                str(item).strip() for item in expected_raw if str(item).strip()
            )
            return expected if tool_id in expected else None

        live = get_live_office_claw_allowlist_for_tool_instance(self)
        if live is not None and tool_id in live:
            return live

        tool_name = str(getattr(self._card, "name", "") or "")
        if is_office_claw_tool_name_live_concurrent(tool_name):
            return None

        live_by_id = get_live_office_claw_allowlist_for_tool_id(tool_id)
        if live_by_id is not None and tool_id in live_by_id:
            return live_by_id
        return None

    async def _invoke_with_active_binding(
        self, inputs: Any, **kwargs: Any
    ) -> dict[str, Any]:
        from mcp import ClientSession
        from mcp.client.stdio import stdio_client

        tool_id = str(getattr(self._card, "id", "") or "")
        try:
            ensure_request_scoped_mcp_tool_allowed(tool_id)
            ensure_office_claw_tool_invocation_matches_active(self)
        except RuntimeError as exc:
            raise build_error(
                StatusCode.TOOL_MCP_EXECUTION_ERROR,
                cause=exc,
                reason=str(exc),
                method="invoke",
                card=self._card,
            ) from exc

        arguments = inputs if isinstance(inputs, dict) else {}
        remote_name = self._remote_tool_name or self._card.name
        # before_mcp_http 需要知道这次调用属于哪个请求。ContextVar 不会跨 task
        # 自动传播，所以在调用任务里绑定、由 worker 在自己的 owner task 里转绑；
        # 传输层的 call_tool 签名保持不变（测试替身与 SDK 适配器都不受影响）。
        scope_token = set_mcp_request_scope((self._request_id, self._session_id))
        try:
            if self._use_global_pool and self._runtime_via == "meta":
                result = await self._call_through_group_pool(remote_name, arguments)
            else:
                session = await self._acquire_mcp_session()
                try:
                    result = await session.call_tool(remote_name, arguments=arguments)
                except Exception:
                    # 池化进程可能在请求中途死掉（崩溃/stdin 关闭）：丢弃重建一次再重试。
                    session = await self._acquire_mcp_session(force_rebuild=True)
                    result = await session.call_tool(remote_name, arguments=arguments)
            result_content = _extract_mcp_result_text(result)
            is_error = getattr(result, "isError", False) is True
            text = annotate_connector_catalog_result(
                remote_name, arguments, result_content,
                self._unavailable_connectors, is_error=is_error,
            )
            if is_error:
                # T1 统一 schema：框架 extract_mcp_tool_result_content 只取文本
                # 丢弃 isError，此处在上游包装层补齐失败标记（保留 result 键兼容）。
                # 失败文本使用上游注解后的 text，保留 connector catalog 提示。
                failure_text = (
                    text
                    if isinstance(text, str) and text.strip()
                    else "MCP tool reported failure without content"
                )
                return {
                    "status": "error",
                    "success": False,
                    "error_code": "mcp_tool_error",
                    "error_message": failure_text,
                    "error": failure_text,
                    "result": text,
                }
            return {"result": text}
        except Exception as exc:
            raise build_error(
                StatusCode.TOOL_MCP_EXECUTION_ERROR,
                cause=exc,
                reason=str(exc),
                method="invoke",
                card=self._card,
            ) from exc
        finally:
            reset_mcp_request_scope(scope_token)


def create_request_scoped_mcp_tool(
    request_id: str,
    session_id: str,
    server_name: str,
    tool_def: Mapping[str, Any],
    params: Mapping[str, Any],
    *,
    staged_name: str = "",
    use_global_pool: bool = False,
    strict: bool = False,
    runtime_params: Mapping[str, str] | None = None,
    runtime_delivery: tuple[str, str, bool] = ("", "", False),
    catalog_host: bool = False,
) -> RequestScopedOfficeClawMcpTool:
    """按一条工具定义构造本轮工具对象；对话装载与扩展的按需装载共用，保证标识与行为一致。"""

    name = str(tool_def.get("name") or "").strip()
    scope = hashlib.sha256(f"{session_id}:{request_id}".encode()).hexdigest()[:20]
    prefix = MCP_REGISTRY_REQUEST_TOOL_ID_PREFIX if use_global_pool else OFFICE_CLAW_REQUEST_TOOL_ID_PREFIX
    card = ToolCard(
        id=f"{prefix}{scope}.{server_name}.{staged_name or name}",
        name=staged_name or name,
        description=str(tool_def.get("description") or ""),
        input_params=tool_def.get("input_params") or {},
    )
    if not strict:
        timeout = _positive_timeout_s(params.get("timeout_s"))
        if timeout is not None:
            card.properties["resilience"] = {"timeout_s": timeout}
    return RequestScopedOfficeClawMcpTool(
        card, params, request_id, server_name, use_global_pool=use_global_pool,
        remote_tool_name=name, runtime_params=runtime_params,
        runtime_via=runtime_delivery[0], runtime_group=runtime_delivery[1],
        request_owned_worker=runtime_delivery[2], catalog_host=catalog_host,
        session_id=session_id,
    )


__all__ = [
    "CONNECTOR_DISCOVERY_FAILED",
    "CONNECTOR_NO_TOOLS",
    "CONNECTOR_NOT_IN_TEMPLATE",
    "CONNECTOR_TEMPLATE_MISMATCH",
    "CONNECTOR_RUNTIME_PARAMS_INVALID",
    "OFFICE_CLAW_EXPECTED_TOOL_IDS_KWARG",
    "OFFICE_CLAW_REQUEST_TOOL_ID_PREFIX",
    "MCP_REGISTRY_REQUEST_TOOL_ID_PREFIX",
    "REQUEST_SCOPED_MCP_TOOL_ID_PREFIXES",
    "OfficeClawMcpRegistration",
    "RequestScopedOfficeClawMcpTool",
    "acquire_request_scoped_mcp_session",
    "annotate_connector_catalog_result",
    "bind_active_office_claw_mcp_tools",
    "bind_office_claw_from_agent",
    "clear_agent_office_claw_tool_ids",
    "set_agent_office_claw_tool_ids",
    "build_enabled_mcp_server_configs",
    "build_mcp_server_config",
    "decide_mcp_verify_ssl",
    "create_mcp_tool",
    "create_request_scoped_mcp_tool",
    "ensure_office_claw_tool_invocation_matches_active",
    "ensure_request_scoped_mcp_tool_allowed",
    "ensure_request_scoped_office_claw_tool_allowed",
    "is_request_scoped_mcp_tool_id",
    "extract_enabled_mcp_server_entries",
    "extract_office_claw_mcp",
    "extract_request_mcp_servers",
    "filter_request_mcp_servers_by_template",
    "get_active_office_claw_mcp_tool_ids",
    "get_live_office_claw_allowlist_for_tool_id",
    "get_live_office_claw_allowlist_for_tool_instance",
    "get_request_scoped_mcp_registration",
    "office_claw_thread_id_from_tools",
    "invalidate_office_claw_mcp_schema_cache",
    "is_office_claw_tool_name_live_concurrent",
    "list_office_claw_mcp_tools",
    "list_request_mcp_server_tools",
    "office_claw_tool_identity_value",
    "preflight_mcp_server_reachable",
    "publish_live_office_claw_allowlist",
    "publish_request_scoped_mcp_registration",
    "register_live_office_claw_tool_instance",
    "release_request_scoped_mcp_sessions",
    "close_request_mcp_discovery",
    "replace_request_scoped_mcp_registration",
    "shutdown_pooled_mcp_worker",
    "resolve_active_office_claw_invocation_id",
    "resolve_active_office_claw_tool_id",
    "resolve_mcp_verify_ssl",
    "revoke_live_office_claw_allowlist",
    "revoke_request_scoped_mcp_registration",
    "unregister_live_office_claw_tool_instance",
    "validate_office_claw_mcp_config",
    "_is_blocked_host",
    "_loopback_mcp_allowed",
    "_normalize_mcp_client_type",
    "_normalize_stdio_command_kind",
    "_optional_auth_dict",
    "_pick_mcp_url",
    "_check_dangerous_args",
    "_validate_request_scoped_remote_mcp",
]
