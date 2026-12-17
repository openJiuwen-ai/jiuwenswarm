# -*- coding: utf-8 -*-
"""tool_result_contract 识别侧单测（检视意见回归）。

锁定判定函数的严格性契约：裸 retryable:false 不触发、缺 contract 标记不
触发、contract 版本串不一致不触发、read_file 读到同形状普通 JSON 不误判；
嵌套 content/output/result/data 可穿透识别；产出侧与识别侧版本串一致。
"""

import json

from jiuwenswarm.agents.harness.common.tools.tool_result_contract import (
    NON_RETRYABLE_CONTRACT_ID,
    build_non_retryable_tool_result,
    is_non_retryable_tool_result,
)


def test_built_result_is_recognized():
    payload = build_non_retryable_tool_result("file missing", "read_file")
    assert is_non_retryable_tool_result(payload) is True


def test_bare_retryable_false_without_contract_marker_not_triggered():
    bare = json.dumps({"success": False, "retryable": False, "error": "boom"})
    assert is_non_retryable_tool_result(bare) is False


def test_read_file_same_shape_json_not_misjudged():
    # read_file 读到的普通 JSON 文件：恰好含 retryable:false 但无 contract 标记。
    config_file_content = json.dumps(
        {"enabled": True, "retryable": False, "note": "普通配置文件内容"}
    )
    assert is_non_retryable_tool_result(config_file_content) is False


def test_contract_version_mismatch_not_triggered():
    other_version = json.dumps(
        {
            "contract": "jiuwenswarm.non_retryable.v0",
            "retryable": False,
        }
    )
    assert is_non_retryable_tool_result(other_version) is False


def test_retryable_true_with_contract_marker_not_triggered():
    payload = json.dumps(
        {"contract": NON_RETRYABLE_CONTRACT_ID, "retryable": True}
    )
    assert is_non_retryable_tool_result(payload) is False


def test_nested_payloads_recognized():
    # 真实调用形态：工具结果对象，content 为契约 JSON 串。
    obj_with_content = {
        "content": build_non_retryable_tool_result("x", "read_file")
    }
    assert is_non_retryable_tool_result(obj_with_content) is True

    obj_with_output = {
        "output": {"result": {"contract": NON_RETRYABLE_CONTRACT_ID, "retryable": False}}
    }
    assert is_non_retryable_tool_result(obj_with_output) is True


def test_junk_values_not_triggered():
    assert is_non_retryable_tool_result(None) is False
    assert is_non_retryable_tool_result(42) is False
    assert is_non_retryable_tool_result("not json at all") is False
    assert is_non_retryable_tool_result({"contract": NON_RETRYABLE_CONTRACT_ID}) is False


def test_build_side_contract_id_consistent():
    payload = json.loads(build_non_retryable_tool_result("x", "read_file"))
    # 产出侧 contract 串与识别侧常量必须一致（版本漂移会让识别静默失效）。
    assert payload["contract"] == NON_RETRYABLE_CONTRACT_ID
    assert payload["retryable"] is False
    assert payload["suggested_tool"] == "read_file"
