# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


VALID_A2UI_RESPONSE = """<a2ui-json>
[
  {
    "beginRendering": {
      "surfaceId": "default",
      "root": "root"
    }
  },
  {
    "surfaceUpdate": {
      "surfaceId": "default",
      "components": [
        {
          "id": "root",
          "component": {
            "Text": {
              "text": {
                "literalString": "Valid repaired UI"
              }
            }
          }
        }
      ]
    }
  }
]
</a2ui-json>"""

UNTAGGED_A2UI_LIKE_RESPONSE = """beginRendering

Email summary:

- Found 5 messages from openjiuwen
- 1 message needs a reply
"""


INVALID_A2UI_RESPONSE = """Here is the UI.
<a2ui-json>
[
  {
    "type": "beginRendering",
    "version": "0.8"
  }
]
</a2ui-json>"""


@pytest.mark.asyncio
async def test_a2ui_finalizer_repairs_invalid_tagged_response():
    from jiuwenswarm.server.runtime.a2ui.runtime.finalizer import A2UIResponseFinalizer

    prompts = []

    async def repair_call(prompt: str):
        prompts.append(prompt)
        return SimpleNamespace(content=VALID_A2UI_RESPONSE)

    result = await A2UIResponseFinalizer().finalize(
        INVALID_A2UI_RESPONSE,
        user_query="生成库存展示界面",
        request_id="req-finalizer-repair",
        repair_call=repair_call,
    )

    assert result == VALID_A2UI_RESPONSE
    assert len(prompts) == 1
    assert "生成库存展示界面" in prompts[0]
    assert "A2UI 0.8" in prompts[0]


@pytest.mark.asyncio
async def test_a2ui_finalizer_repairs_untagged_a2ui_like_response():
    from jiuwenswarm.server.runtime.a2ui.runtime.finalizer import A2UIResponseFinalizer

    prompts = []

    async def repair_call(prompt: str):
        prompts.append(prompt)
        return SimpleNamespace(content=VALID_A2UI_RESPONSE)

    result = await A2UIResponseFinalizer().finalize(
        UNTAGGED_A2UI_LIKE_RESPONSE,
        user_query="summarize openjiuwen email and confirm reply",
        request_id="req-finalizer-untagged-repair",
        repair_call=repair_call,
    )

    assert result == VALID_A2UI_RESPONSE
    assert len(prompts) == 1
    assert "A2UI tags" in prompts[0]
    assert "beginRendering" in prompts[0]


@pytest.mark.asyncio
async def test_a2ui_finalizer_falls_back_after_failed_repairs():
    from jiuwenswarm.server.runtime.a2ui.runtime.finalizer import A2UIResponseFinalizer

    async def repair_call(prompt: str):
        return SimpleNamespace(content=INVALID_A2UI_RESPONSE)

    result = await A2UIResponseFinalizer().finalize(
        INVALID_A2UI_RESPONSE,
        user_query="生成库存展示界面",
        request_id="req-finalizer-fallback",
        repair_call=repair_call,
    )

    assert "<a2ui-json>" not in result
    assert "A2UI 界面生成失败" not in result
    assert result == "Here is the UI."


@pytest.mark.asyncio
async def test_a2ui_finalizer_leaves_plain_text_untouched():
    from jiuwenswarm.server.runtime.a2ui.runtime.finalizer import A2UIResponseFinalizer

    async def repair_call(prompt: str):
        raise AssertionError("plain text must not trigger repair")

    result = await A2UIResponseFinalizer().finalize(
        "plain answer",
        user_query="你好",
        request_id="req-finalizer-plain",
        repair_call=repair_call,
    )

    assert result == "plain answer"


@pytest.mark.asyncio
async def test_a2ui_finalizer_treats_none_repair_as_failure_not_valid():
    """Returning None from repair_call (e.g. missing model) must fail repair instead of returning empty string."""
    from jiuwenswarm.server.runtime.a2ui.runtime.finalizer import A2UIResponseFinalizer

    calls = 0

    async def repair_call(prompt: str):
        nonlocal calls
        calls += 1
        _ = prompt
        return None

    result = await A2UIResponseFinalizer().finalize_result(
        INVALID_A2UI_RESPONSE,
        user_query="帮我设计一个用户注册表单",
        request_id="req-finalizer-none-repair",
        repair_call=repair_call,
    )

    assert calls == 1
    assert result.status == "repair_failed"
    assert result.content == "Here is the UI."


@pytest.mark.asyncio
async def test_a2ui_finalizer_accepts_valid_fenced_a2ui_response():
    """Valid markdown fenced ```a2ui-json blocks should pass validation without triggering repair."""
    from jiuwenswarm.server.runtime.a2ui.runtime.finalizer import A2UIResponseFinalizer

    fenced = (
        "注册表单设计如下，可直接交互填写。\n\n"
        "```a2ui-json\n"
        + VALID_A2UI_RESPONSE.removeprefix("<a2ui-json>\n").removesuffix("\n</a2ui-json>")
        + "\n```"
    )

    async def repair_call(prompt: str):
        raise AssertionError("valid fenced A2UI block must not trigger repair")

    result = await A2UIResponseFinalizer().finalize_result(
        fenced,
        user_query="帮我设计一个用户注册表单",
        request_id="req-finalizer-fenced-valid",
        repair_call=repair_call,
    )

    assert result.status == "valid"
    assert result.content == fenced


