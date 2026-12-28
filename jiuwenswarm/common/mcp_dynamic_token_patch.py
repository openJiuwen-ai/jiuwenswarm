"""Forward per-request user authorization to opted-in enterprise MCP servers.

The SDK sends JSON-RPC messages in background tasks, so the sending task
records its user header by request ID (FIFO for notifications). Each SDK
connection owns its queue. Team connections additionally require a matching
managed gateway in the currently admitted turn. The legacy dynamic_token_url
is a configuration marker only. No request is sent to that URL.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import threading
import weakref
from collections import deque
from dataclasses import dataclass, field
from functools import wraps
from typing import Any, AsyncGenerator

import httpx
from openjiuwen.core.foundation.tool.auth.auth import ToolAuthResult

from jiuwenswarm.common.team_mcp_auth import (
    TeamGateway, current_team_mcp_turn, team_mcp_turn_source, team_mcp_worker,
)

# jiuwenswarm logging 体系（→ agent_server.log），与 mcp_tool_list_refresh_patch 一致；
# 不用 openjiuwen.core.common.logging（其输出走 openjiuwen 自己的 sink/server.log）。
logger = logging.getLogger(__name__)

_PATCHED = False
# apply() 时保存的原 HeaderQueryAuthStrategy 引用（fallback / 测试恢复用）。
_ORIGINAL_STRATEGY: Any = None
# Keep registrations reference counted for adapters sharing a gateway.
_DYNAMIC_SERVERS: dict[str, dict[str, Any]] = {}
_REGISTRY_LOCK = threading.Lock()
# 强引用集：asyncio 对 task 只持弱引用，无人引用的后台任务可能被 GC 掉导致
# aclose 永不执行——仿 mcp_config._retire_tasks 的自持模式。
_BACKGROUND_TASKS: set[asyncio.Task] = set()
#: 每轮用户令牌的请求级 ext 字段名：网关企业模式把浏览器请求的同名头放进
#: ``metadata['ext']``（web_http_dispatch._build_http_ext），随 E2A 到
#: AgentServer，入口 ``lift_from_metadata`` 抬升到 ContextVar（agent_ws_server
#: dispatch_parsed_request），此处按请求现读。
USER_TOKEN_EXT_KEY = "X-User-Token"
#: 用户令牌值长度上限（httpx 头约束 + ext JSON 4KiB 载体上限之内）。
_MAX_USER_TOKEN_LEN = 4096

# ---------------------------------------------------------------------------
# SDK / 会话私有槽位与幂等标记名（G.CLS.11：类外不得以 ``obj._xxx`` 字面量
# 访问受保护成员——monkeypatch 接缝一律经常量 + setattr/getattr 访问）。
# ---------------------------------------------------------------------------
#: 会话写流槽位（``ClientSession`` 实例属性，登记代理替换目标）。
_SESSION_WRITE_STREAM_ATTR = "_write_stream"
#: 幂等标记：会话已装登记代理 / SDK 方法已包装（挂在实例与方法上）。
_TURN_TOKEN_TAGGED_ATTR = "_jw_turn_token_tagged"
#: 幂等标记：``SseClient._submit`` 已包上按命令捕获令牌的作用域。
_TOKEN_SCOPED_ATTR = "_jw_token_scoped"
#: ``SseClient`` / ``StreamableHttpClient`` 命令提交私有方法（owner task 入口）。
_SDK_SUBMIT_ATTR = "_submit"
#: ``SseClient`` 建连私有方法（connect/reconnect 实际执行体）。
_SDK_SSE_DO_CONNECT_ATTR = "_do_connect"


@dataclass(frozen=True)
class _TurnAuthorization:
    """A user header captured by the sender of one MCP message."""

    user: str = field(default="", repr=False)


def mark_dynamic_token_server(server_id: str, token_url: str) -> bool:
    """Track the opt-in for a managed connection across SDK reconnects."""
    sid = str(server_id or "").strip()
    marker = str(token_url or "").strip()
    if not sid or not marker:
        return False
    with _REGISTRY_LOCK:
        entry = _DYNAMIC_SERVERS.setdefault(sid, {"refcount": 0})
        entry["refcount"] += 1
        entry["token_url"] = marker
    return True


def unmark_dynamic_token_server(server_id: str) -> None:
    sid = str(server_id or "").strip()
    if not sid:
        return
    evicted: list[DynamicTokenProvider] = []
    with _REGISTRY_LOCK:
        entry = _DYNAMIC_SERVERS.get(sid)
        if entry is None:
            return
        if entry["refcount"] <= 1:
            _DYNAMIC_SERVERS.pop(sid, None)
            evicted = [p for p in _ACTIVE_PROVIDERS if p.server_id == sid]
            for provider in evicted:
                _ACTIVE_PROVIDERS.discard(provider)
        else:
            entry["refcount"] -= 1
    for provider in evicted:
        _spawn_quiet_aclose(provider)


def is_dynamic_token_server(server_id: str) -> bool:
    return _registry_token_url(server_id) is not None


def _registry_token_url(server_id: str) -> str | None:
    """Read the legacy opt-in marker without contacting the endpoint."""
    sid = str(server_id or "").strip()
    if not sid:
        return None
    with _REGISTRY_LOCK:
        entry = _DYNAMIC_SERVERS.get(sid)
    return str(entry["token_url"]) if entry else None


# 逐轮用户令牌：凭据绑定到具体请求（写流代理按调用者上下文登记）
# ---------------------------------------------------------------------------
#
# 为什么不能从全局 holder 推断（评审 ①②③）：实际 HTTP 请求由建连时启动的
# 后台任务（post_writer / SSE 读流）发送，provider 在那个上下文里无法知道
# "这个请求是谁发的"——holder 只能给出"最近在途的某个值"，无令牌的并发
# 请求会带上别人的在途值、通知与 SSE 重连拿不到归属。
#
# 正确通道：``BaseSession.send_request`` 内 ``await self._write_stream.send``
# 在**调用者上下文**执行——把会话写流挂上登记代理，在 send 点按消息形态
# 登记：
#   - 出站**请求**（method+id，如 tools/call / initialize）→ 按
#     (server_id, JSON-RPC id) 精确登记；provider 解析请求体 id 消费，
#     未登记的请求（本轮没带令牌的后台轮次 / cron）回退静态快照，
#     绝不沿用他人令牌；
#   - 出站**通知**（method 无 id，如 notifications/initialized）→ 无 id
#     可精确归属，按网关 FIFO 队列配对：send 侧逐条入队（调用者上下文
#     令牌，无令牌则入 "" 哨兵），通知 POST 逐条出队——写流与 POST 同为
#     FIFO，配对精确；"" 哨兵防止无令牌通知误配他人登记值；
#   - 出站**响应**（id 无 method，回服务器 ping 等）→ 不登记（响应的 id
#     属服务器请求 id 空间，与客户端请求撞号，消费会误配）。
# Transport control frames use the connection owner and its latest user token.

#: 存活 provider 集合（每次 connect 的 TOOL_AUTH 新建一个，绑到该连接的
#: 会话写流代理上）。登记表全部内聚在 provider 实例上——**凭据按连接绑定**：
#: 同一网关被多个会话各自建连时，各连接的请求 id 空间 / 通知 FIFO /
#: last-known 互不可见，同 id 撞号、通知错配、GET 重连串身份从根上消除。
_ACTIVE_PROVIDERS: set["DynamicTokenProvider"] = set()
#: 单连接待消费登记上限（在途消息数量级），超出丢弃最旧——连接死亡导致
#: 永不消费的登记不无限累积。
_MAX_PENDING_TURN_TOKENS = 64
_MAX_PENDING_NOTIF_TOKENS = 64

#: 会话归属标记：TOOL_AUTH（authenticate）与 ``ClientSession`` 构造发生在
#: **同一任务**（connect 流程内，中间的 await 不换上下文）——authenticate
#: 对动态 token 网关写下**本次连接的 provider 实例**，会话构造点一次性
#: 消费（读后即清），把登记代理装到 ``_write_stream`` 上并直持该
#: provider。必须在首次 send 之前：initialize 握手也要求用户令牌（网关
#: 在握手缺用户令牌时直接拒绝）。
_PENDING_TAG_SERVER: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "jw_mcp_pending_tag_server", default=None
)

#: 连接期用户令牌覆盖（**仅在 connect/reconnect 期间非 UNSET**）。
#:
#: 为什么需要它：``SseClient`` 的 connect/reconnect 跑在**长期 owner task**
#: 里（ConnectQueue），owner task 的 ContextVar 是**创建时快照**——重连时
#: 在该任务里读请求级 ext 得到的是首次建连那一刻的值（甚至为空），
#: initialize / notifications/initialized / GET /sse 握手会带错用户身份。
#: ``SseClient.connect/reconnect`` 在**调用者上下文**把当轮令牌记到实例上，
#: ``_do_connect`` 包装在 owner task 里把它写入本 ContextVar（set/reset），
#: 使握手期所有消息（含 SSE 的 GET 流）取到当次调用者的令牌；连接结束即
#: 复位，后续普通请求仍按请求级登记/当前 ext 取值。
_CONNECT_TEAM_GATEWAY: contextvars.ContextVar[TeamGateway | None] = contextvars.ContextVar(
    "mcp_connect_team_gateway", default=None,
)
_UNSET: Any = object()
_CONNECT_USER_TOKEN: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "jw_mcp_connect_user_token", default=_UNSET
)


@dataclass
class _ClientRoute:
    name: str
    url: str = field(repr=False)
    gateway: TeamGateway | None = None
    host_oauth: dict[str, str] | None = None


_HOST_OAUTH_BINDING = contextvars.ContextVar("mcp_host_oauth_binding", default=None)


_CLIENT_ROUTES: weakref.WeakKeyDictionary[Any, _ClientRoute] = weakref.WeakKeyDictionary()


def _effective_send_authorization() -> str:
    """发送侧取本轮用户令牌：连接期（owner task 内）优先用调用者捕获值。

    ``SseClient`` 的 owner task 上下文在创建时冻结，连接期直接读 ext 会拿到
    首次建连的旧值；``_CONNECT_USER_TOKEN`` 在 connect/reconnect 期间由
    ``_do_connect`` 包装写入 **owner task 自己的上下文**，覆盖该旧值。
    连接结束后复位为 UNSET，普通请求回到请求级 ext 语义。
    """
    override = _CONNECT_USER_TOKEN.get()
    if override is not _UNSET:
        return str(override or "")
    return current_user_authorization()


def _weak_session_ref(session: Any) -> Any:
    """会话弱引用；不可弱引用的对象（测试替身等）退化为 None。"""
    if session is None:
        return None
    try:
        return weakref.ref(session)
    except TypeError:
        return None


class _TurnTokenTaggingStream:
    """会话写流代理：在**调用者上下文**把本轮用户令牌绑到出站消息上。

    ``ClientSession`` 的所有出站消息经 ``self._write_stream.send`` 发出
    （mcp ``BaseSession.send_request`` / ``send_notification`` 内 ``await``），
    该调用发生在发起方的任务里——与 HTTP 实际发送任务（建连时的
    post_writer）不同。代理在 ``send`` 里按消息形态登记：请求（method+id）
    入 id 登记表、通知（method 无 id）入 FIFO 队列、响应（id 无 method）
    跳过。登记失败只打 debug，绝不阻断消息发送。

    代理直持**本连接的 provider 实例**（归属标记下发）——登记表内聚在
    provider 上，多会话各自建连时互不可见（同 id 撞号 / 通知错配 /
    GET 重连串身份从根上消除）。代理在 ``ClientSession.__init__`` 消费
    归属标记时替换 ``session._write_stream``（实例属性，先于首次 send
    ——initialize 握手即在登记范围内）。会话的接收循环随后以代理进入
    ``async with``（关闭走代理并委托内层流）。
    """

    def __init__(
        self,
        inner: Any,
        provider: "DynamicTokenProvider",
        session: Any = None,
    ) -> None:
        self._inner = inner
        self._provider = provider
        # 会话弱引用：会话关闭时据此确认 provider 仍归本会话所有，避免误关
        # 已被其它会话接管的 provider。
        self._session_ref = _weak_session_ref(session)

    @property
    def _server_id(self) -> str:
        return self._provider.server_id

    async def send(self, item: Any) -> None:
        try:
            root = getattr(getattr(item, "message", None), "root", None)
            method = getattr(root, "method", None)
            if method is not None:  # 请求 / 通知；响应（无 method）不登记
                user_token = _effective_send_authorization()
                request_id = getattr(root, "id", None)
                if request_id is None:
                    # 通知（无 id）：FIFO 配对，无令牌入 "" 哨兵占位
                    self._provider.push_notification_token(user_token)
                elif isinstance(request_id, bool) or not isinstance(request_id, (int, str)):
                    # 非法 id：两侧都无法精确归属——不进 id 表也不进通知
                    # FIFO（防污染配对），其 POST 走 last-known。
                    logger.debug(
                        "[mcp-dynamic-token] skip tagging, invalid request id: "
                        "server_id=%s id=%r",
                        self._provider.server_id,
                        request_id,
                    )
                else:
                    self._provider.record_request_token(request_id, user_token)
        except Exception:  # noqa: BLE001 - 登记失败不阻断消息发送
            logger.debug(
                "[mcp-dynamic-token] turn token tagging failed: server_id=%s",
                self._provider.server_id,
                exc_info=True,
            )
        await self._inner.send(item)

    async def __aenter__(self) -> "_TurnTokenTaggingStream":
        # ``BaseSession._receive_loop`` 以 ``async with (read_stream, write_stream)``
        # 持有写流；上下文管理器协议按**类型**查找特殊方法，不经过
        # ``__getattr__``——不显式实现会让真实会话在启动接收循环时
        # AttributeError/TypeError，接收任务退出、SSE 读流关闭
        # （initialize 超时）。这里委托内层流的进入/退出。
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        try:
            return await self._inner.__aexit__(exc_type, exc, tb)
        finally:
            await self._release_provider()

    async def aclose(self) -> None:
        # 某些 SDK 路径直接 aclose 写流而不走 async with；两条路径都回收。
        try:
            await self._inner.aclose()
        finally:
            await self._release_provider()

    async def _release_provider(self) -> None:
        provider = self._provider
        session = self._session_ref() if self._session_ref is not None else None
        if provider is None or not provider.release_session(session):
            return
        await _release_active_provider(provider)

    def __getattr__(self, name: str) -> Any:
        # 仅初始化期可能触发的私有槽位直接抛错，避免递归；其余全委托内层
        # 流（send_nowait / statistics 等）。
        if name in ("_inner", "_provider", "_session_ref"):
            raise AttributeError(name)
        return getattr(self._inner, name)


def _install_turn_token_tagging(session: Any, provider: Any) -> None:
    """把会话写流换成登记代理（幂等）；结构不符时跳过（回退静态头语义）。"""
    if session is None or provider is None:
        return
    if getattr(session, _TURN_TOKEN_TAGGED_ATTR, False):
        return
    inner = getattr(session, _SESSION_WRITE_STREAM_ATTR, None)
    if inner is None:
        return
    # 归属绑定：provider 每次 connect 新建；主接缝消费归属标记时它尚未被
    # 任何会话持有。兜底安装若发现该 provider 已属于另一个存活会话，必须
    # 跳过——否则会把别人连接的凭据/生命周期挂到本会话上。
    if not provider.bind_session(session):
        logger.debug(
            "[mcp-dynamic-token] provider already owned by another session, "
            "skip tagging: server_id=%s",
            provider.server_id,
        )
        return
    setattr(
        session, _SESSION_WRITE_STREAM_ATTR, _TurnTokenTaggingStream(inner, provider, session)
    )
    setattr(session, _TURN_TOKEN_TAGGED_ATTR, True)
    logger.debug(
        "[mcp-dynamic-token] turn token tagging installed: server_id=%s",
        provider.server_id,
    )


def _consume_pending_tag_provider() -> Any:
    """一次性消费会话归属标记（读后即清，防陈旧标记误挂后续无关会话）。"""
    provider = _PENDING_TAG_SERVER.get()
    if provider is not None:
        _PENDING_TAG_SERVER.set(None)
    return provider


def _patch_sdk_session_tagging() -> None:
    """给 MCP 会话装逐轮用户令牌登记代理（发送侧，两类接缝，幂等）。

    - ``ClientSession.__init__``（主接缝）：authenticate 在 TOOL_AUTH 里写下
      网关归属标记，会话构造点消费标记并安装代理——发生在**首次 send 之前**，
      ``initialize`` 握手与 ``notifications/initialized`` 都带当轮用户令牌；
    - connect 成功后的兜底安装：若 ``__init__`` 接缝因 SDK 结构变化未生效，
      至少保证首次调用起的请求被登记（握手退回静态头语义）。

    连接期令牌覆盖（``_CONNECT_USER_TOKEN``）：Streamable HTTP 的 connect
    在调用者任务里执行，直接读 ext 即可；SSE 的 connect/reconnect 跑在长期
    owner task 中，其 ContextVar 是创建时快照——因此包装
    ``SseClient._submit``，在**调用者上下文**捕获当轮令牌并绑定到**本次
    命令**（在 owner task 执行该命令时 set/reset），``_do_connect`` 包装据此
    使用本次操作自己的凭据。这样并发重连时后加入的等待者不会覆盖先发起
    者的令牌，initialize / initialized / GET/sse 握手都带本次调用者的值
    （重连换人时不沿用首连的旧值，也不被并发等待者串改）。

    连接关闭时回收当前 provider 的请求队列。

    重连会重建 ``_session``——所有接缝都幂等（标记挂在类方法 / session 实例
    上）。call_timeout_patch 包装 call_tool/list_tools，与本接缝不相交。
    """
    from mcp.client.session import ClientSession
    from openjiuwen.core.foundation.tool.mcp.base import McpServerConfig
    from openjiuwen.core.foundation.tool.mcp.client.mcp_client import McpClient
    from openjiuwen.core.foundation.tool.mcp.client.sse_client import SseClient
    from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import (
        StreamableHttpClient,
    )

    # Both HTTP transports pass their normalized McpServerConfig to this constructor.
    client_init = McpClient.__init__
    if not getattr(client_init, _TURN_TOKEN_TAGGED_ATTR, False):
        @wraps(client_init)
        def init_client(client: McpClient, config: McpServerConfig) -> None:
            client_init(client, config)
            if isinstance(client, (SseClient, StreamableHttpClient)):
                binding = (config.params or {}).get("host_oauth_binding")
                if binding:
                    # SSE imports the factory locally before the authentication callback.
                    from jiuwenswarm.common.mcp_host_oauth_transport import install_host_oauth_transport
                    install_host_oauth_transport()
                _CLIENT_ROUTES[client] = _ClientRoute(config.server_name, config.server_path, host_oauth=binding)

        setattr(init_client, _TURN_TOKEN_TAGGED_ATTR, True)
        McpClient.__init__ = init_client

    original_init = ClientSession.__init__
    if not getattr(original_init, _TURN_TOKEN_TAGGED_ATTR, False):

        def _tagged_init(
            self: Any, *args: Any, __orig: Any = original_init, **kwargs: Any
        ) -> None:
            __orig(self, *args, **kwargs)
            provider = _consume_pending_tag_provider()
            if provider is not None:
                _install_turn_token_tagging(self, provider)

        setattr(_tagged_init, _TURN_TOKEN_TAGGED_ATTR, True)
        ClientSession.__init__ = _tagged_init

    def _make_connect_wrapper(original: Any, resolve_token: Any) -> Any:
        async def _tagged(self: Any, *args: Any, **kwargs: Any) -> Any:
            pending = _CONNECT_USER_TOKEN.set(resolve_token(self))
            route = _CLIENT_ROUTES.get(self)
            oauth_context = _HOST_OAUTH_BINDING.set(route.host_oauth if route else None)
            try:
                ok = await original(self, *args, **kwargs)
            finally:
                _HOST_OAUTH_BINDING.reset(oauth_context)
                _CONNECT_USER_TOKEN.reset(pending)
            if ok:
                provider = _consume_pending_tag_provider()
                _install_turn_token_tagging(getattr(self, "_session", None), provider)
            else:
                # 建连失败且会话构造点没有消费归属标记（失败发生在
                # ClientSession 之前）时，provider 没有任何会话持有——这里
                # 主动回收，避免失败重试累积 provider。
                leftover = _consume_pending_tag_provider()
                if leftover is not None:
                    await _release_active_provider(leftover)
            return ok

        setattr(_tagged, _TURN_TOKEN_TAGGED_ATTR, True)
        return _tagged

    # Use only the provider created by this connection for fallback tagging.
    # Also release unused providers after connection failure.
    original_streamable = getattr(StreamableHttpClient, "connect", None)
    if original_streamable is not None and not getattr(
        original_streamable, _TURN_TOKEN_TAGGED_ATTR, False
    ):
        StreamableHttpClient.connect = _make_connect_wrapper(
            original_streamable, lambda _self: current_user_authorization()
        )

    # Streamable HTTP / SSE：SDK 的 connect 与 reconnect 都经 ``_submit``
    # 提交到**长期 owner task** 执行——首个命令 ``create_task`` 时继承调用
    # 者上下文，首次 connect 恰好正确；owner task 存活期间（自愈重连 / TTL
    # 刷新，@with_reconnect 在用户轮次内触发且 owner task 不重建）命令跑在
    # 创建时冻结的上下文里，握手只会读到首次建连者的陈旧令牌。因此对两个
    # 客户端统一包装 ``_submit``：在**每次提交的调用者上下文**捕获当轮令牌
    # 并绑定到**本次命令**（owner task 执行该命令时 set/reset
    # ``_CONNECT_USER_TOKEN``），使每次 connect / reconnect 的握手
    # （initialize / notifications/initialized / GET 事件流）按当次发起者
    # 取值；并发重连各自绑定互不覆盖——不能把令牌写在客户端实例属性上，
    # 后来者会覆盖先发起者的值；reconnect 的去重等待者不提交命令，自然也
    # 不会覆盖先发起者。
    def _make_submit_scoped(original: Any) -> Any:
        async def _scoped_submit(
            self: Any, cmd: Any, __orig: Any = original
        ) -> Any:
            captured = current_user_authorization()
            source = team_mcp_turn_source()
            turn = source() if source is not None else None
            route = _CLIENT_ROUTES.get(self) if source is not None else None
            gateway = turn.gateway(route.name, route.url) if turn is not None and route is not None else None
            if gateway is not None:
                route.gateway = gateway
                captured = turn.user
            elif source is not None:
                # Keep the connector mode on idle reconnects. Only a live round can supply tokens.
                gateway = route.gateway if route is not None else None
                captured = ""

            async def _run() -> Any:
                pending = _CONNECT_USER_TOKEN.set(captured)
                gateway_token = _CONNECT_TEAM_GATEWAY.set(gateway)
                oauth_route = _CLIENT_ROUTES.get(self)
                oauth_context = _HOST_OAUTH_BINDING.set(oauth_route.host_oauth if oauth_route else None)
                try:
                    with team_mcp_worker(source):
                        return await cmd()
                finally:
                    _HOST_OAUTH_BINDING.reset(oauth_context)
                    _CONNECT_TEAM_GATEWAY.reset(gateway_token)
                    _CONNECT_USER_TOKEN.reset(pending)

            return await __orig(self, _run)

        setattr(_scoped_submit, _TOKEN_SCOPED_ATTR, True)
        return _scoped_submit

    for client_cls in (StreamableHttpClient, SseClient):
        original_submit = getattr(client_cls, _SDK_SUBMIT_ATTR, None)
        if original_submit is not None and not getattr(
            original_submit, _TOKEN_SCOPED_ATTR, False
        ):
            setattr(
                client_cls, _SDK_SUBMIT_ATTR, _make_submit_scoped(original_submit)
            )

    original_sse_connect = getattr(SseClient, _SDK_SSE_DO_CONNECT_ATTR, None)
    if original_sse_connect is not None and not getattr(
        original_sse_connect, _TURN_TOKEN_TAGGED_ATTR, False
    ):
        def _resolve_sse_token(client: Any) -> str:
            override = _CONNECT_USER_TOKEN.get()
            # _submit 包装已按“本次命令”写入发起者令牌（并发重连互不覆盖）。
            # 未经 _submit 直接调用 _do_connect 时退回当前上下文。
            if override is not _UNSET:
                return str(override or "")
            return current_user_authorization()

        setattr(
            SseClient,
            _SDK_SSE_DO_CONNECT_ATTR,
            _make_connect_wrapper(original_sse_connect, _resolve_sse_token),
        )


async def _quiet_aclose(provider: "DynamicTokenProvider") -> None:
    try:
        await provider.aclose()
    except Exception as exc:  # noqa: BLE001 - 逐出/清理绝不影响主流程
        logger.debug("[mcp-dynamic-token] provider aclose failed: %s", exc)


def _detach_active_provider(provider: "DynamicTokenProvider") -> bool:
    """从存活集合摘除 provider；返回本次是否真正摘除（幂等）。"""
    with _REGISTRY_LOCK:
        if provider not in _ACTIVE_PROVIDERS:
            return False
        _ACTIVE_PROVIDERS.discard(provider)
    return True


async def _release_active_provider(provider: "DynamicTokenProvider") -> None:
    """Release user headers as soon as the session closes."""
    if provider is None:
        return
    if _detach_active_provider(provider):
        await _quiet_aclose(provider)


def _spawn_quiet_aclose(provider: "DynamicTokenProvider") -> None:
    """同步上下文里调度 provider 的后台关闭（有 running loop 才调度）。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.debug(
            "[mcp-dynamic-token] no running loop, leaving provider client to GC"
        )
        return
    task = loop.create_task(_quiet_aclose(provider))
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)

