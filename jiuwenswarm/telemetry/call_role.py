"""调用角色（主/辅助）打标：jiuwenclaw.call.role = primary | auxiliary。

辅助调用（auxiliary）指支撑型调用链路，不承载用户可见的主对话内容：

- 内置支撑子代理：statusline-setup（状态栏装配）、wiki_agent（wiki 维护）、
  extractMemoriesCache（自动记忆提取）、proactive_agent（主动推荐决策）、
  spawn_sub_agent（legacy sessions_spawn 派生）。
- 任务分发子代理：TaskTool 派发的 general-purpose 与自定义子代理
  （执行主体 openjiuwen.execution.subject.kind = "subagent"）。
- 后台触发的运行：heartbeat 会话、proactive_recommendation 推送
  （在 run root 打开点打标，子 span 继承 run root 的角色）。

主调用（primary）：用户可见主链路——主代理、团队成员（team_leader /
team_member / team_reviewer）、compact 等用户触发命令、cron 定时任务。

打标完全在 jiuwenswarm 侧完成，不改动 agent-core：

1. ``AuxiliaryCallRail``：挂在无独立 agent span 的支撑子代理（wiki /
   记忆提取 / 主动推荐）的 rails 上，invoke 期间置位 ContextVar。
2. ``CallRoleSpanProcessor``：注册在统一 TracerProvider 上，按
   ContextVar → 当前 agent 名注册表 → 执行主体 kind → run root 角色
   的优先级判定，对 llm.call / tool.* / agent.* span 打标。
3. ``stamp_agent_run_call_role``：在 jiuwenswarm 打开 run root 的
   4 个位置调用；run root（agent.<mode>.<session>）由处理器跳过，
   只在打开点打标，避免双重写入。
"""

from collections.abc import Mapping
from contextvars import ContextVar
import logging
from typing import Optional
from weakref import WeakSet

try:  # Minimal deployments may lack the OTel SDK; degrade to a plain base class.
    from opentelemetry.sdk.trace import SpanProcessor
except Exception:  # pragma: no cover - SDK absent
    SpanProcessor = object  # type: ignore[assignment,misc]

from jiuwenswarm.telemetry.attributes import JIUWENCLAW_CALL_ROLE

try:  # agent-core 是硬依赖；保持与 span_identity 一致的可选导入风格。
    from openjiuwen.extensions.observability.semconv import GEN_AI_AGENT_NAME
    from openjiuwen.extensions.observability.span_context import (
        get_current_agent_span,
        get_root_span,
    )
    from openjiuwen.harness.execution_subject import current_execution_subject
    from openjiuwen.harness.rails.base import DeepAgentRail

    _AGENT_CORE_AVAILABLE = True
except Exception:  # pragma: no cover - agent-core 缺失时仅禁用判定，不崩进程
    GEN_AI_AGENT_NAME = "gen_ai.agent.name"
    get_current_agent_span = None
    get_root_span = None
    current_execution_subject = None
    DeepAgentRail = object
    _AGENT_CORE_AVAILABLE = False

CALL_ROLE_PRIMARY = "primary"
CALL_ROLE_AUXILIARY = "auxiliary"

logger = logging.getLogger(__name__)

# 内置支撑子代理名（AgentCard.name；含 span 名 agent.<name>.invoke / .task_iteration.N）。
AUXILIARY_AGENT_NAMES = frozenset(
    {
        "statusline-setup",
        "wiki_agent",
        "extractMemoriesCache",
        "proactive_agent",
        "spawn_sub_agent",
    }
)
# TaskTool 派发子代理的执行主体 kind；team_leader/team_member/team_reviewer 保持 primary。
AUXILIARY_SUBJECT_KINDS = frozenset({"subagent"})

_auxiliary_call: ContextVar[bool] = ContextVar("jiuwenswarm_auxiliary_call", default=False)

_LLM_SPAN_NAME = "llm.call"
_AGENT_SPAN_PREFIX = "agent."


def is_auxiliary_run(session_id: Optional[str], params) -> bool:
    """后台触发的运行判定：heartbeat 会话与主动推荐推送。

    cron_* 会话是用户配置的定时任务（内容用户可见），保持 primary。
    """
    sid = session_id or ""
    if sid.startswith("heartbeat"):
        return True
    if isinstance(params, Mapping) and params.get("source") == "proactive_recommendation":
        return True
    return False


def stamp_agent_run_call_role(run_span, *, session_id: Optional[str] = None, params=None) -> bool:
    """在 run root 打开点打调用角色；返回是否写入成功。

    引擎 ``open_agent_run_span`` 返回原始 OTel span（句柄经
    set_root_span / register_run_root_span 注册，本身不带 ``root_span``
    属性），因此句柄即 root，直接写句柄；仅当上游传入带 ``root_span``
    属性的 wrapper 句柄时才解包。
    """
    if run_span is None:
        return False
    root = getattr(run_span, "root_span", None)
    if root is None:
        root = run_span
    role = CALL_ROLE_AUXILIARY if is_auxiliary_run(session_id, params) else CALL_ROLE_PRIMARY
    try:
        root.set_attribute(JIUWENCLAW_CALL_ROLE, role)
    except Exception as exc:
        logger.warning("[CallRole] stamp jiuwenclaw.call.role failed: %s", exc)
        return False
    return True


