# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""交付提示词：已发送过的文件被改名 / 移动后的处理口径（S_30 不变量 7）。"""

from __future__ import annotations

from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import (
    build_code_system_prompt,
)
from jiuwenswarm.agents.harness.common.prompt.prompt_builder import (
    build_agent_identity_prompt,
)


def test_delivery_prompts_cover_renaming_files_already_sent() -> None:
    chinese = build_agent_identity_prompt("cn")
    assert "已发送过的文件被改名或移动后（用新路径重新发送）" in chinese
    assert "从后续生成的文件开始应用，不要改动已发送的文件" in chinese
    for english in (build_agent_identity_prompt("en"), build_code_system_prompt()):
        assert "After a file that was already sent has been renamed or moved" in english
        assert "asks you to remember a naming rule" in english
