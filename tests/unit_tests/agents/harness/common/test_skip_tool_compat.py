# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""工具否决兼容层在当前 core 上选择对应标记通道。"""

from types import SimpleNamespace

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext

from jiuwenswarm.agents.harness.common import skip_tool_compat


def test_skip_marker_uses_supported_channel_and_preserves_call_scope():
    ctx = AgentCallbackContext(agent=SimpleNamespace())
    sibling = AgentCallbackContext(agent=ctx.agent, extra=ctx.extra)
    assert skip_tool_compat.was_skipped(ctx) is False

    skip_tool_compat.mark_skipped(ctx)

    assert skip_tool_compat.was_skipped(ctx) is True
    if skip_tool_compat.has_marker_support():
        assert ctx.tool_skipped is True
        assert '_skip_tool' not in ctx.extra
        assert skip_tool_compat.was_skipped(sibling) is False
    else:
        assert ctx.extra['_skip_tool'] is True


def test_legacy_fallback_writes_and_reads_shared_extra(monkeypatch):
    monkeypatch.setattr(skip_tool_compat, '_mark_tool_skipped', None)
    monkeypatch.setattr(skip_tool_compat, '_tool_call_skipped', None)
    ctx = AgentCallbackContext(agent=SimpleNamespace())

    skip_tool_compat.mark_skipped(ctx)

    assert ctx.extra['_skip_tool'] is True
    assert skip_tool_compat.was_skipped(ctx) is True


def test_legacy_writer_remains_visible_to_compat_reader():
    ctx = AgentCallbackContext(agent=SimpleNamespace(), extra={'_skip_tool': True})
    assert skip_tool_compat.was_skipped(ctx) is True