def _agent_span_label(name: str) -> str:
    """从 agent.<label>.invoke / agent.<label>.task_iteration.N 中取 label。"""
    body = name[len(_AGENT_SPAN_PREFIX):]
    for sep in (".task_iteration.", ".invoke"):
        idx = body.find(sep)
        if idx >= 0:
            return body[:idx]
    return body


def _agent_span_auxiliary(agent_span) -> bool:
    attrs = getattr(agent_span, "attributes", None) or {}
    agent_name = attrs.get(GEN_AI_AGENT_NAME)
    if isinstance(agent_name, str) and agent_name in AUXILIARY_AGENT_NAMES:
        return True
    span_name = getattr(agent_span, "name", "") or ""
    if span_name.startswith(_AGENT_SPAN_PREFIX):
        return _agent_span_label(span_name) in AUXILIARY_AGENT_NAMES
    return False


def _resolve_call_role() -> Optional[str]:
    """按优先级判定当前上下文的调用角色；无任何 agent 上下文时返回 None。"""
    if _auxiliary_call.get(False):
        return CALL_ROLE_AUXILIARY

    agent_span = get_current_agent_span() if get_current_agent_span is not None else None
    if agent_span is not None and _agent_span_auxiliary(agent_span):
        return CALL_ROLE_AUXILIARY

    subject = current_execution_subject() if current_execution_subject is not None else None
    if subject is not None and getattr(subject, "kind", None) in AUXILIARY_SUBJECT_KINDS:
        return CALL_ROLE_AUXILIARY

    root_span = get_root_span() if get_root_span is not None else None
    if root_span is not None:
        root_attrs = getattr(root_span, "attributes", None) or {}
        if root_attrs.get(JIUWENCLAW_CALL_ROLE) == CALL_ROLE_AUXILIARY:
            return CALL_ROLE_AUXILIARY
        return CALL_ROLE_PRIMARY

    if agent_span is not None or subject is not None:
        return CALL_ROLE_PRIMARY
    return None


class CallRoleSpanProcessor(SpanProcessor):
    """为 agent 执行树内的 span 写入 jiuwenclaw.call.role。

    run root（agent.<mode>.<session>，无 task_iteration/invoke 片段）由打开点
    打标，处理器跳过；其余 span 只要能解析出 agent 上下文即打标，解析不出
    （如独立于运行的网关/HTTP span）则跳过。
    """

    def on_start(self, span, parent_context=None):
        try:
            role = self._resolve_span_call_role(span)
        except Exception:  # noqa: BLE001 - 处理器异常会破坏宿主 span 创建，必须吞掉
            role = None
        if role is not None:
            span.set_attribute(JIUWENCLAW_CALL_ROLE, role)

    def on_end(self, span):
        return None

    def force_flush(self, timeout_millis=None):
        return True

    def shutdown(self):
        return None

    @staticmethod
    def _resolve_span_call_role(span) -> Optional[str]:
        name = getattr(span, "name", "") or ""
        if name.startswith(_AGENT_SPAN_PREFIX):
            if ".task_iteration." not in name and ".invoke" not in name:
                # run root：agent.<mode>.<session>
                return None
            label = _agent_span_label(name)
            if label in AUXILIARY_AGENT_NAMES:
                return CALL_ROLE_AUXILIARY
            role = _resolve_call_role()
            # agent span 自身即 agent 上下文：即便独立于 run root（无 root/主体）
            # 也按 primary 打标，而非跳过留给数据侧猜。
            return role if role is not None else CALL_ROLE_PRIMARY
        return _resolve_call_role()


class AuxiliaryCallRail(DeepAgentRail):  # type: ignore[misc,valid-type]
    """支撑子代理专用 rail：invoke 期间置位辅助调用 ContextVar。

    wiki / 自动记忆提取 / 主动推荐等内联子代理没有独立 agent span，
    其 LLM span 直接挂在主 run root 下并继承父执行主体；挂在 rails
    上可覆盖该代理当前与未来的全部调用路径。token 存 ctx.extra
    （单次 invoke 内跨回调共享），与 agent-core 观测 rail 的
    current_agent_span 生命周期模式一致。
    """

    _TOKEN_KEY = "jiuwenswarm.auxiliary_call_rail_token"

    async def before_invoke(self, ctx):
        self._mark(ctx)

    async def after_invoke(self, ctx):
        self._clear(ctx)

    async def before_task_iteration(self, ctx):
        self._mark(ctx)

    async def after_task_iteration(self, ctx):
        self._clear(ctx)

    def _mark(self, ctx):
        extra = getattr(ctx, "extra", None)
        if extra is None or self._TOKEN_KEY in extra:
            return
        extra[self._TOKEN_KEY] = _auxiliary_call.set(True)

    def _clear(self, ctx):
        extra = getattr(ctx, "extra", None)
        if extra is None:
            return
        token = extra.pop(self._TOKEN_KEY, None)
        if token is None:
            return
        try:
            _auxiliary_call.reset(token)
        except (LookupError, ValueError):  # pragma: no cover - 上下文漂移时容忍泄漏
            pass


_installed_providers: WeakSet = WeakSet()


def install_call_role_span_processor(provider) -> bool:
    """幂等安装：同一 provider 只注册一个 CallRoleSpanProcessor。"""
    if provider is None or not hasattr(provider, "add_span_processor"):
        return False
    if provider in _installed_providers:
        return True
    provider.add_span_processor(CallRoleSpanProcessor())
    _installed_providers.add(provider)
    return True