# 用户授权（逐轮 X-User-Token → Authorization 覆盖）
# ---------------------------------------------------------------------------


def current_user_authorization() -> str:
    """读当前对话请求上下文的 ``X-User-Token`` 完整值，用作 Authorization 覆盖。

    上游下发的条目 ``auth_headers`` 是**注册/connect 时刻的快照**（TOOL_AUTH
    只在 connect 触发、每次重连重新绑定 provider），逐轮轮换的用户
    令牌走不了静态链路。因此——每个 MCP 请求出网前
    现读请求级 ContextVar：MCP 工具调用发生在本轮对话栈内（call_tool 及其
    自愈重连都在 turn 栈里），能读到本轮真实值；turn 栈外（后台 TTL 刷新、
    预热重连、cron 轮次）读不到 → 返回空串，回退静态快照头。

    防御：仅接受字符串值（数字/列表等经 str() 会带进结构化字符）；剔首尾
    空白；含控制字符（含 CR/LF）或非可打印 ASCII 的值一律拒绝——这类值
    注入请求头会在 httpx/h11 发送阶段抛 LocalProtocolError /
    UnicodeEncodeError，击穿"取不到不阻断"的降级语义。
    """
    try:
        from jiuwenswarm.common.request_ext import get_ext

        raw = get_ext().get(USER_TOKEN_EXT_KEY)
    except Exception:  # noqa: BLE001 - ext 读取失败不阻断请求
        return ""
    return validated_user_authorization(raw)


