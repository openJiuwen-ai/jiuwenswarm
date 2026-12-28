# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""MultimodalImageRail 在模型网关无法拉取历史图片临时 URL 时的降级重试。

回归焦点：上下文携带历史图片（base64 data URL），模型网关转存为带安全令牌的临时
URL 后跨请求复用；某轮网关拉取该 URL 返回 400
``Failed to get image content from URL … please check the input url``，整轮 0 chunk
失败。``on_model_exception`` 应识别该错误、摘除历史图片块并 ``request_retry(0)``
用纯文本窗口重发一次；同一 ctx 只降级一次，且不写图片内容安全黑名单。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from jiuwenswarm.agents.harness.common.rails.multimodal_image_rail import (
    _IMAGE_URL_UNREACHABLE_STRIPPED_EXTRA_KEY,
    MultimodalImageRail,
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


def _reference_image_message() -> dict[str, Any]:
    return {
        "role": "user",
        "content": [
            {
                "type": "text",
                "text": "[image #1] path=/tmp/a.png filename=a.png mime=image/png size=12",
            },
            {"type": "text", "text": "[image #1 attached]"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ],
    }


def _read_file_image_message() -> dict[str, Any]:
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": "Image loaded from read_file: /tmp/b.png"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,BBBB"}},
        ],
    }


def _url_unreachable_error() -> Exception:
    from openjiuwen.core.common.exception.codes import StatusCode
    from openjiuwen.core.common.exception.errors import build_error

    exc = build_error(
        StatusCode.MODEL_CALL_FAILED,
        error_msg=(
            "openAI API async stream error: BadRequestError: Error code: 400 - "
            "Bad request,InvalidParamException: Failed to get image content from URL "
            "https://example.invalid/fg-converter/abc.png?x-obs-security-token=tok, "
            "please check the input url."
        ),
    )
    exc.__cause__ = Exception("Error code: 400")  # type: ignore[attr-defined]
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


def test_on_model_exception_url_unreachable_strips_images_and_retries_once() -> None:
    messages = [_reference_image_message(), _read_file_image_message()]
    ctx, retries = _ctx(messages, exception=_url_unreachable_error())
    rail = MultimodalImageRail(enable_image_multimodal=True)

    asyncio.run(rail.on_model_exception(ctx))

    assert retries == [0.0]
    assert not any(_has_image_block(message) for message in messages)
    assert "[image #1 omitted: image url unreachable]" in _texts(messages[0])
    # read_file 注入的图保留路径说明行，像素块换成省略说明。
    assert "Image loaded from read_file: /tmp/b.png" in _texts(messages[1])
    assert "[image omitted: image url unreachable]" in _texts(messages[1])


def test_on_model_exception_url_unreachable_retries_only_once() -> None:
    messages = [_reference_image_message()]
    ctx, retries = _ctx(messages, exception=_url_unreachable_error())
    rail = MultimodalImageRail(enable_image_multimodal=True)

    asyncio.run(rail.on_model_exception(ctx))
    assert len(retries) == 1
    assert not any(_has_image_block(message) for message in messages)

    # 重放"重试后模型又读到含图历史、再次命中 URL 不可达"：护栏必须拦下。
    messages[:] = [_reference_image_message()]
    asyncio.run(rail.on_model_exception(ctx))

    assert ctx.extra[_IMAGE_URL_UNREACHABLE_STRIPPED_EXTRA_KEY] is True
    assert len(retries) == 1
    assert _has_image_block(messages[0])


def test_on_model_exception_url_unreachable_no_images_no_retry() -> None:
    messages = [{"role": "user", "content": [{"type": "text", "text": "plain text"}]}]
    ctx, retries = _ctx(messages, exception=_url_unreachable_error())
    rail = MultimodalImageRail(enable_image_multimodal=True)

    asyncio.run(rail.on_model_exception(ctx))

    assert retries == []
    assert _IMAGE_URL_UNREACHABLE_STRIPPED_EXTRA_KEY not in ctx.extra


def test_on_model_exception_url_unreachable_ignores_other_400() -> None:
    messages = [_reference_image_message()]
    ctx, retries = _ctx(
        messages,
        exception=Exception(
            "BadRequestError: Error code: 400 - Bad request: invalid model parameter"
        ),
    )
    rail = MultimodalImageRail(enable_image_multimodal=True)

    asyncio.run(rail.on_model_exception(ctx))

    assert retries == []
    assert _has_image_block(messages[0])
    assert _IMAGE_URL_UNREACHABLE_STRIPPED_EXTRA_KEY not in ctx.extra


def test_on_model_exception_url_unreachable_does_not_blacklist_unsafe() -> None:
    messages = [_reference_image_message()]
    ctx, retries = _ctx(messages, exception=_url_unreachable_error())
    rail = MultimodalImageRail(enable_image_multimodal=True)

    asyncio.run(rail.on_model_exception(ctx))

    assert retries == [0.0]
    assert not unsafe_image_paths(ctx=ctx)
    assert ctx.extra.get(UNSAFE_IMAGE_PATHS_KEY) in (None, [])
