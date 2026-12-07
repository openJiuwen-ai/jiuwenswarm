# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""批量执行引导的分层断言：总则按依赖给行为判据，bash 段承接命令内串联。

与「工具说明只暴露能力」是同一条分层的两面：依赖判据并入总则的只读探索条——
探索可以多读，但不依赖的调用不要逐个等结果；具体批量形态（file_paths / 并列
read_file）交给各工具说明。bash 纪律区分同一消息内多次调用与一次调用内的条件串联。
"""

from __future__ import annotations

from flash_offline_stub import install_offline_import_stubs

# 必须在 import 任何 flash 子模块之前执行：flash 包 ``__init__`` 会 eager import
# rails，缺 agent_shield 时直接拉起 openjiuwen.harness.security 而断链。
install_offline_import_stubs()

from jiuwenswarm.agents.harness.flash.prompt.offline import assemble  # noqa: E402
from jiuwenswarm.agents.harness.flash.prompt.snapshot import (  # noqa: E402
    build_prompt_snapshot,
)


def test_tool_batching_dependency_rule_present() -> None:
    """总则按「依赖」给批量行为指导，bash 命令内串联不混在总则里。

    判据须可观察：互不依赖的调用不等逐个结果、参数依赖前序结果时只发已确定部分；
    总则只给行为与约束，具体批量形态交给各工具说明（分层：行为与能力分离）。
    """
    cn = build_prompt_snapshot(assemble("cn"), language="cn")
    sections = {s.name: s.text for s in cn.sections}
    text_cn = sections["tool_selection"]
    assert "不要逐个等结果" in text_cn
    assert "能并行完成的一起发出" in text_cn
    assert "参数依赖前序结果时先发已确定的部分" in text_cn
    assert "同批调用各自保留自己的 offset/limit/pages" in text_cn
    assert "放弃行段、改成从头整读" in text_cn
    assert "具体可用的批量形态见各工具说明" in text_cn
    assert "默认一个问题一个工具" not in text_cn
    # bash 命令内部串联属工具使用细节，不再混在总则里（落到 bash 纪律段）。
    assert "独立命令尽量并行调用" not in text_cn
    bash_cn = sections["bash_discipline"]
    assert "在同一条消息中分别发起 bash 调用" in bash_cn
    assert "后续命令需要前一步成功时，在 Shell 支持的情况下用 && 串联" in bash_cn
    assert "无需立即获取结果的命令，使用 run_in_background: true，避免用 sleep 轮询" in bash_cn
    assert "使用 background: true" not in bash_cn
    assert "按模型请求的图片预算分批读取" in text_cn
    assert "先处理当前批返回的图片，再发出下一批" in text_cn
    assert "只补读仍需查看的图片" in text_cn

    en = build_prompt_snapshot(assemble("en"), language="en")
    sections_en = {s.name: s.text for s in en.sections}
    text_en = sections_en["tool_selection"]
    assert "should not wait a round each" in text_en
    assert "send what can run in parallel" in text_en
    assert "send the part already determined first" in text_en
    assert "keep their own offset/limit/pages" in text_en
    assert "dropping the ranges and reading whole files" in text_en
    assert "given in each tool's description" in text_en
    assert "one tool per question" not in text_en
    assert "Run independent commands in parallel" not in text_en
    bash_en = sections_en["bash_discipline"]
    assert "Issue separate bash calls in the same message" in bash_en
    assert "chain them with && when the shell supports it" in bash_en
    assert "run_in_background: true" in bash_en
    assert "Use background: true" not in bash_en
    assert "read them in batches that fit the model request's image budget" in text_en
    assert "Process the images returned by the current batch before issuing the next one" in text_en
    assert "reread only the images you still need" in text_en


__all__: list[str] = []
