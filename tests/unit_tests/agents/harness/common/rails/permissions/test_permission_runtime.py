# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版宿主侧常规 ASK 判定与无人值守拒绝审计的单元测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
    is_routine_session_ask,
    reject_unattended_ask,
)


def _result(matched_rule="", **extra):
    return SimpleNamespace(matched_rule=matched_rule, reason="requires approval", **extra)


@pytest.mark.parametrize(
    "matched_rule",
    [
        "tools.bash",
        "tools.write_file",
        "tools.read_file",
        "default",
        "tiered_policy:fallback(no_config)",
        "tiered_policy:shell_subcommands:echo hi=>tools.bash+ls=>tools.bash",
        "tiered_policy:shell_subcommands:npm test=>tools.bash+ls=>default",
    ],
)
def test_is_routine_session_ask_accepts_baseline_rules(matched_rule: str):
    """tools.* / default / 无配置兜底 / 全常规子命令的复合命令可单次放行。"""
    assert is_routine_session_ask(_result(matched_rule), "bash") is True


@pytest.mark.parametrize(
    ("matched_rule", "tool_name"),
    [
        ("tiered_policy:rules:rules[session_rm_delete]", "bash"),
        ("tiered_policy:builtin:builtin[shell_fs_recursive_or_forced_delete]", "bash"),
        ("tiered_policy:defaults:defaults.*", "unknown_tool_xyz"),
        ("defaults.*", "unknown_tool_xyz"),
        ("tiered_policy:shell_subcommands:rm -rf build=>tiered_policy:rules:rules[rm]+ls=>tools.bash", "bash"),
        ("tiered_policy:shell_subcommands:ls=>tiered_policy:fallback", "bash"),
        ("tiered_policy:shell_subcommands:fallback", "bash"),
        ("tools.write_file|file_guard:defaults", "write_file"),
        ("", "bash"),
        (None, "bash"),
        ("tools.mcp_exec_command", "mcp_exec_command"),
        ("tools.create_terminal", "create_terminal"),
        ("tools.acp_chat", "acp_chat"),
        ("tools.skill_acceleration_exec", "skill_acceleration_exec"),
    ],
)
def test_is_routine_session_ask_preserves_redlines(matched_rule, tool_name: str):
    """显式规则 / 内置高危 / defaults / 合并守卫 / 任意命令工具均保留确认。"""
    assert is_routine_session_ask(_result(matched_rule), tool_name) is False


def test_is_routine_session_ask_preserves_guard_and_risk_signals():
    """敏感路径、外部路径与高风险信号不得被 tools 基线吞掉。"""
    assert is_routine_session_ask(
        _result("tools.read_file", external_paths=["/workspace/.env"]), "read_file"
    ) is False
    assert is_routine_session_ask(
        _result("tools.read_file", ask_accesses=[("/workspace/.env", "read")]), "read_file"
    ) is False
    assert is_routine_session_ask(_result("tools.bash", risk_level="high"), "bash") is False
    assert is_routine_session_ask(_result("tools.bash", risk_level="HIGH"), "bash") is False
    assert is_routine_session_ask(_result("tools.bash", undetermined=True), "bash") is False
    assert is_routine_session_ask(
        _result("tools.bash", manual_approval_required=True), "bash"
    ) is False


def test_is_routine_session_ask_tolerates_missing_result():
    """result 缺失或属性缺失时按红线处理（fail-closed）。"""
    assert is_routine_session_ask(None, "bash") is False
    assert is_routine_session_ask(object(), "bash") is False


def test_reject_unattended_ask_logs_audit_summary():
    """审计日志包含会话、工具、来源与截断后的参数摘要。"""
    args = {"command": "rm -rf " + "x" * 500}
    calls = []

    def _warning(*warning_args, **kwargs):
        calls.append(warning_args)

    reject_unattended_ask(
        session_id="cron_1",
        tool_name="bash",
        tool_args=args,
        result=_result("tiered_policy:rules:rules[rm]"),
        audit_logger=SimpleNamespace(warning=_warning),
    )
    assert len(calls) == 1
    format_string, session_id, tool_name, matched_rule, reason, args_summary = calls[0]
    assert "[permission.unattended.reject]" in format_string
    assert "session_id=%s" in format_string
    assert "tool=%s" in format_string
    assert "matched_rule=%s" in format_string
    assert session_id == "cron_1"
    assert tool_name == "bash"
    assert matched_rule == "tiered_policy:rules:rules[rm]"
    assert reason == "requires approval"
    # 参数摘要截断到 200 字符
    assert len(args_summary) == 200


def test_reject_unattended_ask_handles_unserializable_args():
    """不可序列化参数记 <unserializable>，不抛异常；matched_rule 为空时审计为 None。"""
    calls = []
    reject_unattended_ask(
        session_id="cron_1",
        tool_name="bash",
        tool_args=object(),
        result=_result(None),
        audit_logger=SimpleNamespace(warning=lambda *a, **k: calls.append(a)),
    )
    assert calls[0][-1] == "<unserializable>"
    assert calls[0][3] is None


def test_reject_unattended_ask_none_args_uses_empty_summary():
    """tool_args 为 None 时审计参数为空串。"""
    calls = []

    def _warning(*args, **kwargs):
        calls.append(args)

    reject_unattended_ask(
        session_id="cron_1",
        tool_name="bash",
        tool_args=None,
        result=_result("tools.bash"),
        audit_logger=SimpleNamespace(warning=_warning),
    )
    assert calls and calls[0][-1] == ""
