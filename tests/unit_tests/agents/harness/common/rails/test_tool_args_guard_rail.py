# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""回归：工具参数守卫 + 失败指纹去易变键。契约见 B_22。"""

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
from jiuwenswarm.agents.harness.common.skip_tool_compat import mark_skipped, was_skipped

# 现场指纹：JSON 片段拼进键槽（语法合法），两次仅 requestId 不同。
GARBAGE_1 = (
    '{"ops": [{"op": "setText", "target": {"slide": "s_1", "el\\": \\"e_9\\"}, ": "}, '
    '{"}}], "requestId": "sgy-p02-toc-01", "unit": "canvas_px"}'
)
GARBAGE_2 = GARBAGE_1.replace("toc-01", "toc-02")
TRUNCATED = '{"ops": [{"op": "setText", "target": {"slide": "s_1"}, "text": "滚滚长江'
FAIL_RESULT = {"applied": False, "status": "rejected", "failures": [{"index": 0}]}
OK_RESULT = {"success": True, "result": "ok"}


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


class _FakeSession:
    def __init__(self, session_id: str) -> None:
        self._session_id = session_id

    def get_session_id(self) -> str:
        return self._session_id


class _FakeCtx:
    def __init__(self, tool_call, session_id: str = "sess-1") -> None:
        self.inputs = _FakeInputs(tool_call)
        self.session = _FakeSession(session_id)
        self.extra: dict = {}


def _config(payload: dict) -> dict:
    return {"execution_guard": {"tool_args_guard": payload}}


@pytest.fixture
def guard(monkeypatch: pytest.MonkeyPatch) -> ToolArgsGuardRail:
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config", lambda: _config({"enabled": True})
    )
    return ToolArgsGuardRail()


async def _run(rail: ToolArgsGuardRail, ctx, result=None) -> None:
    await rail.before_tool_call(ctx)
    if result is not None and not was_skipped(ctx):
        ctx.inputs.tool_result = result
        await rail.after_tool_call(ctx)


def _code(ctx) -> str:
    return (getattr(ctx.inputs.tool_result, "data", None) or {}).get("code", "")


def test_truncated_args_rejected_without_rewrite(guard: ToolArgsGuardRail) -> None:
    """截断参数任何修复都是猜测：直接否决且不改写。"""
    import asyncio

    ctx = _FakeCtx(_FakeToolCall("apply_ops", TRUNCATED))
    asyncio.run(_run(guard, ctx, FAIL_RESULT))
    assert was_skipped(ctx)
    assert ctx.inputs.tool_call.arguments == TRUNCATED
    assert _code(ctx) == "TOOL_ARGS_INVALID_JSON"
    assert ctx.inputs.tool_result.success is False


def test_reject_messages_are_stable(guard: ToolArgsGuardRail) -> None:
    """拒绝文案不含次数：失败快停按错误全文判等，递增文案会重置其计数。"""
    import asyncio

    first = _FakeCtx(_FakeToolCall("apply_ops", TRUNCATED, call_id="tc-a"))
    second = _FakeCtx(_FakeToolCall("apply_ops", TRUNCATED, call_id="tc-b"))
    asyncio.run(_run(guard, first))
    asyncio.run(_run(guard, second))
    assert first.inputs.tool_result.error == second.inputs.tool_result.error


def test_garbage_key_args_counted_by_downstream_failure(guard: ToolArgsGuardRail) -> None:
    """语法合法但下游拒绝：首笔放行，同形态第二笔在分发前否决。"""
    import asyncio

    ctx1 = _FakeCtx(_FakeToolCall("apply_ops", GARBAGE_1, call_id="tc-a"))
    asyncio.run(_run(guard, ctx1, FAIL_RESULT))
    assert not was_skipped(ctx1)

    ctx2 = _FakeCtx(_FakeToolCall("apply_ops", GARBAGE_2, call_id="tc-b"))
    asyncio.run(_run(guard, ctx2))
    assert was_skipped(ctx2)
    assert _code(ctx2) == "TOOL_ARGS_REPEATED_FAILURE"


def test_success_clears_shape_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """threshold=2 时：一次失败后第二笔仍放行，成功即清除失败记录。"""
    import asyncio

    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: _config({"enabled": True, "threshold": 2}),
    )
    rail = ToolArgsGuardRail()
    failed = _FakeCtx(_FakeToolCall("apply_ops", GARBAGE_1, call_id="tc-a"))
    asyncio.run(_run(rail, failed, FAIL_RESULT))
    ok = _FakeCtx(_FakeToolCall("apply_ops", GARBAGE_1, call_id="tc-b"))
    asyncio.run(_run(rail, ok, OK_RESULT))
    assert not was_skipped(ok)
    again = _FakeCtx(_FakeToolCall("apply_ops", GARBAGE_1, call_id="tc-c"))
    asyncio.run(_run(rail, again, OK_RESULT))
    assert not was_skipped(again)


