# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""DeepResearch tool-call 帧预算声明测试。

问题单 2026-12-25(会话 ``deb58661``):relay-claw 对 DeepResearch 长工具的
inflight 预算默认 30 分钟,健康完整版研究实测 17~29 分钟——第 3 次尝试在
29 分 17 秒产出报告后于收尾阶段被取消。relay 的预算解析契约是"工具帧
payload 上声明的 timeout_seconds 优先于按工具名的默认预算"
(relayclaw-stall-inflight.ts resolveTimeoutChainMs),deepresearch 从未声明过。
stream_parse 现在为 deepresearch 系工具帧声明 90min 预算,本文件锁定该契约。
"""

from __future__ import annotations

import types

import pytest

from jiuwenswarm.server.runtime.agent_adapter.deep.stream_parse import (
    _parse_stream_chunk as parse_stream_chunk,
)


def _chunk(chunk_type: str, payload: dict) -> types.SimpleNamespace:
    return types.SimpleNamespace(type=chunk_type, payload=payload)


def test_tool_call_declares_budget_for_deepresearch_execute():
    parsed = parse_stream_chunk(
        _chunk(
            "tool_call",
            {"tool_call": {"tool_call_id": "call-dr", "name": "deepresearch_execute"}},
        )
    )

    assert parsed is not None
    assert parsed["event_type"] == "chat.tool_call"
    assert parsed["timeout_seconds"] == 5400


def test_tool_call_declares_budget_for_deepresearch_stream():
    parsed = parse_stream_chunk(
        _chunk(
            "tool_call",
            {"tool_call": {"tool_call_id": "call-drs", "tool_name": "deepresearch_stream"}},
        )
    )

    assert parsed is not None
    assert parsed["timeout_seconds"] == 5400


def test_tool_call_ordinary_tool_gets_no_budget_declaration():
    parsed = parse_stream_chunk(
        _chunk("tool_call", {"tool_call": {"tool_call_id": "call-bash", "name": "bash"}})
    )

    assert parsed is not None
    assert parsed["event_type"] == "chat.tool_call"
    assert "timeout_seconds" not in parsed


def test_tool_update_declares_budget_for_deepresearch():
    parsed = parse_stream_chunk(
        _chunk(
            "tool_update",
            {
                "tool_update": {
                    "tool_call_id": "call-dr",
                    "tool_name": "deepresearch_execute",
                    "status": "in_progress",
                }
            },
        )
    )

    assert parsed is not None
    assert parsed["event_type"] == "chat.tool_update"
    assert parsed["timeout_seconds"] == 5400


def test_declared_budget_preserves_stream_source_passthrough():
    parsed = parse_stream_chunk(
        _chunk(
            "tool_call",
            {
                "stream_source_id": "deepresearch:research_workflow:collector",
                "tool_call": {"tool_call_id": "call-dr", "name": "deepresearch_execute"},
            },
        )
    )

    assert parsed is not None
    assert parsed["stream_source_id"] == "deepresearch:research_workflow:collector"
    assert parsed["timeout_seconds"] == 5400


def test_env_override_budget_value(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JIUWEN_DEEPRESEARCH_FRAME_BUDGET_S", "90")
    parsed = parse_stream_chunk(
        _chunk("tool_call", {"tool_call": {"tool_call_id": "call-dr", "name": "deepresearch_execute"}})
    )

    assert parsed is not None
    assert parsed["timeout_seconds"] == 90


def test_env_override_zero_disables_declaration(monkeypatch: pytest.MonkeyPatch):
    """回滚开关:env 设 0 时不下发声明,relay 回落其默认预算。"""
    monkeypatch.setenv("JIUWEN_DEEPRESEARCH_FRAME_BUDGET_S", "0")
    parsed = parse_stream_chunk(
        _chunk("tool_call", {"tool_call": {"tool_call_id": "call-dr", "name": "deepresearch_execute"}})
    )

    assert parsed is not None
    assert "timeout_seconds" not in parsed
