from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class MemoryHookContext:
    session_id: str
    request_id: str
    channel_id: str | None
    agent_name: str
    workspace_dir: str
    assistant_message: str | None = None
    # 输入扩展
    extra: dict[str, Any] = field(default_factory=dict)
    # 记忆内容（before_chat 扩展写入，宿主从本字段读取拼接结果）
    memory_blocks: list[str] = field(default_factory=list)
    # 输出扩展
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GatewayChatHookContext:
    request_id: str
    channel_id: str
    session_id: str | None
    req_method: str | None
    # 扩展可直接原地修改 params，Gateway 会将其继续传给 AgentRequest.params
    params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AgentServerChatHookContext:
    request_id: str
    channel_id: str
    session_id: str | None
    req_method: str | None
    # 扩展可直接原地修改 params，AgentServer 后续逻辑会继续使用 request.params
    params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AgentWsServerStartHookContext:
    """AgentWebSocketServer.start 入口、create_instance 之前"""

    skills_dir: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SystemPromptHookContext:
    # 扩展可设置此目录，用于覆盖默认的 home_dir
    home_dir: str | None = None
    # 扩展可设置此目录，用于扩展默认的 skill_dir
    skill_dir: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ModelHttpHookContext:
    """模型 HTTP 出口埋点（``before_model_http``）的扩展回调上下文。

    在模型客户端 ``invoke`` / ``stream`` / ``generate_image`` 组装完请求、真正
    发出 HTTP 之前触发；工具循环、重试、换模型都经过该出口。扩展往 ``headers``
    / ``extra_body`` 两个口袋写值，宿主在trigger 返回后按保留键白名单合并进本次请求：

    - ``headers`` 并进 ``custom_headers``（``Authorization`` 扩展写了也丢弃；其余
      头按大小写不敏感合并：调用方非空值优先、扩展空值跳过，同名键最终只保留
      一个，避免 httpx 把 ``X-Foo`` 与 ``x-foo`` 合并成 ``"a, b"``）；
    - ``extra_body`` 并进请求正文扩展字段（``thinking``、
      ``enable_thinking``、``reasoning_effort`` 扩展写了也丢弃）；
    - 未写的口袋保持原样。

    ``api_base`` / ``model_name`` / ``purpose`` 只读：``purpose`` 是宿主在触发前
    归一化好的本次调用用途（积分对账口径），值域 ``chat`` / ``compaction`` /
    ``summary`` / ``recap`` / ``rewrite`` / ``deepresearch_rewrite`` / ``subagent`` /
    ``team_leader`` / ``team_member`` / ``skill_turbo`` / ``symphony`` / ``repair``，
    供扩展自行判断要不要填。
    """

    api_base: str = ""
    model_name: str = ""
    # 扩展可写：并进本次请求 custom_headers
    headers: dict[str, str] = field(default_factory=dict)
    # 扩展可写：并进请求正文 extra_body
    extra_body: dict[str, Any] = field(default_factory=dict)
    # 本次模型调用的用途（积分对账口径）：chat / compaction / summary / recap /
    # rewrite / deepresearch_rewrite / subagent / team_leader / team_member /
    # skill_turbo / symphony / repair。只读，由宿主在触发前归一化填入。
    # 追加在末尾，保持既有位置参数构造兼容。
    purpose: str = "chat"
    # (session_id, request_id) supplied by a caller that requires request attribution.
    # Scoped extensions opt in through a separate pocket so legacy values cannot leak.
    request_scope: tuple[str, str] | None = None
    scoped_headers: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class McpHttpHookContext:
    """MCP HTTP 出口埋点（``before_mcp_http``）的扩展回调上下文。

    在每次发往 MCP 服务端的 HTTP 请求之前触发（``initialize`` / ``tools/list`` /
    ``tools/call`` / SSE 建流都会经过）。扩展往 ``headers`` 写值，宿主在触发返回后
    按协议头白名单过滤并合并进本次请求：

    - ``server_name`` / ``method`` / ``request_id`` / ``session_id`` 只读；
    - ``headers`` 可写；``Content-Type`` / ``Accept`` / ``Mcp-Session-Id`` 等协议头
      即使写了也会被丢弃；
    - 请求级身份不可用时 ``request_id`` / ``session_id`` 为空串。

    与 ``before_model_http`` 的分工相同：那个管模型出口，这个管 MCP 出口。
    """

    server_name: str = ""
    method: str = ""
    request_id: str = ""
    session_id: str = ""
    # 扩展可写：合并进本次 MCP HTTP 请求头
    headers: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ImageArtifactHookContext:
    """图像产物落盘后的扩展回调上下文（兼容旧版扩展）。

    新版产物检测对所有产物同时触发 IMAGE_ARTIFACT_POST_PROCESS 和
    ARTIFACT_POST_PROCESS，扩展在 handler 中按扩展名自行过滤。
    """

    session_id: str
    tool_name: str
    task_id: str | None = None
    artifact_paths: list[str] = field(default_factory=list)
    # 输出扩展
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ArtifactPostProcessHookContext:
    """产物落盘检测后、向前端发送 ``artifact.generated`` 之前的扩展回调上下文。

    扩展可在 handler 中按 ``artifact_paths`` 对文件做原地后处理（如水印、源码可读性转换）。
    该事件同步执行，执行完后宿主会通知文件工具更新读取记录，模型随后编辑这些文件
    不会因"文件被外部修改"而失败。只做上报/通知、不改写文件的扩展应改注册
    ``ARTIFACT_NOTIFY``（后台执行，同一个上下文类型）。
    """

    session_id: str
    tool_name: str
    task_id: str | None = None
    subagent_id: str | None = None
    artifact_paths: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AgentReloadConfigHookContext:
    """Agent 配置重载事件的 hook context。

    在 AgentServer 确认执行 agent 侧 reload（reload_scopes 命中且 officeclaw
    租户守卫通过）后、reload 生效前触发；宿主在 hook 返回后使用 ``config`` /
    ``env`` 的当前值执行 reload。

    改写契约：``config`` / ``env`` 为请求载荷原值——``config`` 可能为
    ``None``（未下发，表示按本地配置 reload）。扩展应整体替换赋值
    （``ctx.config = {...}``）；原地修改仅在原值为 dict 时可用，对 ``None``
    做原地修改会抛 TypeError 且改写不生效。``channel_id`` 为请求通道标识，
    Gateway 转发的部分路径可能为空串。
    """

    request_id: str
    channel_id: str
    config: dict[str, Any] | None = None
    env: dict[str, str] | None = None
    # 输出扩展
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
