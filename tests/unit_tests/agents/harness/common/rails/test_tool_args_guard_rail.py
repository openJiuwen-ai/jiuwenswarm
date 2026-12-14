# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""回归：工具参数 JSON 守卫 + 失败指纹去易变键。契约见 B_22。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common.rails.progressive_tool_rail import (
    ProgressiveToolRail,
    _strip_volatile_arguments,
)
from jiuwenswarm.agents.harness.common.rails.tool_args_guard_rail import (
    ToolArgsGuardRail,
    _shape_signature,
)
from jiuwenswarm.agents.harness.common.skip_tool_compat import was_skipped

# 现场指纹：转义滑层残片（``\"`` 留在结构键位置），两次仅 requestId 不同。
BAD_1 = (
    '{"ops": [{"op": "setText", "target": {"slide": "s_1", "el\\": \\"e_9\\"}, ": "}, '
    '{"}}], "requestId": "sgy-p02-toc-01", "unit": "canvas_px"}'
)
BAD_2 = BAD_1.replace("toc-01", "toc-02")


class _FakeToolCall:
    def __init__(self, name: str, arguments, call_id: str = "tc-1") -> None:
        self.name = name
        self.arguments = arguments
        self.id = call_id


class _FakeInputs:
    def __init__(self, tool_call) -> None:
        self.tool_call = tool_call
        self.tool_name = tool_call.name if tool_call else ""
        self.tool_args = tool_call.arguments if tool_call else None
        self.tool_result = None
        self.tool_msg = None


class _FakeCtx:
    def __init__(self, tool_call) -> None:
        self.inputs = _FakeInputs(tool_call)
        self.session = SimpleNamespace(session_id="sess-1")
        self.extra: dict = {}


def _config(payload: dict) -> dict:
    return {"execution_guard": {"tool_args_guard": payload}}


@pytest.fixture
def guard(monkeypatch: pytest.MonkeyPatch) -> ToolArgsGuardRail:
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config", lambda: _config({"enabled": True})
    )
    return ToolArgsGuardRail()


def test_valid_json_passes_untouched(guard: ToolArgsGuardRail) -> None:
    import asyncio

    ctx = _FakeCtx(_FakeToolCall("apply_ops", '{"ops": [{"op": "setText"}]}'))
    asyncio.run(guard.before_tool_call(ctx))
    assert ctx.inputs.tool_call.arguments == '{"ops": [{"op": "setText"}]}'
    assert not was_skipped(ctx)
    assert ctx.inputs.tool_result is None


def test_valid_non_object_json_always_passes(guard: ToolArgsGuardRail) -> None:
    """合法 JSON 数组/字符串不是守卫职责：同形态调用两次都不得拒绝。"""
    import asyncio

    for _ in range(2):
        ctx = _FakeCtx(_FakeToolCall("some_tool", '[{"page": 1}]'))
        asyncio.run(guard.before_tool_call(ctx))
        assert not was_skipped(ctx)
        assert ctx.inputs.tool_result is None
    for _ in range(2):
        ctx = _FakeCtx(_FakeToolCall("some_tool", '"hello"'))
        asyncio.run(guard.before_tool_call(ctx))
        assert not was_skipped(ctx)


def test_repairable_args_rewritten_with_double_write(guard: ToolArgsGuardRail) -> None:
    """修复必须双写 tool_call.arguments 与 inputs.tool_args（agent-core 会回写）。"""
    import asyncio

    ctx = _FakeCtx(_FakeToolCall("some_tool", "{a: 1}"))
    asyncio.run(guard.before_tool_call(ctx))
    expected = json.loads(ctx.inputs.tool_call.arguments)
    assert expected == {"a": 1}
    assert ctx.inputs.tool_args == ctx.inputs.tool_call.arguments
    assert not was_skipped(ctx)


def test_unrepairable_first_passes_then_same_shape_rejected(
    guard: ToolArgsGuardRail,
) -> None:
    import asyncio

    ctx1 = _FakeCtx(_FakeToolCall("apply_ops", BAD_1, call_id="tc-a"))
    asyncio.run(guard.before_tool_call(ctx1))
    # 首笔放行：保留服务端指引（如 PPTX_REPEATED_INVALID_OP_FIELDS）
    assert not was_skipped(ctx1)
    assert ctx1.inputs.tool_result is None

    ctx2 = _FakeCtx(_FakeToolCall("apply_ops", BAD_2, call_id="tc-b"))
    asyncio.run(guard.before_tool_call(ctx2))
    # 第二笔同形态（仅 requestId 不同）直接拒绝，不进工具
    assert was_skipped(ctx2)
    # 否决结果必须是 ToolOutput(success=False)：dict 形态会被框架按成功上报
    assert ctx2.inputs.tool_result.success is False
    assert "停止重试" in (ctx2.inputs.tool_result.error or "")
    assert ctx2.inputs.tool_result.data["code"] == "TOOL_ARGS_INVALID_JSON"
    assert ctx2.inputs.tool_msg is not None