def validated_user_authorization(raw: Any) -> str:
    """Return a user token only if it is safe to send as an HTTP header."""
    if not isinstance(raw, str):
        return ""
    value = raw.strip()
    if not value or len(value) > _MAX_USER_TOKEN_LEN:
        return ""
    if any(not (0x20 <= ord(ch) <= 0x7E) for ch in value):
        return ""
    return value


# ---------------------------------------------------------------------------
# httpx.Auth Provider
# ---------------------------------------------------------------------------


def _jsonrpc_kind_and_id(request: httpx.Request) -> tuple[str, Any]:
    """按 POST 体形态分类出站消息：``request`` / ``notification`` / ``response``。

    - ``request``：带 ``method`` + 合法 ``id``（tools/call、initialize 等）
      → 可按 (server_id, id) 精确归属；
    - ``notification``：带 ``method`` 无 ``id``（notifications/initialized、
      cancelled 等）→ 按网关通知 FIFO 配对（非法 id 亦不入 FIFO，见
      ``unknown``）；
    - ``response``：无 ``method``（result/error，回服务器 ping 等）→ 其 id
      属服务器请求 id 空间，与客户端请求撞号，**不得**按 id 消费登记；
    - ``unknown``：非法 id、非 POST（GET 事件流 / DELETE 会话）、空体、
      非对象体 → 走 last-known，不参与精确/FIFO 归属。

    返回 ``(kind, request_id)``，非 request 时 id 为 None。
    """
    if request.method.upper() != "POST":
        return "unknown", None
    body = request.content
    if not body:
        return "unknown", None
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return "unknown", None
    if not isinstance(payload, dict):
        return "unknown", None
    if "method" not in payload:
        return "response", None
    request_id = payload.get("id")
    if request_id is None:
        return "notification", None
    if isinstance(request_id, bool) or not isinstance(request_id, (int, str)):
        # 非法 id：与发送侧代理同口径——跳过精确/FIFO 归属，走 last-known
        return "unknown", None
    return "request", request_id


