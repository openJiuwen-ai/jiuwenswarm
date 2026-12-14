# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Terminal tool-failure handling in ProgressiveToolRail.

Regression for issue #6368: a request-scoped PPT MCP tool returned an inner
error payload (``{"result": '{"error": {...}}'}``) while the rail stamped the
invoke as ``success: True``. The model saw contradictory success/failure
signals and retried the same tool with the same arguments for minutes until
it gave up on its own.

Two guarantees are pinned here:

1. an inner error payload is reported as ``success: False`` with its message;
2. the same tool + same arguments + same error repeated N times ends the
   round instead of relying on the model to notice.
"""

# pylint: disable=protected-access

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from jiuwenswarm.agents.harness.common.rails.progressive_tool_rail import (
    ProgressiveToolRail,
)
from jiuwenswarm.agents.harness.common.tools.invoke_tool_tool import (
    InvokeToolInput,
)
from jiuwenswarm.agents.harness.common.tools.tool_result_contract import (
    build_terminal_tool_result,
)


def _card(name: str = "open_pptx", tool_id: str = "pptx-mcp.open_pptx"):
    return SimpleNamespace(
        name=name,
        id=tool_id,
        description="d",
        input_params={},
        properties={"resilience": {"timeout_s": None}},
    )


def _inner_error(message: str = "Source document identity changed") -> dict:
    return {"result": json.dumps({"error": {"code": "INTERNAL_ERROR", "message": message}})}


def _fake_ctx(tool_name: str, arguments: dict, tool_result: object):
    class _FakeContext:
        def __init__(self) -> None:
            self.inputs = SimpleNamespace(
                tool_name=tool_name,
                tool_call=SimpleNamespace(
                    name=tool_name,
                    id="call_1",
                    arguments=json.dumps(arguments, ensure_ascii=False),
                ),
                tool_result=tool_result,
            )
            self.extra: dict = {}
            self.force_finish_calls: list = []

        def request_force_finish(self, payload=None) -> None:
            self.force_finish_calls.append(payload)

    return _FakeContext()


def _rail(enabled: bool = True, threshold: int = 3) -> ProgressiveToolRail:
    """Build a rail with the failure-loop policy pinned (no host get_config())."""
    rail = ProgressiveToolRail(eager_tools=["tools_search", "invoke_tool"])
    rail._failure_loop_enabled = enabled
    rail._failure_loop_threshold = threshold
    return rail


def _invoke_arguments(target: str = "open_pptx", **inner) -> dict:
    return {"tool_name": target, "arguments": inner}


@pytest.mark.asyncio
async def test_inner_error_payload_is_reported_as_failure():
    """An MCP result whose text carries {"error": ...} must not be success."""
    card = _card()
    target = SimpleNamespace(invoke=AsyncMock(return_value=_inner_error()))
    rail = _rail()
    rail._cached_deferred_tool_infos = [card]

    with patch.object(
        rail,
        "_resolve_tool_instance_with_recovery",
        new=AsyncMock(return_value=(target, card.id, card.id)),
    ):
        result = await rail._invoke_target_tool(
            None,
            InvokeToolInput(tool_name="open_pptx", arguments={"requestId": "copy_002"}),
        )

    assert result["success"] is False
    assert "Source document identity changed" in result["error"]
    assert "result" in result


@pytest.mark.asyncio
async def test_repeated_identical_tool_failures_force_finish():
    """Same target + args + error three times stops the round with an answer."""
    rail = _rail()
    ctx = _fake_ctx(
        "invoke_tool",
        _invoke_arguments("open_pptx", requestId="copy_002"),
        {"status": "error", "success": False, "error_message": "Source document identity changed"},
    )

    await rail.after_tool_call(ctx)
    await rail.after_tool_call(ctx)
    assert ctx.force_finish_calls == []

    await rail.after_tool_call(ctx)
    assert len(ctx.force_finish_calls) == 1
    payload = ctx.force_finish_calls[0]
    assert payload["result_type"] == "answer"
    assert "open_pptx" in payload["output"]
    assert "Source document identity changed" in payload["output"]


def _failure_counts(ctx) -> list[int]:
    store = ctx.extra.get("__progressive_tool_failure_loop__", {})
    return [entry[0] for entry in store.values()]


@pytest.mark.asyncio
async def test_same_iteration_failures_count_once():
    """Regression (OfficeAce 1.10.0 fact-check): three identical ``web_flash``
    calls emitted in ONE model turn (one ReAct iteration) all failed with the
    same error. Counting each result tripped the guard before the model ever saw
    the error, so it had no chance to retry. Failures inside the same iteration
    are one attempt from the model's point of view."""
    rail = _rail()
    ctx = _fake_ctx(
        "invoke_tool",
        _invoke_arguments("open_pptx", requestId="copy_002"),
        {"status": "error", "success": False, "error_message": "fill exactly one web action object"},
    )
    ctx.extra["_react_iteration"] = 1

    await rail.after_tool_call(ctx)
    await rail.after_tool_call(ctx)
    await rail.after_tool_call(ctx)

    assert ctx.force_finish_calls == []
    assert _failure_counts(ctx) == [1]


