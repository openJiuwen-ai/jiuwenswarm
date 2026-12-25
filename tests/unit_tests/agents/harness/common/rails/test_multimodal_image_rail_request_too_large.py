# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""MultimodalImageRail 在图片请求体被网关拒绝（413）时的降级重试。

回归焦点（OfficeAce 2026-12-01 ``E-1201-1113-c19e``）：``read_file`` 一次读入 9 张
1600x900 PNG，8 张随请求发出，base64 后约 16MB 的请求被模型网关以 ``413 Request
Entity Too Large`` 拒绝。agent-core 把上游异常包成 ``[181001] model call failed,
reason: openAI API async stream error: APIStatusError: Error code: 413``——``status_code``
在包装时丢失，``ContextOverflowRecoveryRail``（只认 ``status_code == 413``）与
``NotifyingLLMRetryRail``（只认三类瞬时错误）都不接管；图片留在历史里，用户每次
重试都原样重放同一批图片，5/5 全部 413。

修复口径：``on_model_exception`` 按**异常链上的状态码**识别 413（不按错误文本），摘除
本轮窗口的全部图片块后 ``request_retry(0)`` 用纯文本重发一次。与 image_url unsafe 降级
共用"同一 ctx 只降级一次"护栏，但**不写** unsafe 黑名单——图片本身没有问题，只是太多
太大，重试后模型仍可分批 ``read_file``。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from jiuwenswarm.agents.harness.common.rails.multimodal_image_rail import (
    _REQUEST_TOO_LARGE_STRIPPED_EXTRA_KEY,
    MultimodalImageRail,
    is_request_too_large_error,
)
from jiuwenswarm.agents.harness.common.rails.multimodal_image_state import (
    UNSAFE_IMAGE_PATHS_KEY,
    unsafe_image_paths,
)


class _FakeContext:
    def __init__(self, messages: list[dict[str, Any]]) -> None:
        self.messages = messages

    def get_messages(self) -> list[dict[str, Any]]:
        return self.messages


def _ctx(messages: list[dict[str, Any]], exception: Exception | None):
    retries: list[float] = []
    ctx = SimpleNamespace(
        exception=exception,
        extra={},
        context=_FakeContext(messages),
        inputs=SimpleNamespace(messages=list(messages)),
        request_retry=lambda delay_seconds: retries.append(delay_seconds),
    )
    return ctx, retries


def _read_file_image_message(index: int) -> dict[str, Any]:
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": f"Image loaded from read_file: /ws/render/slide_{index:02d}.png"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{'AAAA' * index}"}},
        ],
    }


def _wrapped_413() -> Exception:
    """按 agent-core 的真实包装方式构造 181001：原始异常挂在 ``__cause__`` 上。

    直接用 agent-core 的 ``build_error``，而不是手写一个 Exception：包装细节（外层不带
    ``status_code``、``from e`` 保留原因）是本修复依赖的前提，用真实实现才能在
    agent-core 改动包装方式时第一时间暴露。
    """

    from openjiuwen.core.common.exception.codes import StatusCode
    from openjiuwen.core.common.exception.errors import build_error

    class _APIStatusError(Exception):
        status_code = 413

    exc = build_error(
        StatusCode.MODEL_CALL_FAILED,
        error_msg="openAI API async stream error: APIStatusError: Error code: 413",
    )
    exc.__cause__ = _APIStatusError("Error code: 413")  # type: ignore[attr-defined]
    return exc


def _texts(message: dict[str, Any]) -> list[str]:
    return [
        str(part["text"])
        for part in message["content"]
        if isinstance(part, dict) and "text" in part
    ]


def _has_image_block(message: dict[str, Any]) -> bool:
    return any(
        isinstance(part, dict) and part.get("type") == "image_url"
        for part in message["content"]
    )


def test_is_request_too_large_error_matches_wrapped_413() -> None:
    """外层 181001 自身没有 status_code，状态码在 ``__cause__`` 上。"""

    exc = _wrapped_413()
    assert getattr(exc, "status_code", None) is None
    assert is_request_too_large_error(exc) is True


def test_is_request_too_large_error_matches_status_code_on_cause() -> None:
    class _APIStatusError(Exception):
        status_code = 413

    exc = Exception("some opaque wrapper")
    exc.__cause__ = _APIStatusError("Error code: 413")  # type: ignore[attr-defined]

    assert is_request_too_large_error(exc) is True


def test_is_request_too_large_error_ignores_error_text() -> None:
    """只认状态码，不认错误文本：文本里写着 413 但链上没有状态码，不算请求体超限。

    错误文本是各上游自己写的措辞，按文本匹配既容易误伤别的错误，也等于在
    jiuwenswarm 里理解某一家服务的文案。
    """

    assert is_request_too_large_error(Exception("Error code: 413")) is False
    assert is_request_too_large_error(Exception("413 Request Entity Too Large")) is False
    assert is_request_too_large_error(Exception("request entity too large")) is False


