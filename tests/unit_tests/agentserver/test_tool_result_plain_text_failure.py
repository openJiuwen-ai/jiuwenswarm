# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""工具结果归一：裸文本、业务拒绝与矛盾形状不再补成 success。"""

import json

import pytest

from jiuwenswarm.agents.harness.common.tool_result_schema import (
    normalize_tool_result,
)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("[PERMISSION_DENIED] 该工具未被授权", "permission_denied"),
        ("[PERMISSION_REJECTED] 用户拒绝", "permission_rejected"),
        ("[INVALID_ARGUMENT] 缺少参数 x", "invalid_argument"),
        ("[TOOL_NOT_AVAILABLE] 工具不可用", "tool_not_available"),
    ],
)
def test_bare_text_rejection_is_not_success(text: str, code: str) -> None:
    normalized = normalize_tool_result(text)

    assert normalized["status"] == "error"
    assert normalized["success"] is False
    assert normalized["error_code"] == code


@pytest.mark.parametrize(
    "payload",
    [
        {"applied": False, "status": "rejected", "failures": [{"error": "not found"}]},
        {"result": json.dumps({"applied": False, "status": "rejected"})},
        {"status": "denied", "message": "policy denied"},
        {"errors": ["op 1 failed"]},
    ],
)
def test_business_rejection_is_error(payload: object) -> None:
    normalized = normalize_tool_result(payload)

    assert normalized["status"] == "error"
    assert normalized["success"] is False
    assert normalized["error_code"] == "business_rejected"


def test_success_with_error_text_is_contradiction() -> None:
    for payload in (
        {"success": True, "error": "boom"},
        {"status": "success", "error_message": "failed"},
    ):
        normalized = normalize_tool_result(payload)

        assert normalized["status"] == "error"
        assert normalized["error_code"] == "contract_inconsistent"


def test_nested_business_requires_operation_keys_and_skips_lists() -> None:
    # 域数据里的业务字段 status=rejected 不能把工具判失败。
    assert normalize_tool_result({"data": {"status": "rejected"}})["status"] == "success"
    # 真实操作结果（applied/failures/errors）仍然判失败。
    assert (
        normalize_tool_result(
            {"data": {"applied": False, "status": "rejected"}}
        )["status"]
        == "error"
    )
    # 不扫描嵌套列表。
    assert (
        normalize_tool_result(
            {"data": [{"applied": False, "status": "rejected"}]}
        )["status"]
        == "success"
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"success": True, "data": "Exit code 1\nboom"},
        {"data": "Error: short error"},
        {"result": "[PERMISSION_DENIED] denied"},
    ],
)
def test_nested_plain_text_is_not_business_rejection(payload: dict) -> None:
    normalized = normalize_tool_result(payload)

    assert normalized["status"] == "success"
    assert normalized.get("error_code") is None


def test_envelope_structural_failure_is_error() -> None:
    # MCP 包装器把真实结果放在 result 下；外层 success 只代表包装调用成功。
    for payload in (
        {"result": json.dumps({"success": False, "error": "spawn failed"})},
        {"result": {"success": False, "error": "spawn failed"}},
        {"status": "success", "result": json.dumps({"status": "error", "error": "boom"})},
    ):
        normalized = normalize_tool_result(payload)

        assert normalized["status"] == "error"
        assert normalized["error_message"]


def test_nested_error_object_keeps_message() -> None:
    payload = {"result": json.dumps({"error": {"code": "INTERNAL_ERROR", "message": "boom"}})}
    normalized = normalize_tool_result(payload)

    assert normalized["status"] == "error"
    assert normalized["error_message"] == "boom"


@pytest.mark.parametrize(
    ("payload", "error_code"),
    [
        ({"status": "error", "error": {"code": "E", "message": "boom"}}, "tool_error"),
        ({"status": "error", "error_message": {"message": "boom"}}, "tool_error"),
        (
            {"status": "success", "error": {"code": "E", "message": "boom"}},
            "contract_inconsistent",
        ),
        (
            {"status": "success", "error_message": {"message": "boom"}},
            "contract_inconsistent",
        ),
    ],
)
def test_structured_nested_error_object_keeps_message(
    payload: dict, error_code: str
) -> None:
    normalized = normalize_tool_result(payload)

    assert normalized["status"] == "error"
    assert normalized["error_code"] == error_code
    assert normalized["error_message"] == "boom"


def test_envelope_clean_payload_and_nested_list_stay_success() -> None:
    # 干净载荷不应被信封规则判失败；嵌套列表不按批结果扫描。
    clean = {"result": json.dumps({"content": "done"})}
    listed = {"result": [{"success": False}]}

    assert normalize_tool_result(clean)["status"] == "success"
    assert normalize_tool_result(listed)["status"] == "success"


def test_error_message_alone_is_failure() -> None:
    normalized = normalize_tool_result({"error_message": "quota exceeded"})

    assert normalized["status"] == "error"
    assert normalized["error_message"] == "quota exceeded"


class _ToolOutput:
    def __init__(self, *, success: object, data: object = None, error: object = None) -> None:
        self.success = success
        self.data = data
        self.error = error


def test_tool_output_lying_success_is_failure() -> None:
    for result in (
        _ToolOutput(success=True, error="boom"),
        _ToolOutput(success=True, data={"status": "rejected", "applied": False}),
    ):
        normalized = normalize_tool_result(result)

        assert normalized["status"] == "error"
        assert normalized["success"] is False


def test_long_body_mentioning_error_is_not_misjudged() -> None:
    body = "log line\n" * 100 + "troubleshooting: exit code: 1 means failure\n" * 20

    assert normalize_tool_result(body)["status"] == "success"