@pytest.mark.asyncio
async def test_failures_across_iterations_still_trip_at_threshold():
    rail = _rail()
    ctx = _fake_ctx(
        "invoke_tool",
        _invoke_arguments("open_pptx", requestId="copy_002"),
        {"status": "error", "success": False, "error_message": "fill exactly one web action object"},
    )

    for iteration in (1, 2, 3):
        ctx.extra["_react_iteration"] = iteration
        await rail.after_tool_call(ctx)

    assert len(ctx.force_finish_calls) == 1
    assert ctx.force_finish_calls[0]["result_type"] == "answer"
    assert _failure_counts(ctx) == [3]


@pytest.mark.asyncio
async def test_same_iteration_success_resets_the_streak_like_any_success():
    rail = _rail()
    failing = _fake_ctx(
        "invoke_tool",
        _invoke_arguments("open_pptx", requestId="copy_002"),
        {"status": "error", "success": False, "error_message": "boom"},
    )
    failing.extra["_react_iteration"] = 1
    recovered = _fake_ctx(
        "invoke_tool",
        _invoke_arguments("open_pptx", requestId="copy_002"),
        {"status": "ok", "success": True},
    )
    recovered.extra.update(failing.extra)
    recovered.extra["_react_iteration"] = 2

    await rail.after_tool_call(failing)
    await rail.after_tool_call(failing)
    await rail.after_tool_call(recovered)

    assert recovered.force_finish_calls == []
    assert _failure_counts(recovered) == []


@pytest.mark.asyncio
async def test_false_success_wrapper_still_counts_as_failure():
    """Defensive: even an un-normalized success:True wrapper is unwrapped."""
    rail = _rail()
    ctx = _fake_ctx(
        "invoke_tool",
        _invoke_arguments("switch_file", requestId="switch_001"),
        {"success": True, "tool_name": "switch_file", "result": _inner_error("Source document identity changed")},
    )

    for _ in range(3):
        await rail.after_tool_call(ctx)

    assert len(ctx.force_finish_calls) == 1
    assert "switch_file" in ctx.force_finish_calls[0]["output"]


@pytest.mark.asyncio
async def test_retry_marker_change_still_counts_as_same_failure():
    """同形态重试只换 requestId 时仍计同参失败，三笔触发快停。"""
    rail = _rail()
    ctx = _fake_ctx(
        "apply_ops",
        {},
        {"status": "error", "success": False, "error_message": "unknown key el"},
    )

    def _arguments(request_id: str) -> dict:
        return {
            "ops": [{"op": "setText", "target": {"slide": "s_1", "el": "e_9"}}],
            "requestId": request_id,
            "unit": "canvas_px",
        }

    for iteration, request_id in enumerate(("toc-01", "toc-02"), start=1):
        ctx.inputs.tool_call.arguments = json.dumps(_arguments(request_id), ensure_ascii=False)
        ctx.inputs.react_iteration = iteration
        await rail.after_tool_call(ctx)

    assert ctx.force_finish_calls == []

    ctx.inputs.tool_call.arguments = json.dumps(_arguments("toc-03"), ensure_ascii=False)
    ctx.inputs.react_iteration = 3
    await rail.after_tool_call(ctx)

    assert len(ctx.force_finish_calls) == 1
    assert "apply_ops" in ctx.force_finish_calls[0]["output"]