def test_is_request_too_large_error_rejects_other_status_codes() -> None:
    class _Status(Exception):
        status_code = 400

    exc = Exception("Error code: 413")
    exc.__cause__ = _Status("Error code: 400")  # type: ignore[attr-defined]

    # 文本说 413、状态码是 400：以状态码为准。
    assert is_request_too_large_error(exc) is False
    assert is_request_too_large_error(Exception("the content of image_url.url field is unsafe")) is False


def test_on_model_exception_strips_images_and_retries_once_on_413() -> None:
    messages = [_read_file_image_message(index) for index in range(1, 4)]
    ctx, retries = _ctx(messages, exception=_wrapped_413())
    rail = MultimodalImageRail(enable_image_multimodal=True)

    asyncio.run(rail.on_model_exception(ctx))

    assert retries == [0.0]
    assert not any(_has_image_block(message) for message in messages)
    # 路径说明行保留：模型据此知道哪些图还没看，可以分批重读。
    for index, message in enumerate(messages, start=1):
        assert f"Image loaded from read_file: /ws/render/slide_{index:02d}.png" in _texts(message)
        assert "[image omitted: request too large]" in _texts(message)


def test_on_model_exception_413_does_not_blacklist_images() -> None:
    """413 不是图片内容问题：不写 unsafe 黑名单，重试后模型仍可分批重读同一批图。"""

    messages = [_read_file_image_message(1)]
    ctx, retries = _ctx(messages, exception=_wrapped_413())
    rail = MultimodalImageRail(enable_image_multimodal=True)

    asyncio.run(rail.on_model_exception(ctx))

    assert retries == [0.0]
    assert not unsafe_image_paths(ctx=ctx)
    assert ctx.extra.get(UNSAFE_IMAGE_PATHS_KEY) in (None, [])


def test_on_model_exception_413_retries_only_once() -> None:
    """同一 ctx 第二次 413 不再重试：由"只降级一次"护栏拦住，而不是因为窗口里没图。

    第一次调用会就地摘掉全部图片块，若直接再调一次，走进的是"窗口无图 → 早退"分支，
    与护栏无关——护栏被整段删掉用例照样通过。所以第二次调用前把图片放回窗口，
    让它**只能**被护栏拦下。
    """

    messages = [_read_file_image_message(1)]
    ctx, retries = _ctx(messages, exception=_wrapped_413())
    rail = MultimodalImageRail(enable_image_multimodal=True)

    asyncio.run(rail.on_model_exception(ctx))
    assert len(retries) == 1
    assert not any(_has_image_block(message) for message in messages)

    # 重放"重试后模型又读入了图片、再次 413"：窗口里重新有图。
    messages[:] = [_read_file_image_message(1)]
    asyncio.run(rail.on_model_exception(ctx))

    # 三条断言各挡一条回退路径：护栏标志被摘（这里红）、护栏没生效仍摘图（第三条红）、
    # 护栏失效导致二次重试（第二条红）。行为断言是主判据，标志断言只是把"护栏已置位"
    # 这一前提也钉住。
    assert ctx.extra[_REQUEST_TOO_LARGE_STRIPPED_EXTRA_KEY] is True, "降级标记应已置位"
    assert len(retries) == 1, "护栏已置位，第二次 413 不得再次摘图重试"
    assert _has_image_block(messages[0]), "护栏拦下后不应再动窗口里的图片"


def test_on_model_exception_ignores_413_without_images() -> None:
    """窗口里没有图片时 413 与图片无关（例如超大文本工具结果）：不重试，交上层处理。"""

    messages = [{"role": "user", "content": [{"type": "text", "text": "plain text"}]}]
    ctx, retries = _ctx(messages, exception=_wrapped_413())
    rail = MultimodalImageRail(enable_image_multimodal=True)

    asyncio.run(rail.on_model_exception(ctx))

    assert retries == []


def test_on_model_exception_413_does_not_mutate_producer_error_code() -> None:
    """413 降级不得覆盖 agent-core BaseError 的数值 code/状态契约。"""

    from jiuwenswarm.server.utils.stream_utils import (
        build_chat_error_event,
        default_internal_error_code,
    )

    exc = _wrapped_413()
    original_code = exc.code
    original_status = exc.status
    original_str = str(exc)
    original_dict = exc.to_dict()
    messages = [_read_file_image_message(1)]
    ctx, retries = _ctx(messages, exception=exc)
    rail = MultimodalImageRail(enable_image_multimodal=True)

    asyncio.run(rail.on_model_exception(ctx))

    assert retries == [0.0]
    assert exc.code == original_code
    assert isinstance(exc.code, int)
    assert exc.status == original_status
    assert str(exc) == original_str
    assert exc.to_dict() == original_dict
    event = build_chat_error_event(
        exc,
        str(exc),
        default_code=default_internal_error_code(str(exc)),
    )
    assert event["code"] == "request_too_large"
