# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host-side LLM retry rail that surfaces retry progress to the user stream."""

from __future__ import annotations

import asyncio
import inspect
import random
import re
import sys
import time
from typing import Any

from openjiuwen.core.common.logging import logger
from openjiuwen.core.foundation.llm.timeout import first_chunk_deadline_reached, get_timeout_details
from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.llm_retry_rail import LLMRetryRail

try:
    from openai import AuthenticationError as _OpenAIAuthenticationError
except ImportError:  # pragma: no cover - openai is a runtime dependency
    _OpenAIAuthenticationError = None

from jiuwenswarm.common.local_env_config import read_env

_REASON_LABELS: dict[str, str] = {
    "repeat": "重复输出",
    "stream_timeout": "流式超时",
    "transient_invoke": "连接/超时",
    "auth_transient": "云端凭证校验",
}
_TRANSIENT_MESSAGE_MARKERS = (
    "connection error",
    "connection reset",
    "connection refused",
    "request timed out",
    "read timeout",
    "connect timeout",
)
# 流式响应中途对端断连（httpx RemoteProtocolError：MaaS 网关/模型实例把长思考流
# 的 chunked 响应中途掐断）。父类分类器的 type/message 标记都不含这类文案，导致
# 整轮任务不做任何重试直接终态中止（OA.05000010，2026-12-16）。这是传输层瞬时
# 故障，文案足够特异（来自 httpx/httpcore 固定措辞），不会撞上确定性错误。
_MID_STREAM_DISCONNECT_MARKERS = (
    "peer closed connection",
    "incomplete chunked read",
)
# 平台托管 MaaS 网关（账户面 / 专属面）的 api_base 特征。第三方自配 Key 的
# 端点不命中，因此不会被平台 401 重试规则误伤。与
# ``jiuwenswarm.llm_sse_patch._HUAWEI_MAAS_API_MARKERS`` 保持同一组标记，
# 避免部署侧使用 modelarts-maas.com / huaweiapaas.com 时 401 有界重试不触发。
_PLATFORM_MAAS_BASE_MARKERS = (
    "modelarts-maas.com",
    "modelarts-maas.cn",
    "huaweiapaas.com",
    "huaweicloud-agentarts.com",
    "agentarts",
)
# 平台网关 401 的独立预算：不占 repeat/stream_timeout/transient_invoke 的额度。
_AUTH_TRANSIENT_MAX_RETRIES = 2
_AUTH_TRANSIENT_BACKOFF_SECONDS = (5.0, 10.0)
# Observed wrapper: agent-core OpenAIModelClient.stream() exception text.
# Require all markers to avoid broadening retries to bare or unrelated 404s.
# Wrapper wording drift disables this extra 404 rule; generic retry rules remain.
_MEMBER_NETWORK_404_MARKERS = (
    "async stream error",
    "notfounderror",
    "error code: 404",
)
# Per-call budget lives on ctx.extra so concurrent call_llm/stream_llm that
# share one rail instance (SkillTurbo PPT page gather) cannot steal or reset
# each other's retry counts. Instance attrs are mirrored for observability only.
_RETRY_COUNTS_KEY = "_llm_retry_counts"
_COUNT_ATTRS: dict[str, str] = {
    "repeat": "repeat_retry_count",
    "stream_timeout": "stream_timeout_retry_count",
    "transient_invoke": "transient_invoke_retry_count",
    "auth_transient": "auth_transient_retry_count",
}

_INITIAL_BACKOFF = 5.0
_MAX_BACKOFF = 60.0
_BACKOFF_FACTOR = 2.0
# Jitter is sampled per retry request, not baked into the generated sequence:
# concurrent callers share one rail instance (SkillTurbo PPT page gather), so a
# constructor-time sample would keep them synchronized and defeat the purpose.
_BACKOFF_JITTER_RANGE = (0.5, 1.5)
# 宿主休眠期间进程冻结，``Model.stream`` 的帧超时却按单调时钟累计，唤醒后
# 在途调用立即超时；首包阶段的超时按规则不重试，会把整轮任务直接终态中止
# （OA.08000030，2026-12-28）。一通模型调用期间宿主休眠至少这么多秒，判定
# 超时由休眠造成，改走正常重试。与 ``turn_stall_guard.HOST_SUSPEND_GAP_SECONDS``
# 同口径；harness 不反向依赖 server 模块，故各留一份。
_HOST_SUSPEND_GAP_SECONDS = 30.0
_SUSPEND_MARK_KEY = "_llm_host_suspend_mark"