def test_resume_replay_same_call_id_not_rejected(guard: ToolArgsGuardRail) -> None:
    """resume 重放同一 tool_call.id：不重复计数、不拒绝。"""
    import asyncio

    ctx1 = _FakeCtx(_FakeToolCall("apply_ops", BAD_1, call_id="tc-replay"))
    asyncio.run(guard.before_tool_call(ctx1))
    ctx2 = _FakeCtx(_FakeToolCall("apply_ops", BAD_1, call_id="tc-replay"))
    asyncio.run(guard.before_tool_call(ctx2))
    assert not was_skipped(ctx1)
    assert not was_skipped(ctx2)
    assert guard._counts == {
        ("sess-1", "apply_ops", _shape_signature(BAD_1)): 1
    }


def test_different_shape_is_not_rejected(guard: ToolArgsGuardRail) -> None:
    import asyncio

    other = '{"ops": [{"op": "setText", "target": {"slide": "s_9", "el": "e_9"}, "text": "x"}]}'
    ctx = _FakeCtx(_FakeToolCall("apply_ops", other, call_id="tc-c"))
    asyncio.run(guard.before_tool_call(ctx))
    assert not was_skipped(ctx)


def test_non_string_args_untouched(guard: ToolArgsGuardRail) -> None:
    import asyncio

    carrier = SimpleNamespace(op="interactive")
    ctx = _FakeCtx(_FakeToolCall("some_tool", carrier))
    asyncio.run(guard.before_tool_call(ctx))
    assert ctx.inputs.tool_call.arguments is carrier
    assert not was_skipped(ctx)


def test_disabled_config_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: _config({"enabled": False}),
    )
    import asyncio

    rail = ToolArgsGuardRail()
    ctx = _FakeCtx(_FakeToolCall("apply_ops", BAD_1))
    asyncio.run(rail.before_tool_call(ctx))
    asyncio.run(rail.before_tool_call(ctx))
    assert not was_skipped(ctx)
    assert ctx.inputs.tool_call.arguments == BAD_1


def test_shape_signature_masks_volatile_values() -> None:
    assert _shape_signature(BAD_1) == _shape_signature(BAD_2)
    assert _shape_signature(BAD_1) != _shape_signature(BAD_1.replace("s_1", "s_4"))


def test_failure_loop_key_strips_volatile_keys() -> None:
    base = {"tool_name": "apply_ops", "arguments": {"slide": "s_1"}}
    with_id = dict(base)
    with_id["requestId"] = "r-1"
    with_id2 = dict(base)
    with_id2["requestId"] = "r-2"
    assert json.dumps(_strip_volatile_arguments(with_id), sort_keys=True) == json.dumps(
        _strip_volatile_arguments(with_id2), sort_keys=True
    )
    masked = _strip_volatile_arguments('{"requestId": "sgy-p02-toc-01", "unit": "px"}')
    assert "sgy-p02-toc-01" not in masked


def test_failure_loop_key_string_path_masks_request_id() -> None:
    """不可解析串 + 仅换 requestId：指纹必须收敛（json.dumps(str) 不抛错的路径）。"""

    def key_for(arguments: str) -> str:
        inputs = SimpleNamespace(
            tool_name="apply_ops",
            tool_call=SimpleNamespace(name="apply_ops", arguments=arguments, id="tc-x"),
        )
        return ProgressiveToolRail._failure_loop_key(SimpleNamespace(inputs=inputs))[1]

    assert key_for(BAD_1) == key_for(BAD_2)


def test_flash_profile_keeps_args_guard() -> None:
    """flash 有 keep 裁剪机制：守卫必须在白名单内才在 flash 装配。"""
    from jiuwenswarm.server.runtime.agent_adapter.interface_flash import (
        JiuwenSwarmFlashAdapter,
    )

    assert "_tool_args_guard_rail" in JiuwenSwarmFlashAdapter._FLASH_RAIL_KEEP


def test_numeric_request_id_is_masked() -> None:
    """数值型 requestId 同样收敛到同一形态指纹。"""
    a = '{"ops": [], "requestId": 12345}'
    b = '{"ops": [], "requestId": 67890}'
    assert _shape_signature(a) == _shape_signature(b)


def test_json_null_is_valid_not_counted(guard: ToolArgsGuardRail) -> None:
    """json.loads 成功但结果为 None（字面量 null）不是损坏，不得计数。"""
    import asyncio

    for _ in range(2):
        ctx = _FakeCtx(_FakeToolCall("some_tool", "null"))
        asyncio.run(guard.before_tool_call(ctx))
        assert not was_skipped(ctx)