class DynamicTokenProvider(httpx.Auth):
    """Bind each outgoing MCP request to the user that submitted it."""

    def __init__(
        self,
        auth_headers: dict[str, str] | None,
        auth_query_params: dict[str, str] | None,
        server_id: str,
        *,
        team_gateway: TeamGateway | None = None,
    ) -> None:
        self._team_gateway = team_gateway
        self.headers = dict(auth_headers or {})
        self.query_params = dict(auth_query_params or {})
        self._server_id = str(server_id or "")
        # 逐轮用户令牌登记表（**按连接内聚**）：写流代理在调用者上下文登记，
        # 本方法在后台发送任务里消费。多会话各自建连时各持一个 provider，
        # 登记互不可见——同 id 撞号 / 通知错配 / GET 重连串身份从根上消除。
        #: jsonrpc_id -> 令牌 FIFO（同连接不会撞号；FIFO 容忍重试类重复消费）
        self._pending_turn_tokens: dict[Any, deque[_TurnAuthorization]] = {}
        #: 通知令牌 FIFO（含 "" 哨兵 = 发送方无令牌）
        self._pending_notif_tokens: deque[_TurnAuthorization] = deque()
        self._evicted_notifications = 0
        #: 最近一次非空登记值（GET / SSE 重连 / DELETE 等取它）
        self._control_auth = self._sender_authorization(_effective_send_authorization())
        self._binding_lock = threading.Lock()
        self._owner_session_ref: weakref.ref | None = None

    # ------------------------------------------------------------------
    # 连接归属 / 生命周期（写流代理安装时绑定，会话关闭时回收）
    # ------------------------------------------------------------------

    def bind_session(self, session: Any) -> bool:
        """把 provider 绑定到会话；已被**其它存活会话**持有时返回 False。

        Both tagging hooks must agree on the same session for this provider.
        """
        with self._binding_lock:
            owner = (
                self._owner_session_ref()
                if self._owner_session_ref is not None
                else None
            )
            if owner is not None and owner is not session:
                return False
            # 不可弱引用对象（测试替身）无法做归属比对，按无主处理。
            self._owner_session_ref = _weak_session_ref(session)
            return True

    def release_session(self, session: Any) -> bool:
        """解除会话归属；返回本次调用是否有权回收（owner 为空/该会话/已死）。"""
        with self._binding_lock:
            owner = (
                self._owner_session_ref()
                if self._owner_session_ref is not None
                else None
            )
            if owner is not None and owner is not session:
                return False
            self._owner_session_ref = None
            return True

    # ------------------------------------------------------------------
    # 对外只读视图（G.CLS.11：模块级接缝经公开属性/方法访问，不触内部字段）
    # ------------------------------------------------------------------

    @property
    def server_id(self) -> str:
        """网关 server_id（unmark / 回收等模块级接缝使用）。"""
        return self._server_id

    # ------------------------------------------------------------------
    # 逐轮用户令牌登记表（按连接内聚；写流代理发送侧调用，本类出网消费）
    # ------------------------------------------------------------------

    def _sender_authorization(self, user: str) -> _TurnAuthorization:
        if self._team_gateway is None:
            return _TurnAuthorization(user)
        turn = current_team_mcp_turn()
        if turn is None or self._team_gateway not in turn.gateways:
            return _TurnAuthorization()
        return _TurnAuthorization(turn.user)

    def record_request_token(self, request_id: Any, authorization: str) -> None:
        """发送侧登记：把当前调用者的用户令牌绑到本连接的 JSON-RPC id 上。"""
        with self._binding_lock:
            queue = self._pending_turn_tokens.setdefault(request_id, deque())
            turn = self._sender_authorization(authorization)
            queue.append(turn)
            # 上限作用于不同 id 的数量（连接死亡导致永不消费的登记不无限累积）
            while len(self._pending_turn_tokens) > _MAX_PENDING_TURN_TOKENS:
                self._pending_turn_tokens.pop(next(iter(self._pending_turn_tokens)))
            if turn.user:
                self._control_auth = turn

    def _consume_request_token(self, request_id: Any) -> _TurnAuthorization:
        """Consume the user header for this request; missing IDs have no registration."""
        with self._binding_lock:
            queue = self._pending_turn_tokens.get(request_id)
            if not queue:
                return _TurnAuthorization()
            value = queue.popleft()
            if not queue:
                self._pending_turn_tokens.pop(request_id, None)
            return value

    def push_notification_token(self, authorization: str) -> None:
        """发送侧入队：通知与其 POST 按 FIFO 配对；无令牌入 "" 哨兵占位。"""
        with self._binding_lock:
            self._pending_notif_tokens.append(self._sender_authorization(authorization))
            while len(self._pending_notif_tokens) > _MAX_PENDING_NOTIF_TOKENS:
                self._pending_notif_tokens.popleft()
                self._evicted_notifications += 1

    def _pop_notification_token(self) -> _TurnAuthorization:
        """Consume the next notification in send order, including evicted positions."""
        with self._binding_lock:
            if self._evicted_notifications:
                self._evicted_notifications -= 1
                return _TurnAuthorization()
            if not self._pending_notif_tokens:
                return _TurnAuthorization()
            return self._pending_notif_tokens.popleft()

    async def async_auth_flow(
        self, request: httpx.Request
    ) -> AsyncGenerator[httpx.Request, httpx.Response]:
        if self.headers:
            for key, value in self.headers.items():
                request.headers[key] = value
        if self.query_params:
            request.url = request.url.copy_merge_params(self.query_params)
        # 用户授权（逐轮 X-User-Token，按请求绑定）：本方法在
        # 建连时启动的后台任务里执行——在那里读请求级 ContextVar 拿到的是
        # connect 时刻快照（旧值），全局 holder 也无法表达"这个请求是谁
        # 发的"。取值按发送侧写流代理（_TurnTokenTaggingStream）登记的
        # 凭据绑定：请求按 (server_id, id) 精确消费；通知按 FIFO 配对
        # （无令牌通知以 "" 哨兵占位，不误配他人）；响应 / GET 事件流 /
        # SSE 重连 / DELETE 等无法按消息归属的取 last-known。都没有 →
        # 保留条目静态快照头，不阻断请求。
        kind, request_id = _jsonrpc_kind_and_id(request)
        if kind == "request":
            turn = self._consume_request_token(request_id)
        elif kind == "notification":
            turn = self._pop_notification_token()
        elif request.method == "DELETE":
            # The SDK closes its own session even when the conversation round has ended.
            turn = self._control_auth
        elif self._team_gateway is not None:
            turn = self._sender_authorization("")
        elif request.method == "POST" and kind == "unknown":
            turn = _TurnAuthorization(user=self._control_auth.user)
        else:
            turn = self._control_auth
        if turn.user:
            request.headers["Authorization"] = turn.user
        request.headers.pop("X-Actor-Token", None)
        yield request

    async def aclose(self) -> None:
        """Discard queued requests, retaining the owner for the SDK's final DELETE."""
        with self._binding_lock:
            self._pending_turn_tokens.clear()
            self._pending_notif_tokens.clear()