def _suspend_clocks() -> tuple[float, float] | None:
    """返回 ``(含休眠的墙钟, 不含休眠的清醒时钟)``，单位秒；平台不支持时返回 ``None``。

    宿主休眠期间两个时钟的走势不同：墙钟照走，清醒时钟停住。同一通调用前后各采样
    一次，``墙钟差 - 清醒时钟差`` 就是这期间的休眠时长，无需周期采样，进程等网络时
    也不会误判。各平台的时钟来源：

    - Windows：``time.monotonic``（QPC，含休眠）与 ``QueryUnbiasedInterruptTime``
      （100ns 刻度，不含休眠）。
    - Linux：``CLOCK_BOOTTIME``（含休眠）与 ``CLOCK_MONOTONIC``（不含休眠）。
      注意 Linux 的 ``time.monotonic`` 就是 ``CLOCK_MONOTONIC``，不含休眠，
      不能当墙钟用。
    """
    if sys.platform == "win32":
        import ctypes

        ticks = ctypes.c_ulonglong()
        queried = ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(ticks))
        return (time.monotonic(), ticks.value / 1e7) if queried else None
    boottime = getattr(time, "CLOCK_BOOTTIME", None)
    if boottime is None:
        return None
    return time.clock_gettime(boottime), time.clock_gettime(time.CLOCK_MONOTONIC)


def _host_suspended_seconds(mark: tuple[float, float] | None) -> float:
    """自 ``mark``（墙钟, 清醒时钟）采样以来宿主休眠的秒数。"""
    if mark is None:
        return 0.0
    now = _suspend_clocks()
    if now is None:
        return 0.0
    return max((now[0] - mark[0]) - (now[1] - mark[1]), 0.0)


def _exponential_backoff(attempt: int) -> float:
    """Return exponential backoff delay: initial * factor^attempt, capped at max."""
    return min(_INITIAL_BACKOFF * (_BACKOFF_FACTOR ** attempt), _MAX_BACKOFF)


def _parent_accepts_retry_transient_invoke_errors() -> bool:
    return "retry_transient_invoke_errors" in inspect.signature(LLMRetryRail.__init__).parameters


def _timeout_details(exc: BaseException) -> dict[str, Any]:
    details = get_timeout_details(exc)
    if details is not None:
        return details
    # Legacy errors may only report the first-frame deadline in the message.
    match = re.search(
        r"stream frame timeout: stage=first_chunk, timeout=(\d+(?:\.\d+)?)s, "
        r"chunk_count=0, first_chunk_elapsed=(\d+(?:\.\d+)?)s", str(exc),
    )
    if not match:
        return {}
    return {
        "stage": "first_chunk", "chunk_count": 0, "timeout_seconds": float(match[1]),
        "elapsed_seconds": float(match[2]), "error_code": getattr(exc, "code", None),
    }