def test_dynamic_keys_never_rejected(guard: ToolArgsGuardRail) -> None:
    """键含 ``{{title}}`` 是合法动态键：守卫不做键形状判定，成功即清除。"""
    import asyncio

    args = '{"labels": {"{{title}}": "hello"}}'
    for call_id in ("tc-a", "tc-b", "tc-c"):
        ctx = _FakeCtx(_FakeToolCall("some_tool", args, call_id=call_id))
        asyncio.run(_run(guard, ctx, OK_RESULT))
        assert not was_skipped(ctx)


def test_non_object_valid_json_passes(guard: ToolArgsGuardRail) -> None:
    import asyncio

    for args in ('[{"page": 1}]', '"hello"', "null", "12"):
        ctx = _FakeCtx(_FakeToolCall("some_tool", args))
        asyncio.run(_run(guard, ctx, OK_RESULT))
        assert not was_skipped(ctx)


def test_upstream_rejection_is_preserved(guard: ToolArgsGuardRail) -> None:
    import asyncio

    ctx = _FakeCtx(_FakeToolCall("apply_ops", TRUNCATED))
    mark_skipped(ctx)
    ctx.inputs.tool_result = {"success": False, "error": "permission denied", "code": "PERM"}
    asyncio.run(_run(guard, ctx))
    assert ctx.inputs.tool_result["code"] == "PERM"


def test_sessions_are_isolated(guard: ToolArgsGuardRail) -> None:
    import asyncio

    a = _FakeCtx(_FakeToolCall("apply_ops", GARBAGE_1, call_id="tc-a"), session_id="A")
    asyncio.run(_run(guard, a, FAIL_RESULT))
    b = _FakeCtx(_FakeToolCall("apply_ops", GARBAGE_1, call_id="tc-b"), session_id="B")
    asyncio.run(_run(guard, b, FAIL_RESULT))
    assert not was_skipped(b)


def test_non_string_args_untouched(guard: ToolArgsGuardRail) -> None:
    import asyncio

    carrier = SimpleNamespace(op="interactive")
    ctx = _FakeCtx(_FakeToolCall("some_tool", carrier))
    asyncio.run(_run(guard, ctx, OK_RESULT))
    assert ctx.inputs.tool_call.arguments is carrier
    assert not was_skipped(ctx)


def test_disabled_config_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: _config({"enabled": "false"}),
    )
    import asyncio

    rail = ToolArgsGuardRail()
    ctx = _FakeCtx(_FakeToolCall("apply_ops", TRUNCATED))
    asyncio.run(_run(rail, ctx))
    assert not was_skipped(ctx)
    assert ctx.inputs.tool_call.arguments == TRUNCATED


def test_shape_signature_masks_volatile_values() -> None:
    assert _shape_signature(GARBAGE_1, json.loads(GARBAGE_1)) == _shape_signature(
        GARBAGE_2, json.loads(GARBAGE_2)
    )
    numeric = GARBAGE_1.replace('"sgy-p02-toc-01"', "12345")
    assert _shape_signature(GARBAGE_1, json.loads(GARBAGE_1)) == _shape_signature(
        numeric, json.loads(numeric)
    )
    assert _shape_signature(GARBAGE_1, json.loads(GARBAGE_1)) != _shape_signature(
        GARBAGE_1.replace("s_1", "s_4"), json.loads(GARBAGE_1.replace("s_1", "s_4"))
    )


def test_failure_loop_key_strips_volatile_keys() -> None:
    base = {"slide": "s_1"}
    with_id = dict(base)
    with_id["requestId"] = "r-1"
    with_id2 = dict(base)
    with_id2["requestId"] = "r-2"
    assert json.dumps(_strip_volatile_arguments(with_id), sort_keys=True) == json.dumps(
        _strip_volatile_arguments(with_id2), sort_keys=True
    )


def test_failure_loop_key_string_path_masks_request_id() -> None:
    def key_for(arguments: str) -> str:
        inputs = SimpleNamespace(
            tool_name="apply_ops",
            tool_call=SimpleNamespace(name="apply_ops", arguments=arguments, id="tc-x"),
        )
        return ProgressiveToolRail._failure_loop_key(SimpleNamespace(inputs=inputs))[1]

    assert key_for(TRUNCATED + '"requestId": "a"}') == key_for(TRUNCATED + '"requestId": "b"}')


def test_flash_profile_keeps_args_guard() -> None:
    from jiuwenswarm.server.runtime.agent_adapter.interface_flash import (
        JiuwenSwarmFlashAdapter,
    )

    assert "_tool_args_guard_rail" in JiuwenSwarmFlashAdapter._FLASH_RAIL_KEEP
