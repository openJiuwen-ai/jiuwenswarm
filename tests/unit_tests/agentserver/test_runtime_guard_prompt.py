"""Runtime approval copy shares ordinary Guard structure and keeps resource identity."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openjiuwen.harness.security.permission_engine.core import PermissionEngine
from openjiuwen.harness.security.permission_engine.approve.ask_presentation import build_permission_ask_presentation
from openjiuwen.harness.security.permission_engine.models import (
    PermissionConfirmResponse, PermissionLevel, PermissionResult,
)
from jiuwenswarm.server.runtime.runtime_guard_bridge import RuntimeApprovalRequests, WindowsGuardExecution
from jiuwenswarm.server.runtime.runtime_guard_dispatch import approval_card
from jiuwenswarm.server.runtime.runtime_guard_prompt import runtime_permission_prompt


def card_for(subject, result=None, **kwargs):
    return approval_card({
        "request_id": "dll-runtime:card", "session_id": "session", "tool_call_id": "call",
        "resource": {**subject, "can_remember": True},
        "presentation": runtime_permission_prompt(subject, result, **kwargs),
    })["questions"][0]


def test_program_card_has_shared_sections_and_short_goal(tmp_path):
    subject = {"kind": "program", "exe": str(tmp_path / "runtime" / "usr" / "bin" / "rm.exe"),
               "argv": ["temp_test_1.txt"], "cwd": str(tmp_path)}
    original = deepcopy(subject)
    result = PermissionResult(PermissionLevel.ASK, "builtin[shell_fs_recursive_or_forced_delete]",
                              "删除命令需要用户确认")
    card = card_for(subject, result, source_tool="bash", source_shell="bash")
    body = card["question"]
    assert card["header"] == "助手想要在你的设备上运行程序指令"
    assert card["tool_args"]["call_goal"] == "执行 rm.exe temp_test_1.txt"
    assert body.index("助手想要") < body.index("工具 `bash`") < body.index("待执行指令") < body.index("风险等级")
    assert subject["exe"].replace("\\", "/") in body
    assert str(tmp_path) in body
    assert "授权原因：检测到递归或强制删除" in body
    assert "授权说明：删除命令需要用户确认" in body
    assert "**风险等级：高风险**" in body
    assert "['temp_test_1.txt']" not in body
    assert "本次审批仅针对程序启动" in body
    assert subject == original
    assert {key: card["tool_args"][key] for key in subject} == original
    assert [option["value"] for option in card["options"]] == ["approve", "session_allow", "always_allow", "reject"]
    assert card["authorization_scopes"] == [{"value": "exact", "label": "仅当前对象"}]


@pytest.mark.parametrize("shell", ["bash", "powershell"])
def test_native_arguments_stay_literal_in_body_and_resource(tmp_path, shell):
    from jiuwenswarm.server.runtime.runtime_guard_policy import program_tool_args

    subject = {"kind": "program", "exe": str(tmp_path / "App Space" / "tool.exe"),
               "argv": ["x y", "; echo unexpected", "$env:SECRET", "", "it's", "```"], "cwd": str(tmp_path)}
    original = deepcopy(subject)
    card = card_for(subject, source_tool=shell, source_shell=shell)
    expected = program_tool_args(subject, shell, shell)["command"]
    assert expected in card["question"]
    assert "````text" in card["question"]
    assert card["tool_args"]["argv"] == original["argv"]
    assert subject == original


def test_known_native_delete_uses_sdk_file_effects_and_actual_cwd(tmp_path, monkeypatch):
    from openjiuwen.core.sys_operation.local.shell_operation import ShellOperation

    tools = tmp_path / "tools"
    tools.mkdir()
    bash = tools / "bash.exe"
    rm = tools / "rm.exe"
    for executable in (bash, rm):
        executable.touch()
        executable.chmod(0o755)
    monkeypatch.setattr(ShellOperation, "_resolve_execution_plan",
                        staticmethod(lambda *_args: ([str(bash), "-c", ""], False, "bash")))
    cwd = tmp_path / "actual-workspace"
    cwd.mkdir()
    subject = {"kind": "program", "exe": str(rm), "argv": ["report.txt"], "cwd": str(cwd)}
    card = card_for(subject, source_tool="bash", source_shell="bash")
    assert "涉及的文件操作：" in card["question"]
    assert "- 删除 " in card["question"]
    expected_path = str(cwd / "report.txt").replace("\\", "\\\\").replace("_", "\\_")
    assert expected_path in card["question"]
    from jiuwenswarm.server.runtime.runtime_guard_policy import program_tool_args
    sdk = build_permission_ask_presentation("bash", program_tool_args(subject, "bash", "bash"),
                                           PermissionResult(PermissionLevel.ASK))
    assert f"**风险等级：{sdk.risk_level}风险**" in card["question"]


def test_unknown_program_does_not_guess_file_effects_from_argv(tmp_path):
    subject = {"kind": "program", "exe": str(tmp_path / "unknown.exe"),
               "argv": ["rm", "private.txt"], "cwd": str(tmp_path)}
    card = card_for(subject, source_tool="bash")
    assert "涉及的文件操作：" not in card["question"]
    assert card["tool_args"]["argv"] == ["rm", "private.txt"]


@pytest.mark.parametrize(("action", "label", "risk"), [
    ("read", "读取", "低"), ("write", "写入", "低"), ("delete", "删除", "低"), ("exec", "执行", "低"),
])
def test_file_actions_are_localized_without_losing_identity(tmp_path, action, label, risk):
    path = str(tmp_path / "report.txt")
    subject = {"kind": "file", "accesses": [(path, action)]}
    card = card_for(subject)
    assert card["header"] == f"助手想要{label}你设备上的文件"
    assert card["tool_args"]["call_goal"] == f"{label} report.txt"
    assert "涉及的文件操作：" in card["question"]
    assert f"- {label} " in card["question"]
    assert f"**风险等级：{risk}风险**" in card["question"]
    assert card["tool_args"]["accesses"] == [(path, action)]
    assert len(card["authorization_scopes"]) == (1 if action == "delete" else 2)


def test_mixed_file_request_preserves_each_action_and_policy_reason(tmp_path):
    accesses = [(str(tmp_path / "source.txt"), "delete"), (str(tmp_path / "target.txt"), "write")]
    card = card_for({"kind": "file", "accesses": accesses},
                    PermissionResult(PermissionLevel.ASK, "file_guard:paths[0]", "目标目录受到保护"))
    assert card["header"] == "助手想要访问你设备上的文件"
    assert "- 删除 " in card["question"] and "- 写入 " in card["question"]
    assert "授权原因：检测到受保护的文件路径访问" in card["question"]
    assert "授权说明：目标目录受到保护" in card["question"]
    assert card["tool_args"]["accesses"] == accesses


@pytest.mark.parametrize(("subject", "title", "goal"), [
    ({"kind": "url", "url": "https://example.com/report"}, "获取网页内容", "访问网址：https://example.com/report"),
    ({"kind": "domain", "hostname": "example.com"}, "解析网络域名", "解析域名：example.com"),
    ({"kind": "endpoint", "protocol": "tcp", "address": "127.0.0.1", "port": 443},
     "建立网络连接", "建立 TCP 连接：127.0.0.1:443"),
    ({"kind": "endpoint", "protocol": "udp", "address": "::1", "port": 53},
     "建立网络连接", "建立 UDP 连接：[::1]:53"),
])
def test_network_cards_use_same_title_body_risk_and_reason(subject, title, goal):
    original = deepcopy(subject)
    card = card_for(subject, PermissionResult(PermissionLevel.ASK, "net_guard:defaults", "网络访问需要确认"))
    assert card["header"] == "助手想要" + title
    assert card["tool_args"]["call_goal"] == goal
    assert goal in card["question"]
    assert "风险等级：" in card["question"]
    assert "授权原因：检测到需确认的网络访问" in card["question"]
    assert "授权说明：网络访问需要确认" in card["question"]
    assert subject == original


def test_fallback_card_has_semantic_title_and_no_persistence():
    card = approval_card({"request_id": "dll-runtime:old", "tool_call_id": "call",
                          "resource": {"accesses": [("C:/data/report.txt", "delete")]}})["questions"][0]
    assert card["header"] == "助手想要删除你设备上的文件"
    assert [option["value"] for option in card["options"]] == ["approve", "reject"]
    assert card["authorization_scopes"] == []


@pytest.mark.asyncio
async def test_live_bridge_captures_actual_ask_reason_outside_resource_identity(tmp_path):
    registry = RuntimeApprovalRequests()
    engine = PermissionEngine({"enabled": True, "package_builtin_rules": False}, workspace_root=tmp_path)
    result = PermissionResult(PermissionLevel.ASK, "file_guard:defaults", "真实策略要求确认")
    subject = {"kind": "file", "accesses": [(str(tmp_path / "private.txt"), "read")]}
    events = []

    async def emit(event):
        events.append(event)
        registry.resolve("session", event["request_id"], PermissionConfirmResponse(approved=True))

    execution = WindowsGuardExecution(session_id="session", tool_call_id="call", dll=tmp_path / "guard.dll",
                                      engine=lambda: engine, emit=emit, approvals=registry, source_tool="bash")
    execution.job = SimpleNamespace(contains=lambda _pid: True, close=lambda: None)
    execution._evaluate_resource = AsyncMock(return_value=result)
    try:
        assert await execution.check_resource(123, subject)
        assert events[0]["resource"] == {**subject, "can_remember": False}
        card = approval_card(events[0])["questions"][0]
        assert "授权说明：真实策略要求确认" in card["question"]
        assert "工具 `bash`" in card["question"]
        assert [option["value"] for option in card["options"]] == ["approve", "reject"]
        assert execution.context.matches(subject, execution_id=execution.context.execution_id,
                                         policy_version=execution.context.policy_version)
    finally:
        await execution.close()