class NotifyingLLMRetryRail(LLMRetryRail):
    """Extend :class:`LLMRetryRail` with jiuwenswarm user-visible retry notifications."""

    def __init__(
        self,
        *,
        notify_user_on_retry: bool = True,
        notify_user_on_exhausted: bool = True,
        retry_transient_invoke_errors: bool = True,
        api_base: str = "",
        auth_transient_max_retries: int = _AUTH_TRANSIENT_MAX_RETRIES,
        auth_transient_backoff_seconds: list[float] | None = None,
        **kwargs: Any,
    ) -> None:
        self.notify_user_on_retry = notify_user_on_retry
        self.notify_user_on_exhausted = notify_user_on_exhausted
        self.retry_transient_invoke_errors = retry_transient_invoke_errors
        # Empty api_base falls back to the runtime model env/config; tests pass
        # an explicit value so the platform-gateway decision stays deterministic.
        self.api_base = api_base
        self.auth_transient_max_retries = max(0, int(auth_transient_max_retries))
        if auth_transient_backoff_seconds is None:
            self.auth_transient_backoff_seconds = list(_AUTH_TRANSIENT_BACKOFF_SECONDS)
        else:
            self.auth_transient_backoff_seconds = [
                max(0.0, float(value)) for value in auth_transient_backoff_seconds
            ]

        parent_kwargs = dict(kwargs)
        if _parent_accepts_retry_transient_invoke_errors():
            parent_kwargs["retry_transient_invoke_errors"] = retry_transient_invoke_errors
        super().__init__(**parent_kwargs)

        # Generate the exponential schedule only when the caller did not supply
        # one; build it from the parent-resolved self.max_retries so the parent
        # default is never duplicated here.
        if kwargs.get("backoff_seconds") is None:
            self.backoff_seconds = [
                _exponential_backoff(i) for i in range(self.max_retries)
            ]
            self._backoff_generated = True
        else:
            self._backoff_generated = False

        if not hasattr(self, "transient_invoke_retry_count"):
            self.transient_invoke_retry_count = 0
        if not hasattr(self, "auth_transient_retry_count"):
            self.auth_transient_retry_count = 0

    @classmethod
    def _looks_like_transient_invoke(cls, exc: BaseException | None) -> bool:
        checker = getattr(LLMRetryRail, "_is_transient_invoke_exception", None)
        if callable(checker) and checker(exc):
            return True
        # 父类 checker 存在时原先直接短路返回，导致库侧标记表缺"流中途对端断连"
        # 词条时 host 无任何兜底。这里改为追加判定而非纯委托：即使库版本未更新，
        # host 侧标记也能覆盖。追加路径沿用父类的优先级——确定性错误
        # （429/鉴权/上下文超限等）仍然优先于传输层瞬时故障。
        if cls._contains_non_retryable_marker(exc):
            return False
        # 沿 cause 链逐元素匹配 host 标记：观测到的 agent-core 包装把断连文案放在
        # 根 message（"openAI API async stream error: RemoteProtocolError: ..."），
        # 但包装层措辞可能漂移进 __cause__/__context__，只查根元素会静默漏判。
        current: BaseException | None = exc
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            message = str(current or "").lower()
            if any(marker in message for marker in _MID_STREAM_DISCONNECT_MARKERS):
                return True
            for marker in _TRANSIENT_MESSAGE_MARKERS:
                if marker in message:
                    return True
            current = current.__cause__ or current.__context__
        return False

    @classmethod
    def _contains_non_retryable_marker(cls, exc: BaseException | None) -> bool:
        """Mirror the parent's non-retryable precedence over transient markers.

        ``LLMRetryRail._is_transient_invoke_exception`` checks
        ``_is_non_retryable_exception`` per cause-chain element before its
        transient check; the additive host-side path must keep that ordering,
        otherwise a deterministic rejection (rate limit/auth/context length)
        that happens to mention transport wording would become retryable.
        """
        checker = getattr(LLMRetryRail, "_is_non_retryable_exception", None)
        if not callable(checker):
            return False
        seen: set[int] = set()
        current: BaseException | None = exc
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if checker(current):
                return True
            current = current.__cause__ or current.__context__
        return False

    def _resolve_api_base(self) -> str:
        """Resolve the model endpoint for the platform-gateway decision.

        The rail may be built with an explicit ``api_base``. Otherwise read the
        Track B tip (``agents[].env`` through ``read_env``), which is the same
        plane the model factory uses: OfficeClaw's sidecar launchEnv only carries
        Track A keys, and ``pop_track_b_bare_from_environ`` removes the business
        mirror keys from ``os.environ``. Reading ``os.environ`` here would never
        see the model endpoint in production.
        """
        if self.api_base:
            return self.api_base
        for key in ("API_BASE", "OPENAI_BASE_URL", "OPENAI_API_BASE"):
            value = str(read_env(key, "") or "").strip()
            if value:
                return value
        return ""

    def _is_platform_gateway(self) -> bool:
        """Whether this rail serves the platform-managed Huawei MaaS gateway."""
        base = self._resolve_api_base().lower()
        if any(marker in base for marker in _PLATFORM_MAAS_BASE_MARKERS):
            return True
        # Same fallback as llm_sse_patch._is_huawei_maas_api_base: some
        # deployments use a modelarts hostname that does not carry "maas" in
        # the domain suffix.
        return "modelarts" in base and "maas" in base

    @staticmethod
    def _is_auth_401(exc: BaseException | None) -> bool:
        """Match an ``AuthenticationError`` (or a wrapper whose cause is one).

        Classification is type-based: 403 is ``PermissionDeniedError`` and must
        stay non-retryable (re-login, not retry). The check walks the cause chain
        because agent-core wraps the SDK error in a ``FrameworkError`` whose own
        type name is not ``AuthenticationError``.
        """
        if exc is None:
            return False
        seen: set[int] = set()
        current: BaseException | None = exc
        while current is not None and id(current) not in seen:
            if isinstance(current, asyncio.CancelledError):
                return False
            seen.add(id(current))
            try:
                status = getattr(current, "status_code", None)
                if status is None:
                    status = getattr(current, "status", None)
                type_name = type(current).__name__.lower()
                is_401 = status == 401 or str(status) == "401"
            except Exception as inspect_exc:  # noqa: BLE001 - a broken exception must not mask the model error
                logger.debug(
                    "[NotifyingLLMRetryRail] auth 401 inspection failed: %s",
                    inspect_exc,
                )
                return False
            is_auth_type = (
                isinstance(current, _OpenAIAuthenticationError)
                if _OpenAIAuthenticationError is not None
                else "authenticationerror" in type_name
            )
            if is_auth_type and is_401:
                return True
            current = current.__cause__ or current.__context__
        return False

    def _is_platform_auth_transient(self, exc: BaseException | None) -> bool:
        return self._is_platform_gateway() and self._is_auth_401(exc)

    def _max_retries_for(self, reason: str) -> int:
        if reason == "auth_transient":
            return self.auth_transient_max_retries
        return self.max_retries

    def _delay_for(self, reason: str, count: int) -> float:
        if reason == "auth_transient":
            schedule = self.auth_transient_backoff_seconds
            if not schedule:
                return 0.0
            return schedule[min(count, len(schedule) - 1)]
        return self._apply_backoff_jitter(self.backoff_delay(count))

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        """Reset per-ctx retry budgets at the start of each call/invoke."""
        ctx.extra.pop("_llm_timeout_wait", None)
        ctx.extra[_RETRY_COUNTS_KEY] = {
            "repeat": 0,
            "stream_timeout": 0,
            "transient_invoke": 0,
            "auth_transient": 0,
        }
        await super().before_invoke(ctx)

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        """记下模型调用开始时的两个时钟读数，供休眠识别使用。"""
        ctx.extra[_SUSPEND_MARK_KEY] = _suspend_clocks()
        await super().before_model_call(ctx)

    @staticmethod
    def _host_suspended_in_model_call(ctx: AgentCallbackContext) -> bool:
        """这通模型调用期间宿主是否休眠过。"""
        suspended = _host_suspended_seconds(ctx.extra.get(_SUSPEND_MARK_KEY))
        return suspended >= _HOST_SUSPEND_GAP_SECONDS

    async def after_model_call(self, ctx: AgentCallbackContext) -> None:
        """A completed model call ends the failure streak for this ctx."""
        await super().after_model_call(ctx)
        if ctx.exception is None:
            ctx.extra.pop("_llm_timeout_wait", None)
            ctx.extra[_RETRY_COUNTS_KEY] = dict.fromkeys(_COUNT_ATTRS, 0)

    def _retry_counts(self, ctx: AgentCallbackContext) -> dict[str, int]:
        counts = ctx.extra.get(_RETRY_COUNTS_KEY)
        if not isinstance(counts, dict):
            counts = {
                "repeat": 0,
                "stream_timeout": 0,
                "transient_invoke": 0,
                "auth_transient": 0,
            }
            ctx.extra[_RETRY_COUNTS_KEY] = counts
        for key in _COUNT_ATTRS:
            raw = counts.get(key, 0)
            try:
                counts[key] = int(raw or 0)
            except (TypeError, ValueError):
                counts[key] = 0
        return counts

    async def on_model_exception(self, ctx: AgentCallbackContext) -> None:
        reason: str | None = None
        if self._is_repeat_exception(ctx.exception):
            reason = "repeat"
        elif self._is_stream_timeout_exception(ctx.exception):
            reason = "stream_timeout"
        elif self._is_platform_auth_transient(ctx.exception):
            # Platform MaaS 401 is a transient gateway rejection of a still-valid
            # key (new-plan entitlement propagation). Retry it on its own budget;
            # third-party 401s never reach here because the gateway gate fails.
            reason = "auth_transient"
        elif self.retry_transient_invoke_errors and self._looks_like_transient_invoke(
            ctx.exception
        ):
            reason = "transient_invoke"
        if reason is None:
            return

        will_retry, attempt, max_attempts, delay = self._peek_retry(ctx, reason)
        details = _timeout_details(ctx.exception) if reason in ("stream_timeout", "transient_invoke") else {}
        if details:
            # 首包超时"已等满阈值就不重试"的前提是时间真花在等模型上；宿主休眠
            # 占满了 elapsed，这通调用并没有等到模型，照常重试。
            suspended = self._host_suspended_in_model_call(ctx)
            if suspended:
                logger.warning(
                    "[NotifyingLLMRetryRail] host suspended during model call; "
                    "retrying %s timeout despite reported elapsed: %r",
                    reason,
                    ctx.exception,
                )
            will_retry = will_retry and (suspended or not first_chunk_deadline_reached(details))
            details["retry_count"] = self._retry_counts(ctx)[reason]
            waited = ctx.extra.get("_llm_timeout_wait", 0)
            elapsed = 0 if suspended else details.get("elapsed_seconds")
            if isinstance(elapsed, (int, float)):
                waited += elapsed
                details["cumulative_wait_seconds"] = round(waited, 3)
            if will_retry:
                ctx.extra["_llm_timeout_wait"] = waited + delay
            else:
                ctx.extra.pop("_llm_timeout_wait", None)

        if will_retry and self.notify_user_on_retry:
            await self._emit_retry_notification(ctx, reason, attempt, max_attempts, delay)
        elif (
            not will_retry
            and self.notify_user_on_exhausted
            and reason != "auth_transient"
        ):
            # auth_transient exhaustion must propagate unchanged so relay-claw
            # can attribute OA.05002008 with the "retry later" copy. Writing a
            # generic retry-exhausted error here would race that terminal copy.
            await self._emit_retry_exhausted(ctx, reason, ctx.exception, details)

        self._request_retry_or_reset(ctx, reason, delay=delay, will_retry=will_retry)

    def _apply_backoff_jitter(self, delay: float) -> float:
        """Jitter only the auto-generated schedule; explicit caller values stay exact."""
        if self._backoff_generated and delay > 0:
            return delay * random.uniform(*_BACKOFF_JITTER_RANGE)
        return delay

    def _request_retry_or_reset(
        self,
        ctx: AgentCallbackContext,
        reason: str,
        delay: float | None = None,
        *,
        will_retry: bool = True,
    ) -> None:
        counts = self._retry_counts(ctx)
        count = counts.get(reason, 0)
        attr = _COUNT_ATTRS.get(reason)
        max_retries = self._max_retries_for(reason)
        if will_retry and count < max_retries:
            if delay is None:
                delay = self._delay_for(reason, count)
            counts[reason] = count + 1
            if attr is not None:
                setattr(self, attr, counts[reason])
            logger.warning(
                "[NotifyingLLMRetryRail] retrying model call after %s "
                "(%d/%d) after %.2fs backoff: %r",
                reason,
                counts[reason],
                max_retries,
                delay,
                ctx.exception,
            )
            ctx.request_retry(delay_seconds=delay)
            return

        counts[reason] = 0
        if attr is not None:
            setattr(self, attr, 0)
        if reason == "auth_transient":
            logger.warning(
                "[NotifyingLLMRetryRail] auth_transient retries exhausted; "
                "propagating for platform attribution: %r",
                ctx.exception,
            )

    def _peek_retry(
        self, ctx: AgentCallbackContext, reason: str
    ) -> tuple[bool, int, int, float]:
        """Return ``(will_retry, attempt_number, max_attempts, delay_seconds)``."""
        count = self._retry_counts(ctx).get(reason, 0)
        max_retries = self._max_retries_for(reason)
        if count < max_retries:
            delay = self._delay_for(reason, count)
            return True, count + 1, max_retries, delay
        return False, count, max_retries, 0.0

    @staticmethod
    async def _emit_retry_notification(
        ctx: AgentCallbackContext,
        reason: str,
        attempt: int,
        max_attempts: int,
        delay: float,
    ) -> None:
        session = ctx.session
        if session is None or not hasattr(session, "write_stream"):
            return

        label = _REASON_LABELS.get(reason, reason)
        message = (
            f"\n\n⚠️ 模型调用异常 [{label}]，"
            f"将在 {delay:.1f} 秒后进行第 {attempt}/{max_attempts} 次重试..."
        )
        try:
            await session.write_stream(
                OutputSchema(
                    type="retry_notification",
                    index=999,
                    payload={
                        "output": {
                            "output": message,
                            "result_type": "text",
                        },
                        "reason": reason,
                        "attempt": attempt,
                        "max_attempts": max_attempts,
                        "delay_seconds": delay,
                    },
                )
            )
        except Exception as exc:
            logger.warning(
                "[NotifyingLLMRetryRail] retry notification failed: %s",
                exc,
            )

    @staticmethod
    async def _emit_retry_exhausted(
        ctx: AgentCallbackContext,
        reason: str,
        exc: BaseException | None,
        details: dict[str, Any] | None = None,
    ) -> None:
        session = ctx.session
        if session is None or not hasattr(session, "write_stream"):
            return

        label = _REASON_LABELS.get(reason, reason)
        detail = str(exc) if exc is not None else "unknown error"
        message = f"模型调用失败 [{label}]，已用尽自动重试：{detail}"
        if details and details.get("stage") == "first_chunk":
            message = f"模型首包等待超时，请稍后重试。{detail}"
        code = None
        if details and details.get("stage") in ("first_chunk", "idle_chunk", "request"):
            code = f"llm_{details['stage']}_timeout"
        elif reason == "repeat":
            code = "model_repeated_output"
        else:
            code = "llm_retry_exhausted"
        try:
            await session.write_stream(
                OutputSchema(
                    type="error",
                    index=999,
                    payload={
                        "error": message,
                        "code": code,
                        "error_type": "llm_retry_exhausted",
                        **({"error_details": details} if details else {}),
                        "reason": reason,
                    },
                )
            )
        except Exception as write_exc:
            logger.warning(
                "[NotifyingLLMRetryRail] retry exhaustion notification failed: %s",
                write_exc,
            )


class TeamMemberNotifyingLLMRetryRail(NotifyingLLMRetryRail):
    """Retry the observed async-stream 404 transport error only for team members."""

    @classmethod
    def _looks_like_transient_invoke(cls, exc: BaseException | None) -> bool:
        if super()._looks_like_transient_invoke(exc):
            return True
        message = str(exc or "").lower()
        return all(marker in message for marker in _MEMBER_NETWORK_404_MARKERS)


__all__ = ["NotifyingLLMRetryRail", "TeamMemberNotifyingLLMRetryRail"]
