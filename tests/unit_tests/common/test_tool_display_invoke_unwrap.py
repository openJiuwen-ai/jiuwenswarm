# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""invoke_tool 展示名应落到内层真实工具。"""

from jiuwenswarm.common.tool_display import build_tool_display_name


def test_invoke_tool_display_unwraps_send_file() -> None:
    display = build_tool_display_name(
        "invoke_tool",
        {
            "tool_name": "send_file_to_user",
            "arguments": {"abs_file_path_list": ["/tmp/report.csv"]},
        },
    )
    assert display == "发送文件 report.csv"


def test_invoke_tool_display_falls_back_to_inner_name() -> None:
    display = build_tool_display_name(
        "invoke_tool",
        {"tool_name": "custom_deferred_tool", "arguments": {}},
    )
    assert display == "custom_deferred_tool"