class DynamicTokenAuthStrategy:
    """Duck-typed 替换 ``HeaderQueryAuthStrategy``（SDK 只调 ``authenticate``）。

    判定按 ``auth_config.tool_id``（SDK connect 时固定传 server_id）查
    server_id 注册表——与调用栈无关，注册期 connect、call 期自愈重连、TTL
    刷新重连全部命中；未标记的 server（前端请求级连接器等）委托原策略，
    静态行为不变。
    """

    #: 由 ``apply_mcp_dynamic_token_patch`` 注入 ``AuthType.HEADER_AND_QUERY``
    #: （模块顶层不 import auth_callback，避免拉起 Runner 依赖链）。
    auth_type: Any = None

    async def authenticate(self, auth_config: Any, **kwargs: Any) -> ToolAuthResult:
        original = _ORIGINAL_STRATEGY
        if original is None:
            return ToolAuthResult(
                success=False,
                auth_data={},
                message="dynamic token patch not applied; no static fallback",
            )
        tool_id = str(getattr(auth_config, "tool_id", "") or "").strip()
        gateway = _CONNECT_TEAM_GATEWAY.get()
        marked = gateway is not None if team_mcp_turn_source() is not None else is_dynamic_token_server(tool_id)
        if not marked:
            # 静态网关：清掉可能残留的陈旧归属标记，防止同任务里先前一次
            # 失败 connect 的标记把无关会话错挂到别的网关名下。
            _PENDING_TAG_SERVER.set(None)
            binding = _HOST_OAUTH_BINDING.get()
            if binding is not None:
                from jiuwenswarm.common.external_providers import provider
                auth = provider("mcp_credential").host_oauth_auth(binding, auth_config.config.get("auth_headers"))
                return ToolAuthResult(success=True, auth_data={"auth_provider": auth})
            return await original().authenticate(auth_config, **kwargs)
        provider = DynamicTokenProvider(
            auth_config.config.get("auth_headers"),
            auth_config.config.get("auth_query_params"),
            tool_id,
            team_gateway=gateway,
        )
        with _REGISTRY_LOCK:
            _ACTIVE_PROVIDERS.add(provider)
        # 归属标记：connect 流程内 authenticate 与 ClientSession 构造同
        # 任务，构造点消费标记（直持本连接的 provider）装上登记代理
        # （initialize 握手与通知即带当轮用户令牌，见 _TurnTokenTaggingStream）。
        _PENDING_TAG_SERVER.set(provider)
        return ToolAuthResult(
            success=True,
            auth_data={"auth_provider": provider},
            message="dynamic token authentication configured",
        )