@pytest.mark.asyncio
async def test_invoke_tool_inner_request_id_is_ignored():
    """``invoke_tool`` 内层顶层的 requestId 变化不算新参数。"""
    rail = _rail()
    ctx = _fake_ctx(
        "invoke_tool",
        {},
        {"status": "error", "success": False, "error_message": "unknown key el"},
    )
    ops = [{"op": "addElement", "target": {"slide": "s_1"}, "clientRef": "card-a"}]

    for iteration in (1, 2, 3):
        ctx.inputs.tool_call.arguments = json.dumps(
            _invoke_arguments("apply_ops", ops=ops, requestId=f"req-{iteration}"),
            ensure_ascii=False,
        )
        ctx.inputs.react_iteration = iteration
        await rail.after_tool_call(ctx)

    assert len(ctx.force_finish_calls) == 1
    assert "apply_ops" in ctx.force_finish_calls[0]["output"]


@pytest.mark.asyncio
async def test_nested_object_reference_stays_in_the_key():
    """嵌套的 target.clientRef 是操作对象身份，换对象不能被折叠成同一次调用。"""
    rail = _rail()
    ctx = _fake_ctx(
        "apply_ops",
        {},
        {"status": "error", "success": False, "error_message": "unknown key el"},
    )

    for iteration, ref in enumerate(("card-a", "card-b", "card-c"), start=1):
        ctx.inputs.tool_call.arguments = json.dumps(
            {
                "ops": [{"op": "deleteElement", "target": {"clientRef": ref}}],
                "requestId": "p2",
            },
            ensure_ascii=False,
        )
        ctx.inputs.react_iteration = iteration
        await rail.after_tool_call(ctx)

    assert ctx.force_finish_calls == []
    assert _failure_counts(ctx) == [1, 1, 1]


