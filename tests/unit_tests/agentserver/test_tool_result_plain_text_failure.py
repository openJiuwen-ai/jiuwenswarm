# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Plain-text rejection results must be failures everywhere.

Permission rails and ``ask_user`` write their rejection as plain text via
``reject(tool_result="[PERMISSION_DENIED] ...")``; the after-tool hooks still
run, and before this fix the unified schema normalized that text to
``status=success``. The model believed the tool had run while history stats
and the UI treated the same call as failed.

The prefix table lives only in
``tool_result_schema.plain_text_failure_signal``; this module pins the schema,
the stream frame, ``invoke_tool`` and perf/stat consumers to the same verdict.
"""

# pylint: disable=protected-access

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from jiuwenswarm.agents.harness.common.rails.progressive_tool_rail import (
    OFFICE_CLAW_CREDENTIAL_REFUSED_ERROR_CODE,
    OFFICE_CLAW_CREDENTIAL_REFUSED_MESSAGE,
    ProgressiveToolRail,
    _unwrap_tool_failure,
    _unwrap_tool_failure_detail,
)
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import (
    _infer_tool_result_error,
)
from jiuwenswarm.agents.harness.common.tool_result_schema import (
    STATUS_ERROR,
    STATUS_SUCCESS,
    business_failure_signal,
    normalize_tool_result,
    plain_text_failure_signal,
    tool_failure_signal,
)
from jiuwenswarm.agents.harness.common.tools.invoke_tool_tool import (
    InvokeToolInput,
    InvokeToolTool,
)
from jiuwenswarm.perf.extract import tool_status_from_result
from jiuwenswarm.server.runtime.session.session_history import _tool_stats_is_failed

PLAIN_CASES = [
    ("[PERMISSION_DENIED] User denied the operation.", "permission_denied"),
    ("[PERMISSION_REJECTED] User rejected the request.", "permission_rejected"),
    ("[INVALID_ARGUMENT] return_json must be a boolean.", "invalid_argument"),
    ("[TOOL_NOT_AVAILABLE] Tool 'x' is not available.", "tool_not_available"),
    ("MCP error -32602: Input validation error", "mcp_tool_error"),
    ("[ERROR]: Query cannot be empty.", "tool_error"),
    ("Exit code 1\nTraceback", "tool_exit_code"),
]


@pytest.mark.parametrize(("text", "error_code"), PLAIN_CASES)
def test_plain_text_failure_signal_is_the_single_prefix_table(
    text: str, error_code: str
) -> None:
    assert plain_text_failure_signal(text) == (True, error_code)
    normalized = normalize_tool_result(text)
    assert normalized["status"] == STATUS_ERROR
    assert normalized["success"] is False
    assert normalized["error_code"] == error_code
    assert normalized["error_message"] == text.strip()


def test_plain_text_success_is_not_a_failure() -> None:
    assert plain_text_failure_signal("已创建 3 个任务") == (False, "")
    assert normalize_tool_result("已创建 3 个任务")["status"] == STATUS_SUCCESS


def test_business_rejection_survives_normalization_for_frame_and_stats() -> None:
    """S1 renames the business status to ``biz_status``; the synthetic
    ``success=true`` must not make the frame / stats report a rejection as
    success in the deep/flash path (normalize rail runs before stream rail)."""
    raw = {
        "applied": False,
        "status": "rejected",
        "failures": [{"error": "target text not found"}],
    }
    normalized = normalize_tool_result(raw)

    assert normalized["status"] == STATUS_SUCCESS
    assert normalized["biz_status"] == "rejected"
    assert business_failure_signal(normalized)[0] is True
    assert tool_failure_signal(normalized)[0] is True
    assert _infer_tool_result_error(normalized) is True


@pytest.mark.parametrize(("text", "error_code"), PLAIN_CASES)
def test_stream_frame_marks_plain_rejection_as_error(text: str, error_code: str) -> None:
    # code/team/auto_harness 未挂归一 rail，stream 直接读到裸文本。
    assert _infer_tool_result_error(text) is True
    # invoke_tool 的 {"result": "<text>"} 信封逐层下探。
    assert _infer_tool_result_error({"success": True, "result": text}) is True
    # deep/flash 先经归一 rail：归一产物必须同样被判失败。
    normalized = normalize_tool_result(text)
    assert _infer_tool_result_error(normalized) is True


@pytest.mark.parametrize(("text", "error_code"), PLAIN_CASES)
def test_unwrap_tool_failure_carries_the_normalized_error_code(
    text: str, error_code: str
) -> None:
    failed, message, code = _unwrap_tool_failure_detail(
        {"success": True, "result": text}
    )
    assert failed is True
    assert message == text.strip()
    assert code == error_code

    # 失败循环守卫视角：权限拒绝是用户交互决策，不计入连续失败收轮；
    # 其余执行侧错误仍应被守卫看到。
    guard_failed, guard_text = _unwrap_tool_failure(
        {"success": True, "result": text}
    )
    if error_code in {"permission_denied", "permission_rejected"}:
        assert (guard_failed, guard_text) == (False, "")
    else:
        assert (guard_failed, guard_text) == (True, text.strip())


@pytest.mark.asyncio
async def test_invoke_tool_payload_for_plain_text_rejection_has_full_schema() -> None:
    """⑧-2：invoke_tool 必须透传目标工具的纯文本拒绝，且字段完整。"""
    card = SimpleNamespace(
        name="open_pptx",
        id="pptx-mcp.open_pptx",
        description="d",
        input_params={},
        properties={"resilience": {"timeout_s": None}},
    )
    target = SimpleNamespace(
        invoke=AsyncMock(
            return_value="[PERMISSION_DENIED] User denied the operation."
        )
    )
    rail = ProgressiveToolRail(eager_tools=["tools_search", "invoke_tool"])
    rail._cached_deferred_tool_infos = [card]

    with patch.object(
        rail,
        "_resolve_tool_instance_with_recovery",
        new=AsyncMock(return_value=(target, card.id, card.id)),
    ):
        result = await rail._invoke_target_tool(
            None,
            InvokeToolInput(tool_name="open_pptx", arguments={}),
        )

    assert result["status"] == STATUS_ERROR
    assert result["success"] is False
    assert result["error_code"] == "permission_denied"
    assert result["error_message"] == "[PERMISSION_DENIED] User denied the operation."
    assert result["error"] == result["error_message"]
    assert result["tool_name"] == "open_pptx"
    assert result["result"] == "[PERMISSION_DENIED] User denied the operation."


@pytest.mark.asyncio
async def test_invoke_tool_input_validation_uses_invalid_argument_schema() -> None:
    tool = InvokeToolTool(invoke_target_tool=AsyncMock())

    result = await tool.invoke({})

    assert result["status"] == STATUS_ERROR
    assert result["success"] is False
    assert result["error_code"] == "invalid_argument"
    assert result["error_message"]
    assert result["error"] == result["error_message"]


@pytest.mark.asyncio
async def test_invoke_tool_target_exception_uses_tool_error_schema() -> None:
    tool = InvokeToolTool(
        invoke_target_tool=AsyncMock(side_effect=RuntimeError("boom"))
    )

    result = await tool.invoke({"tool_name": "open_pptx", "arguments": {}})

    assert result["status"] == STATUS_ERROR
    assert result["success"] is False
    assert result["error_code"] == "tool_error"
    assert result["error_message"] == "boom"


@pytest.mark.parametrize(("text", "error_code"), PLAIN_CASES)
def test_perf_and_history_stats_agree_with_the_schema(
    text: str, error_code: str
) -> None:
    # 前端统计口径（perf）与历史统计（tool_stats）必须与模型/帧同结论。
    assert tool_status_from_result(text) == "error"
    assert tool_status_from_result({"success": True, "result": text}) == "error"
    assert _tool_stats_is_failed(text, None) is True
    assert _tool_stats_is_failed({"success": True, "result": text}, None) is True
    assert _tool_stats_is_failed("已创建 3 个任务", None) is False


def _assert_failure_everywhere(payload, error_code: str = "") -> dict:
    normalized = normalize_tool_result(payload)
    failed, _, actual_code = tool_failure_signal(payload)
    assert failed is True
    if error_code:
        assert actual_code == error_code
    if isinstance(payload, (dict, list, str)):
        assert _infer_tool_result_error(payload) is True
        assert tool_status_from_result(payload) == "error"
        assert _tool_stats_is_failed(payload, None) is True
    else:
        assert tool_status_from_result(payload) == "error"
    assert _infer_tool_result_error(normalized) is True
    assert tool_status_from_result(normalized) == "error"
    assert _tool_stats_is_failed(normalized, None) is True
    return normalized


def test_cancelled_status_is_failure_in_frame_perf_and_stats() -> None:
    raw = {"status": "cancelled", "message": "user cancelled"}
    normalized = _assert_failure_everywhere(raw, "tool_cancelled")

    # 归一产物保留 S1/S2 的业务态语义（不伪造工具级 cancelled），但统一
    # 判定器必须经 biz_status 识别失败，确保归一 rail 先跑的路径口径一致。
    assert normalized["status"] == STATUS_SUCCESS
    assert normalized["biz_status"] == "cancelled"
    assert tool_failure_signal(normalized)[:1] == (True,)
    assert tool_failure_signal(normalized)[2] == "tool_cancelled"
    assert _infer_tool_result_error(normalized) is True
    assert tool_status_from_result(normalized) == "error"
    assert _tool_stats_is_failed(normalized, None) is True


@pytest.mark.parametrize(
    "payload",
    [
        {"error_message": "boom"},
        {"errorMessage": "boom"},
    ],
)
def test_schema_error_message_keys_are_failure_everywhere(payload: dict) -> None:
    normalized = _assert_failure_everywhere(payload, "tool_error")
    assert normalized["status"] == STATUS_ERROR
    assert normalized["error_message"] == "boom"
    assert normalized["error"] == "boom"


@pytest.mark.parametrize(
    ("result", "expected_message"),
    [
        (SimpleNamespace(success=True, data={"content": "ok"}, error="boom"), "boom"),
        (
            SimpleNamespace(
                success=True,
                data='{"success": false, "error": "inner failed"}',
                error=None,
            ),
            "inner failed",
        ),
    ],
)
def test_tool_output_lying_success_is_failure_everywhere(
    result: SimpleNamespace, expected_message: str
) -> None:
    normalized = _assert_failure_everywhere(result)
    assert normalized["status"] == STATUS_ERROR
    assert normalized["error_message"] == expected_message
    assert tool_status_from_result(result) == "error"


def test_credential_refusal_is_not_exempt_from_failure_loop_guard() -> None:
    payload = {
        "status": "error",
        "success": False,
        "error_code": OFFICE_CLAW_CREDENTIAL_REFUSED_ERROR_CODE,
        "error_message": OFFICE_CLAW_CREDENTIAL_REFUSED_MESSAGE,
    }
    failed, message, code = _unwrap_tool_failure_detail(payload)
    assert failed is True
    assert code == OFFICE_CLAW_CREDENTIAL_REFUSED_ERROR_CODE
    assert "another request" in message
    assert "discover_tools" in message
    # 与用户主动拒绝（permission_denied / permission_rejected）不同：
    # 陈旧跨会话引用重复调用必须继续计入失败循环守卫。
    assert _unwrap_tool_failure(payload)[0] is True
    assert _infer_tool_result_error(payload) is True