def apply_mcp_dynamic_token_patch() -> bool:
    """把 HEADER_AND_QUERY 鉴权策略替换为动态 token 感知版本。幂等。

    必须先主动 import ``auth_callback``：SDK client 是 connect 时才 lazy
    import 它（注册 unified_auth_handler + 原 HeaderQueryAuthStrategy），
    抢先 import 确保替换发生在原策略注册之后、首次 connect 之前。
    """
    global _PATCHED, _ORIGINAL_STRATEGY
    if _PATCHED:
        return True
    from openjiuwen.core.foundation.tool.auth import auth_callback as _auth_callback  # noqa: F401
    from openjiuwen.core.foundation.tool.auth.auth_callback import (
        AuthStrategyRegistry,
        AuthType,
        HeaderQueryAuthStrategy,
    )

    _ORIGINAL_STRATEGY = HeaderQueryAuthStrategy
    DynamicTokenAuthStrategy.auth_type = AuthType.HEADER_AND_QUERY
    AuthStrategyRegistry.register(DynamicTokenAuthStrategy)
    # 逐轮用户令牌：会话写流登记代理（ClientSession.__init__ 主接缝 +
    # connect 兜底，见 _TurnTokenTaggingStream）；幂等，重复 apply 无副作用。
    _patch_sdk_session_tagging()
    _PATCHED = True
    return True


def _reset_dynamic_token_state_for_tests() -> None:
    """测试隔离：清空补丁态与注册表（不触碰 SDK registry 的最终槽位归属）。"""
    global _PATCHED, _ORIGINAL_STRATEGY
    with _REGISTRY_LOCK:
        providers = list(_ACTIVE_PROVIDERS)
        _ACTIVE_PROVIDERS.clear()
        _DYNAMIC_SERVERS.clear()
    _PATCHED = False
    _ORIGINAL_STRATEGY = None
    DynamicTokenAuthStrategy.auth_type = None
    for provider in providers:
        _spawn_quiet_aclose(provider)