def test_parse_fenced_blocks_handles_preceding_non_a2ui_code_fence():
    """A closing ``` from an earlier code block must not swallow the opening of an A2UI fence."""
    from jiuwenswarm.server.runtime.a2ui.parser import parse_fenced_blocks

    raw_a2ui = VALID_A2UI_RESPONSE.removeprefix("<a2ui-json>\n").removesuffix("\n</a2ui-json>")
    content = (
        "示例代码：\n\n"
        "```python\n"
        "print(1)\n"
        "```\n\n"
        "说明：\n\n"
        "```a2ui-json\n"
        f"{raw_a2ui}\n"
        "```"
    )

    parts = parse_fenced_blocks(content)
    assert parts is not None
    assert [part.kind for part in parts] == ["text", "a2ui"]
    assert "print(1)" in (parts[0].text or "")
    assert len(parts[1].messages or []) == 2


def test_parse_fenced_blocks_ignores_empty_json_array_fence():
    """An empty JSON array in a markdown fence must not be treated as an A2UI block."""
    from jiuwenswarm.server.runtime.a2ui.parser import may_contain_a2ui_content, parse_fenced_blocks

    content = "空数组示例：\n\n```json\n[]\n```"

    assert parse_fenced_blocks(content) is None
    assert may_contain_a2ui_content(content) is False


@pytest.mark.asyncio
async def test_concurrent_repairs_use_only_live_session_models():
    from jiuwenswarm.server.runtime.a2ui.runtime.finalizer import A2UIResponseFinalizer
    from jiuwenswarm.server.runtime.agent_adapter.agent_adapters import make_a2ui_repair_call
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    router = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    router._is_session_scoped_adapter = False
    router._session_adapters = {}
    router._active_request_model = SimpleNamespace(invoke=AsyncMock())
    callbacks = {}
    for sid in ("alpha", "beta", "closed"):
        reply = VALID_A2UI_RESPONSE.replace("Valid repaired UI", sid)
        child = SimpleNamespace(repair_model_response=AsyncMock(return_value=reply))
        router._session_adapters[sid] = child
        callbacks[sid] = make_a2ui_repair_call(router, sid)
    closed = router._session_adapters.pop("closed")

    async def finalize(sid):
        return await A2UIResponseFinalizer().finalize(
            INVALID_A2UI_RESPONSE,
            user_query="render",
            request_id=sid,
            repair_call=callbacks[sid],
        )

    alpha, beta, expired = await asyncio.gather(*(finalize(sid) for sid in callbacks))
    assert alpha == VALID_A2UI_RESPONSE.replace("Valid repaired UI", "alpha")
    assert beta == VALID_A2UI_RESPONSE.replace("Valid repaired UI", "beta")
    assert "<a2ui-json>" not in expired
    closed.repair_model_response.assert_not_awaited()
    router._active_request_model.invoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_a2ui_direct_session_repair_preserves_cancellation():
    from jiuwenswarm.server.runtime.a2ui.runtime.finalizer import A2UIResponseFinalizer
    from jiuwenswarm.server.runtime.agent_adapter.agent_adapters import make_a2ui_repair_call

    session = SimpleNamespace(
        _is_session_scoped_adapter=True,
        _get_cached_session_adapter=lambda _sid: pytest.fail("already session scoped"),
        repair_model_response=AsyncMock(side_effect=asyncio.CancelledError),
    )
    with pytest.raises(asyncio.CancelledError):
        await A2UIResponseFinalizer().finalize(
            INVALID_A2UI_RESPONSE,
            user_query="render",
            request_id="cancelled",
            repair_call=make_a2ui_repair_call(session, "session"),
        )
    session.repair_model_response.assert_awaited_once()


@pytest.mark.asyncio
async def test_deep_adapter_repair_model_response_prefers_active_then_last_resolved_model():
    """repair_model_response should prefer _active_request_model and fall back to _last_resolved_model."""
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    invoked: list[tuple[str, str]] = []

    class _DummyModel:
        def __init__(self, tag: str) -> None:
            self.tag = tag

        async def invoke(self, messages, temperature=0):
            _ = temperature
            invoked.append((self.tag, messages[0].content))
            return SimpleNamespace(content=VALID_A2UI_RESPONSE)

    adapter = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    adapter._model = None  # pylint: disable=protected-access
    adapter._active_request_model = _DummyModel("active")  # pylint: disable=protected-access
    adapter._last_resolved_model = _DummyModel("last")  # pylint: disable=protected-access

    repaired_active = await adapter.repair_model_response("fix active")
    assert repaired_active == VALID_A2UI_RESPONSE

    adapter._active_request_model = None  # pylint: disable=protected-access
    repaired_last = await adapter.repair_model_response("fix last")
    assert repaired_last == VALID_A2UI_RESPONSE
    assert invoked == [("active", "fix active"), ("last", "fix last")]
