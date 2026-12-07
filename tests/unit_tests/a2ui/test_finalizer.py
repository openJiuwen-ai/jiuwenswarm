# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace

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


@pytest.mark.asyncio
async def test_deep_adapter_repair_model_response_uses_last_resolved_model():
    """repair_model_response should fall back to _active_request_model / _last_resolved_model when _model is None."""
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    invoked_prompts: list[str] = []

    class _DummyModel:
        async def invoke(self, messages, temperature=0):
            _ = temperature
            invoked_prompts.append(messages[0].content)
            return SimpleNamespace(content=VALID_A2UI_RESPONSE)

    adapter = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    adapter._model = None  # pylint: disable=protected-access
    adapter._active_request_model = None  # pylint: disable=protected-access
    adapter._last_resolved_model = _DummyModel()  # pylint: disable=protected-access

    repaired = await adapter.repair_model_response("fix this a2ui")

    assert repaired == VALID_A2UI_RESPONSE
    assert invoked_prompts == ["fix this a2ui"]
