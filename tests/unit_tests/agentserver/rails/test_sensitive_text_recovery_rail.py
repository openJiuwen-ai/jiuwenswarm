# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SensitiveTextRecoveryRail 行为测试。

问题单 2026-12-25(会话 ``deb58661``):主模型调用携带大段网页抓取内容
(DeepResearch 报告节选等)被云上网关以
``403 - Input text may contain sensitive information`` 整请求拒绝,且敏感
文本已在持久化历史里,每轮重发同一历史持续 403。本 rail 对文本形态的
敏感拒绝做恰好一次恢复:裁剪超长 assistant/tool 文本 → request_retry(0);
重试仍被拒时护栏命中交上层降级。
"""

from __future__ import annotations

from typing import Any

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage, ToolMessage

from jiuwenswarm.agents.harness.common.rails import (
    sensitive_text_recovery_rail as rail_module,
)
from jiuwenswarm.agents.harness.common.rails.sensitive_text_recovery_rail import (
    SensitiveTextRecoveryRail,
)

_TEXT_403 = (
    "PermissionDeniedError: Error code: 403 - Input text may contain sensitive "
    "information. Modify the request and try again."
)
_IMAGE_403 = (
    "PermissionDeniedError: Error code: 403 - Input image may contain sensitive "
    "information."
)


class _FakeContext:
    def __init__(self, messages: list[Any]) -> None:
        self._messages = messages

    def get_messages(self) -> list[Any]:
        return self._messages


class _FakeCtx:
    def __init__(
        self,
        exception: Any,
        messages: list[Any],
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.exception = exception
        self.extra = extra if extra is not None else {}
        self.context = _FakeContext(messages)
        self.retry_calls: list[int] = []

    def request_retry(self, delay_seconds: int = 0) -> None:
        self.retry_calls.append(delay_seconds)


@pytest.mark.asyncio
async def test_text_403_trims_oversize_history_and_retries_once() -> None:
    big_reply = "A" * 8000
    messages: list[Any] = [
        AssistantMessage(content=big_reply),
        ToolMessage(content="short tool result", tool_call_id="call-1"),
    ]
    ctx = _FakeCtx(_TEXT_403, messages)

    await SensitiveTextRecoveryRail().on_model_exception(ctx)

    assert ctx.retry_calls == [0]
    trimmed = messages[0].content
    assert trimmed.startswith("A" * 800)
    assert trimmed.endswith("A" * 200)
    assert "已按内容安全要求裁剪" in trimmed
    assert len(trimmed) < len(big_reply)
    # 短内容不动
    assert messages[1].content == "short tool result"
    # 护栏已置位
    assert ctx.extra[rail_module._GUARD_EXTRA_KEY] is True


@pytest.mark.asyncio
async def test_second_text_403_hits_guard_and_skips_retry() -> None:
    messages: list[Any] = [AssistantMessage(content="B" * 8000)]
    ctx = _FakeCtx(_TEXT_403, messages)
    rail = SensitiveTextRecoveryRail()

    await rail.on_model_exception(ctx)
    assert ctx.retry_calls == [0]

    await rail.on_model_exception(ctx)
    assert ctx.retry_calls == [0]  # 护栏命中,不再重试


@pytest.mark.asyncio
async def test_image_403_is_not_handled() -> None:
    """图片形态交给 MultimodalImageRail,本 rail 不接管。"""
    messages: list[Any] = [AssistantMessage(content="C" * 8000)]
    ctx = _FakeCtx(_IMAGE_403, messages)

    await SensitiveTextRecoveryRail().on_model_exception(ctx)

    assert ctx.retry_calls == []
    assert messages[0].content == "C" * 8000
    assert ctx.extra == {}


@pytest.mark.asyncio
async def test_no_oversize_carrier_skips_retry() -> None:
    """无可裁载体(全部短消息):不空跑一次重试,交上层降级。"""
    messages: list[Any] = [
        AssistantMessage(content="short"),
        ToolMessage(content="also short", tool_call_id="call-1"),
    ]
    ctx = _FakeCtx(_TEXT_403, messages)

    await SensitiveTextRecoveryRail().on_model_exception(ctx)

    assert ctx.retry_calls == []
    assert messages[0].content == "short"


@pytest.mark.asyncio
async def test_user_messages_are_not_trimmed() -> None:
    """只裁 assistant/tool 载体;user 消息(用户原话)不裁剪。"""

    class _UserMessage:
        role = "user"
        content = "U" * 8000

    messages: list[Any] = [_UserMessage()]
    ctx = _FakeCtx(_TEXT_403, messages)

    await SensitiveTextRecoveryRail().on_model_exception(ctx)

    assert ctx.retry_calls == []
    assert messages[0].content == "U" * 8000


@pytest.mark.asyncio
async def test_unrelated_exception_is_ignored() -> None:
    messages: list[Any] = [AssistantMessage(content="D" * 8000)]
    ctx = _FakeCtx(RuntimeError("connection reset"), messages)

    await SensitiveTextRecoveryRail().on_model_exception(ctx)

    assert ctx.retry_calls == []
    assert messages[0].content == "D" * 8000


@pytest.mark.asyncio
async def test_kill_switch_disables_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    messages: list[Any] = [AssistantMessage(content="E" * 8000)]
    ctx = _FakeCtx(_TEXT_403, messages)
    monkeypatch.setenv("DEEPRESEARCH_SENSITIVE_TEXT_RECOVERY", "0")

    await SensitiveTextRecoveryRail().on_model_exception(ctx)

    assert ctx.retry_calls == []
    assert messages[0].content == "E" * 8000


@pytest.mark.asyncio
async def test_trim_respects_configured_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """回看窗口外的超长消息不裁剪(monkeypatch 扫描窗=1 验证参数生效)。"""
    old = AssistantMessage(content="F" * 8000)
    recent = AssistantMessage(content="G" * 8000)
    messages: list[Any] = [old, recent]
    ctx = _FakeCtx(_TEXT_403, messages)
    monkeypatch.setattr(rail_module, "_TRIM_SCAN_MESSAGES", 1)

    await SensitiveTextRecoveryRail().on_model_exception(ctx)

    assert ctx.retry_calls == [0]
    assert old.content == "F" * 8000          # 窗口外:不裁
    assert recent.content != "G" * 8000       # 窗口内:裁剪
