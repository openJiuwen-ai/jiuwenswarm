# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashReadFileTool 工具说明契约：只暴露能力，不承载行为指导。

分层约定：任务执行的批量化属行为层（工具选择总则给判据与约束），工具说明只陈述
「这个工具能怎么批量」，不写适用场景与操作建议，避免同一决策在两处各写一遍。

背景：368 观测到模型逐篇读取（10 次读取本身 0.6s，中间 9 次模型请求 12.2s）。
旧说明只推荐 ``file_paths``（一次最多 10 个文件）并写 "Use this instead of
file_path for batch reading"，而 ``file_paths`` 不应用 offset/limit/pages，
与「每个调用保留自己的 limit」互斥，旧说明未提示可在同一条消息中分别发起调用。
"""

from __future__ import annotations

from jiuwenswarm.agents.harness.flash.tools.flash_read_tool import (
    FLASH_READ_DESCRIPTION,
    get_flash_read_input_params,
)


def test_description_exposes_both_batch_forms() -> None:
    cn = FLASH_READ_DESCRIPTION["cn"]
    assert "两种批量读取" in cn
    assert "file_paths" in cn
    assert "在同一条消息中发起多个 read_file 调用" in cn
    assert "不应用 offset/limit/pages" in cn
    assert "结果按调用分别返回" in cn
    assert "不同文件可并行读取，同一路径的调用按发出顺序执行" in cn
    assert "同一次模型请求中的图片共享张数和字节预算" in cn

    en = FLASH_READ_DESCRIPTION["en"]
    assert "two batch forms" in en
    assert "file_paths" in en
    assert "multiple read_file calls in one message" in en
    assert "offset/limit/pages not applied" in en
    assert "Results are returned per call" in en
    assert "Different files can be read concurrently" in en
    assert "calls for the same path run in the order they were issued" in en
    assert "share a count and byte budget" in en


def test_description_carries_no_behavioral_advice() -> None:
    """能力层只陈述事实：不加「适用于…」的场景建议，也不代替总则给操作策略。"""
    cn = FLASH_READ_DESCRIPTION["cn"]
    assert "适用于" not in cn
    assert "先单读" not in cn
    assert "分多次调用读取" not in cn
    assert "适用于批量查看源码、配置文件等场景" not in cn

    en = FLASH_READ_DESCRIPTION["en"]
    assert "suited to" not in en
    assert "read one first" not in en
    assert "read additional images in separate calls" not in en
    assert "Use this instead of file_path for batch reading" not in en


def test_file_paths_param_states_read_from_start() -> None:
    cn = get_flash_read_input_params("cn")["properties"]["file_paths"]["description"]
    assert "从头读取" in cn
    assert "不生效" in cn

    en = get_flash_read_input_params("en")["properties"]["file_paths"]["description"]
    assert "read from the start" in en
    assert "do not apply" in en


__all__: list[str] = []