@pytest.mark.asyncio
async def test_different_slide_is_a_new_operation():
    """换页是不同操作，不能因为错误相同被快停。"""
    rail = _rail()
    ctx = _fake_ctx(
        "apply_ops",
        {},
        {"status": "error", "success": False, "error_message": "unknown key el"},
    )

    for iteration, slide in enumerate(("s_1", "s_2", "s_3"), start=1):
        ctx.inputs.tool_call.arguments = json.dumps(
            {
                "ops": [{"op": "setText", "target": {"slide": slide, "el": "e_9"}}],
                "requestId": "p2",
            },
            ensure_ascii=False,
        )
        ctx.inputs.react_iteration = iteration
        await rail.after_tool_call(ctx)

    assert ctx.force_finish_calls == []
    assert _failure_counts(ctx) == [1, 1, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("error_code", ["permission_denied", "permission_rejected"])
async def test_user_permission_rejection_does_not_trip_the_failure_loop(
    error_code: str,
) -> None:
    """用户拒绝是交互决策，不是执行失败：连续拒绝不得 force-finish 本轮。

    帧 / 历史统计 / invoke_tool 仍按 ``status=error`` 上报，守卫视角单独过滤。
    """
    rail = _rail()
    ctx = _fake_ctx(
        "invoke_tool",
        _invoke_arguments("open_pptx", requestId="copy_002"),
        {
            "status": "error",
            "success": False,
            "error_code": error_code,
            "error_message": "[PERMISSION_DENIED] User denied the request.",
        },
    )

    for iteration in (1, 2, 3, 4):
        ctx.extra["_react_iteration"] = iteration
        await rail.after_tool_call(ctx)

    assert ctx.force_finish_calls == []


@pytest.mark.asyncio
async def test_invalid_argument_still_trips_the_failure_loop() -> None:
    """排除面只覆盖权限拒绝；模型反复用非法参数调用仍需收轮。"""
    rail = _rail()
    ctx = _fake_ctx(
        "invoke_tool",
        _invoke_arguments("open_pptx", requestId="copy_002"),
        {
            "status": "error",
            "success": False,
            "error_code": "invalid_argument",
            "error_message": "[INVALID_ARGUMENT] return_json must be a boolean.",
        },
    )

    for iteration in (1, 2, 3):
        ctx.extra["_react_iteration"] = iteration
        await rail.after_tool_call(ctx)

    assert len(ctx.force_finish_calls) == 1


# ---------------------------------------------------------------------------
# terminal-result loop guard
# ---------------------------------------------------------------------------


def _terminal_rail(enabled: bool = True, threshold: int = 2) -> ProgressiveToolRail:
    rail = _rail()
    rail._terminal_loop_enabled = enabled
    rail._terminal_loop_threshold = threshold
    return rail


def _terminal_ctx(iteration=None, paths=("/report.md",)):
    ctx = _fake_ctx(
        "send_file_to_user",
        {"paths": list(paths)},
        build_terminal_tool_result(
            "文件已在本次会话发送过，跳过重复投递。",
            links=["file:///report.md"],
        ),
    )
    if iteration is not None:
        ctx.inputs.react_iteration = iteration
    return ctx


@pytest.mark.asyncio
async def test_terminal_result_same_iteration_batch_counts_once():
    """Parallel same-args calls in one ReAct iteration are one attempt."""
    rail = _terminal_rail()
    ctx = _terminal_ctx(iteration=1)

    await rail.after_tool_call(ctx)
    await rail.after_tool_call(ctx)
    assert ctx.force_finish_calls == []

    ctx.inputs.react_iteration = 2
    await rail.after_tool_call(ctx)
    assert len(ctx.force_finish_calls) == 1
    payload = ctx.force_finish_calls[0]
    assert payload["result_type"] == "answer"
    assert "send_file_to_user" in payload["output"]


@pytest.mark.asyncio
async def test_terminal_result_ignores_plain_success_text():
    rail = _terminal_rail()
    ctx = _fake_ctx("send_file_to_user", {"paths": ["/report.md"]}, "文件已发送")

    for iteration in (1, 2, 3):
        ctx.inputs.react_iteration = iteration
        await rail.after_tool_call(ctx)

    assert ctx.force_finish_calls == []
    assert "__progressive_tool_terminal_loop__" not in ctx.extra


@pytest.mark.asyncio
async def test_terminal_result_threshold_and_idempotent_trip():
    rail = _terminal_rail(threshold=3)
    ctx = _terminal_ctx(iteration=1)

    await rail.after_tool_call(ctx)
    ctx.inputs.react_iteration = 2
    await rail.after_tool_call(ctx)
    assert ctx.force_finish_calls == []

    ctx.inputs.react_iteration = 3
    await rail.after_tool_call(ctx)
    assert len(ctx.force_finish_calls) == 1

    ctx.inputs.react_iteration = 4
    await rail.after_tool_call(ctx)
    assert len(ctx.force_finish_calls) == 1


@pytest.mark.asyncio
async def test_terminal_result_guard_can_be_disabled():
    rail = _terminal_rail(enabled=False)
    ctx = _terminal_ctx(iteration=1)

    for iteration in (1, 2, 3):
        ctx.inputs.react_iteration = iteration
        await rail.after_tool_call(ctx)

    assert ctx.force_finish_calls == []


@pytest.mark.asyncio
async def test_different_errors_do_not_trip():
    """A different error text is new information, not a stuck loop."""
    rail = _rail()
    ctx = _fake_ctx("invoke_tool", _invoke_arguments("open_pptx", requestId="copy_002"), None)

    for message in ("first failure", "second failure", "third failure"):
        ctx.inputs.tool_result = {
            "status": "error",
            "success": False,
            "error_message": message,
        }
        await rail.after_tool_call(ctx)
        assert ctx.force_finish_calls == []


@pytest.mark.asyncio
async def test_success_resets_the_streak():
    """A successful call with the same arguments clears the counter."""
    rail = _rail()
    ctx = _fake_ctx("invoke_tool", _invoke_arguments("open_pptx", requestId="copy_002"), None)
    failure = {"status": "error", "success": False, "error_message": "same error"}
    success = {"status": "success", "success": True, "data": {"ok": True}}

    for result in (failure, failure, success, failure, failure):
        ctx.inputs.tool_result = result
        await rail.after_tool_call(ctx)
        assert ctx.force_finish_calls == []


@pytest.mark.asyncio
async def test_direct_tool_failures_are_counted_by_tool_name():
    """Direct (non invoke_tool) calls use their own name in the key."""
    rail = _rail()
    ctx = _fake_ctx("open_pptx", {"workingPath": "D:/x.pptx", "requestId": "copy_002"}, None)
    ctx.inputs.tool_result = {
        "status": "error",
        "success": False,
        "error_message": "same error",
    }

    for _ in range(3):
        await rail.after_tool_call(ctx)

    assert len(ctx.force_finish_calls) == 1
    assert "open_pptx" in ctx.force_finish_calls[0]["output"]


@pytest.mark.asyncio
async def test_success_payload_is_not_treated_as_failure():
    """A successful MCP result nested under ``result`` must not trip the guard."""
    rail = _rail()
    ctx = _fake_ctx("invoke_tool", _invoke_arguments("open_pptx", requestId="copy_002"), None)
    ctx.inputs.tool_result = {
        "success": True,
        "tool_name": "open_pptx",
        "result": {"result": json.dumps({"status": "ready", "documentId": "doc-1"})},
    }

    for _ in range(5):
        await rail.after_tool_call(ctx)

    assert ctx.force_finish_calls == []


@pytest.mark.asyncio
async def test_disabled_guard_does_not_trip():
    """``enabled: false`` keeps the loop running (explicit opt-out)."""
    rail = _rail(enabled=False)
    ctx = _fake_ctx("invoke_tool", _invoke_arguments("open_pptx", requestId="copy_002"), None)
    ctx.inputs.tool_result = {
        "status": "error",
        "success": False,
        "error_message": "same error",
    }

    for _ in range(5):
        await rail.after_tool_call(ctx)

    assert ctx.force_finish_calls == []


@pytest.mark.asyncio
async def test_errors_sharing_display_prefix_are_distinguished():
    """Errors that differ only beyond 300 chars are still different errors."""
    rail = _rail(threshold=3)
    ctx = _fake_ctx("invoke_tool", _invoke_arguments("open_pptx", requestId="copy_002"), None)
    prefix = "x" * 350

    for message in (prefix + "A", prefix + "B", prefix + "A", prefix + "B", prefix + "A"):
        ctx.inputs.tool_result = {
            "status": "error",
            "success": False,
            "error_message": message,
        }
        await rail.after_tool_call(ctx)
        assert ctx.force_finish_calls == []


@pytest.mark.asyncio
async def test_guard_exception_does_not_skip_deepresearch_release():
    """The observation-only guard must never block tool lifecycle cleanup."""
    from jiuwenswarm.agents.harness.common.rails.progressive_tool_rail import (
        _EAGER_DEEPRESEARCH_BINDINGS_KEY,
    )

    rail = _rail()
    ctx = _fake_ctx(
        "deepresearch_execute",
        {"query": "x"},
        {"status": "success", "success": True},
    )
    released = []

    class _Manager:
        def __exit__(self, *_args):
            released.append(True)
            return False

    ctx.extra[_EAGER_DEEPRESEARCH_BINDINGS_KEY] = {"call_1": _Manager()}

    with patch(
        "jiuwenswarm.agents.harness.common.rails.progressive_tool_rail._unwrap_tool_failure",
        side_effect=RuntimeError("boom"),
    ):
        await rail.after_tool_call(ctx)

    assert released == [True]
    assert ctx.force_finish_calls == []
