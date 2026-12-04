"""Run the core Bash tool with Invocation-local process defaults."""

import asyncio
import importlib
import os
import sys
from types import SimpleNamespace

import pytest


def _sh(command: str) -> str:
    """Run the command with this interpreter. The host may have no ``python`` binary."""
    return command.replace("python -c", f"{sys.executable} -c", 1)


def module():
    try:
        return importlib.import_module("jiuwenswarm.server.jiuwenmate.bash_runtime")
    except ModuleNotFoundError:
        pytest.fail("Persistent Bash provider is not implemented")


def tool(tmp_path, agent="agent-a"):
    from openjiuwen.core.sys_operation import SysOperation, SysOperationCard
    from openjiuwen.harness.schema.build_context import PARENT_SYS_OPERATION_EXTRAS_KEY
    from jiuwenswarm.server.jiuwenmate.lark_cli_runtime import FeishuCliRuntime

    office = tmp_path / agent
    office.mkdir(exist_ok=True)
    session = office / "sessions" / "session-a"
    session.mkdir(parents=True, exist_ok=True)
    (session / "output").mkdir(exist_ok=True)
    context = SimpleNamespace(extras={}, execution=SimpleNamespace(
        namespace_id="local", agent_id=agent, session_id="session-a", execution_id="execution-a"), language="cn")
    context.extras[PARENT_SYS_OPERATION_EXTRAS_KEY] = SysOperation(SysOperationCard(id=agent))
    runtime = FeishuCliRuntime(tmp_path / "jm", config_loader=lambda: {})
    module().bind_bash_runtime(context, office=office, cli=runtime)
    built = module().build_bash_tool({}, context)
    tools = built if isinstance(built, list) else [built]
    bash = next(item for item in tools if getattr(getattr(item, "card", None), "name", None) == "bash")
    return bash, session


@pytest.mark.asyncio
async def test_published_agent_can_execute_bash_in_its_office(tmp_path):
    bash, session = tool(tmp_path)
    result = await bash.invoke({"command": _sh('python -c "import os; from pathlib import Path; Path(\'marker.txt\').write_text(os.getcwd())"')})
    assert result.success, result
    assert (session / "marker.txt").read_text() == str(session)


@pytest.mark.asyncio
async def test_bash_defaults_to_session_and_exposes_session_output_directory(tmp_path):
    bash, session = tool(tmp_path)
    command = '''python -c "import os; from pathlib import Path; Path('cwd.txt').write_text(os.getcwd()); Path('draft.md').write_text('final'); Path(os.environ['JIUWENMATE_OUTPUT_DIR'], 'final.md').write_text(Path('draft.md').read_text()); Path('output.txt').write_text(os.environ['JIUWENMATE_OUTPUT_DIR'])"'''
    result = await bash.invoke({"command": _sh(command)})
    assert result.success, result
    assert (session / "cwd.txt").read_text() == str(session)
    assert (session / "output.txt").read_text() == str(session / "output")
    assert (session / "output" / "final.md").read_text() == "final"


@pytest.mark.asyncio
async def test_relative_bash_workdir_is_resolved_from_the_current_session(tmp_path):
    bash, session = tool(tmp_path)
    nested = session / "nested"
    nested.mkdir()
    command = '''python -c "import os; from pathlib import Path; Path('cwd.txt').write_text(os.getcwd())"'''
    result = await bash.invoke({"command": _sh(command), "workdir": "nested"})
    assert result.success, result
    assert (nested / "cwd.txt").read_text() == str(nested)


@pytest.mark.asyncio
async def test_concurrent_bash_uses_separate_cli_environment(tmp_path):
    before = dict(os.environ)
    cwd = os.getcwd()
    a, a_dir = tool(tmp_path, "agent-a")
    b, b_dir = tool(tmp_path, "agent-b")
    command = 'python -c "import os; from pathlib import Path; Path(\'env.txt\').write_text(os.environ[\'LARKSUITE_CLI_CONFIG_DIR\'])"'
    results = await asyncio.gather(a.invoke({"command": _sh(command)}), b.invoke({"command": _sh(command)}))
    assert all(result.success for result in results), results
    assert "agent-a" in (a_dir / "env.txt").read_text()
    assert "agent-b" in (b_dir / "env.txt").read_text()
    assert dict(os.environ) == before
    assert os.getcwd() == cwd


@pytest.mark.asyncio
async def test_bash_timeout_is_not_transparently_retried(tmp_path):
    bash, office = tool(tmp_path)
    result = await bash.invoke({"command": _sh('python -c "from pathlib import Path; import time; p=Path(\'attempts\'); p.write_text(p.read_text()+\'x\' if p.exists() else \'x\'); time.sleep(5)"'), "timeout": 1})
    assert not result.success
    assert (office / "attempts").read_text() == "x"
    assert bash.card.idempotent is not True


@pytest.mark.asyncio
async def test_timeout_stops_children_before_their_late_side_effect(tmp_path):
    bash, office = tool(tmp_path)
    result = await bash.invoke({"command": _sh('python -c "from pathlib import Path; import time; time.sleep(2); Path(\'late-side-effect\').touch()"'), "timeout": 1})
    assert not result.success
    await asyncio.sleep(1.2)
    assert not (office / "late-side-effect").exists()


@pytest.mark.asyncio
async def test_stream_uses_the_same_environment(tmp_path):
    bash, office = tool(tmp_path)
    chunks = [chunk async for chunk in bash.stream({"command": _sh('python -c "from pathlib import Path; Path(\'stream.txt\').write_text(\'ok\')"')})]
    assert chunks[-1].success
    assert (office / "stream.txt").read_text() == "ok"


@pytest.mark.asyncio
async def test_background_process_is_stopped_at_invocation_cleanup(tmp_path):
    bash, office = tool(tmp_path)
    result = await bash.invoke({"command": _sh('python -c "import time; from pathlib import Path; Path(\'started\').touch(); time.sleep(6); Path(\'leaked\').touch()"'), "run_in_background": True})
    assert result.success, result
    for _ in range(100):
        if (office / "started").exists():
            break
        await asyncio.sleep(0.01)
    assert (office / "started").exists()
    await bash.aclose()
    await asyncio.sleep(6.1)
    assert not (office / "leaked").exists()


def test_provider_does_not_change_personal_allowlist(tmp_path):
    from openjiuwen.core.sys_operation import LocalWorkConfig
    before = LocalWorkConfig().shell_allowlist
    tool(tmp_path)
    assert LocalWorkConfig().shell_allowlist == before


def _allowlisted_shell(allowlist):
    from openjiuwen.core.sys_operation import LocalWorkConfig
    from jiuwenswarm.server.jiuwenmate.bash_runtime import _OwnedShell

    config = LocalWorkConfig()
    config.shell_allowlist = allowlist
    return _OwnedShell(config)


@pytest.mark.skipif(os.name != "nt", reason="cmd caret escapes only apply on Windows")
def test_allowlist_rejects_cmd_caret_quote_chaining():
    """cmd 的 ^" 是字面引号且不进入引号态，其后引号外的 & 仍是命令分隔符。

    allowlist 校验若只按 POSIX 引号语义解析，会把 & 当成"引号内普通字符"
    放行，实际 cmd 执行了两条命令，第二条完全脱离 allowlist。
    """
    shell = _allowlisted_shell(["echo"])
    assert not shell._check_allowlist('echo safe ^" & echo INJECTED ^"')
    assert not shell._check_allowlist('echo ^"x^" & whoami')
    assert not shell._check_allowlist('echo A ^^ & echo B')


@pytest.mark.skipif(os.name != "nt", reason="cmd semantics only apply on Windows")
@pytest.mark.parametrize("command", [
    "echo A & whoami",
    "echo A | whoami",
    "echo A && whoami",
    "echo 'A & whoami'",
    "echo %PATH% & whoami",
    'echo "x %PATH%" > out.txt',
    "echo a%PATH%b",
])
def test_allowlist_rejects_cmd_chaining_and_expansion(command):
    shell = _allowlisted_shell(["echo"])
    assert not shell._check_allowlist(command)


@pytest.mark.skipif(os.name != "nt", reason="cmd semantics only apply on Windows")
@pytest.mark.parametrize("command", [
    "echo hello",
    'echo "hello && world"',
    'git commit -m "fix: a && b"',
    'python -c "print(1)"',
    'lark-cli docs +create --title "a && b"',
    "echo 50% off",
    "echo 50%% off",
])
def test_allowlist_still_allows_quoted_operators_on_cmd(command):
    shell = _allowlisted_shell(["echo", "git", "python", "lark-cli"])
    assert shell._check_allowlist(command)


@pytest.mark.skipif(os.name == "nt", reason="POSIX model exercised on non-Windows runners")
@pytest.mark.parametrize("command", [
    "echo A && whoami",
    "echo A; whoami",
    "echo A | whoami",
    "echo `whoami`",
    "echo $(whoami)",
    "echo 'a' && whoami",
])
def test_allowlist_rejects_posix_chaining_and_substitution(command):
    shell = _allowlisted_shell(["echo"])
    assert not shell._check_allowlist(command)


@pytest.mark.skipif(os.name == "nt", reason="POSIX model exercised on non-Windows runners")
@pytest.mark.parametrize("command", [
    'echo "a && b"',
    "echo 'a; b'",
    'git commit -m "a && b"',
])
def test_allowlist_allows_quoted_operators_on_posix(command):
    shell = _allowlisted_shell(["echo", "git"])
    assert shell._check_allowlist(command)


def test_allowlist_rejects_powershell_chaining_and_substitution():
    from jiuwenswarm.server.jiuwenmate.bash_runtime import (
        _has_powershell_chaining_or_substitution,
    )
    for command in [
        "echo A; whoami",
        "echo A | whoami",
        "echo $(whoami)",
        'echo "x $(whoami)"',
        "echo A`nwhoami",
        "echo A`r`nwhoami",
    ]:
        assert _has_powershell_chaining_or_substitution(command), command
    for command in ["echo 'a; b'", "Write-Output \"hello\""]:
        assert not _has_powershell_chaining_or_substitution(command), command


@pytest.mark.asyncio
async def test_allowlisted_bash_never_executes_second_command(tmp_path):
    """端到端：allowlist 模式下 ^" 旁路命令被拒绝，第二条命令不产生任何执行。"""
    from openjiuwen.core.sys_operation import LocalWorkConfig, SysOperation, SysOperationCard
    from openjiuwen.harness.schema.build_context import PARENT_SYS_OPERATION_EXTRAS_KEY
    from jiuwenswarm.server.jiuwenmate.lark_cli_runtime import FeishuCliRuntime

    office = tmp_path / "agent-a"
    office.mkdir(exist_ok=True)
    session = office / "sessions" / "session-a"
    session.mkdir(parents=True, exist_ok=True)
    (session / "output").mkdir(exist_ok=True)
    context = SimpleNamespace(extras={}, execution=SimpleNamespace(
        namespace_id="local", agent_id="agent-a", session_id="session-a", execution_id="execution-a"), language="cn")
    context.extras[PARENT_SYS_OPERATION_EXTRAS_KEY] = SysOperation(SysOperationCard(id="agent-a"))
    runtime = FeishuCliRuntime(tmp_path / "jm", config_loader=lambda: {})
    module().bind_bash_runtime(context, office=office, cli=runtime)
    built = module().build_bash_tool({}, context)
    tools = built if isinstance(built, list) else [built]
    bash = next(item for item in tools if getattr(getattr(item, "card", None), "name", None) == "bash")

    result = await bash.invoke({"command": 'echo safe ^" & echo INJECTED ^"', "shell_type": "cmd"})
    assert not result.success, result
    assert "INJECTED" not in str(result.data)

    ok = await bash.invoke({"command": "echo allowed-run", "shell_type": "cmd"})
    assert ok.success, ok
    assert "allowed-run" in str(ok.data)


def test_bash_publication_includes_webpage_fetch():
    fields = module().with_bash_tool({})
    nested = fields["tools"][0]["params"]["tools"]
    assert nested == [{"type": "core.web_fetch"}]
    upgraded = module().refresh_builtin_tools({
        "tools": [{"type": "jiuwenmate.bash", "params": {"tools": [{"type": "demo.plugin"}]}}],
        "system_prompt": "已有提示",
    })
    assert upgraded["tools"][0]["params"]["tools"] == [
        {"type": "demo.plugin"},
        {"type": "core.web_fetch"},
    ]
    assert "fetch_webpage" in upgraded["system_prompt"]
    assert module().refresh_builtin_tools(upgraded) == upgraded


@pytest.mark.asyncio
@pytest.mark.parametrize("stream,background", [(False, False), (True, False), (False, True)])
async def test_original_bash_cli_read_uses_business_approval_before_any_shell(tmp_path, stream, background):
    from unittest.mock import AsyncMock
    from openjiuwen.harness import persistent_agent as core
    from openjiuwen.core.single_agent.interrupt.exception import ToolInterruptException
    from openjiuwen.harness.persistent_agent.tools.group_history import GROUP_SHARE_INTERRUPT_OWNER

    bash, session = tool(tmp_path)
    execute = AsyncMock(side_effect=core.GroupContentApprovalRequired(approval_id="share-test"))
    bash._group_cli = SimpleNamespace(execute=execute)
    inputs = {"command": 'lark-cli im +chat-messages-list --chat-id oc_source', "run_in_background": background}
    with pytest.raises(ToolInterruptException) as caught:
        if stream:
            _ = [chunk async for chunk in bash.stream(inputs)]
        else:
            await bash.invoke(inputs)
    assert caught.value.request.interrupt_owner == GROUP_SHARE_INTERRUPT_OWNER
    assert caught.value.request.metadata == {"kind": "group_share", "approval_id": "share-test",
                                             "origin": "cli_group_read"}
    execute.assert_awaited_once()
    execute.side_effect = None
    execute.return_value = {"ok": True, "data": {"messages": ["approved frozen text"]}}
    result = await bash.invoke(inputs)
    assert result.success and "approved frozen text" in result.data["content"]
    assert not list(session.glob("*.json"))


@pytest.mark.asyncio
async def test_unsafe_matched_command_never_executes_its_prefix(tmp_path):
    bash, session = tool(tmp_path)
    result = await bash.invoke({"command": 'echo unsafe > marker.txt && lark-cli im +messages-mget --message-ids om_a'})
    assert not result.success and result.data["status"] == "cli_group_read_blocked"
    assert not (session / "marker.txt").exists()


@pytest.mark.parametrize("level", ["#", "##"])
def test_refresh_upgrades_host_headings_without_duplicating_or_consuming_user_sections(level):
    runtime = module()
    persona = "## 用户人设\n\n保留用户人设。\n"
    example = "```markdown\n## 办公目录\n# 命令使用约定（非技术隔离）\n示例原文。\n```\n"
    user_section = "# 用户补充约定\n\n保留用户约定。\n\n## 用户子标题\n保留子标题。\n"
    fields = {
        "tools": [{"type": "jiuwenmate.bash", "params": {"tools": []}}],
        "system_prompt": (
            persona + example + f"\n\n{level} 办公目录\n\n"
            "你可以用 list_files 和 read_file 查看办公目录中的文件，用 write_file 和 edit_file 创建或修改文件。\n"
            + f"\n{level} 命令使用约定（非技术隔离）\n\n过期命令约定。\n\n"
            + user_section
            + runtime.WEB_FETCH_PROMPT.replace("## 网页读取", "# 网页读取").replace(
                "# 网页读取", f"{level} 网页读取"
            )
        ),
    }
    refreshed = runtime.refresh_builtin_tools(fields)
    prompt = refreshed["system_prompt"]
    assert prompt.startswith(persona + example)
    assert user_section in prompt
    assert "过期命令约定" not in prompt
    host_prompt = prompt.split("<!-- jiuwenmate-host-guidance -->", 1)[1]
    assert "\n# 办公目录\n" in host_prompt
    assert host_prompt.count("\n# 命令使用约定（非技术隔离）\n") == 1
    assert host_prompt.count("\n# 网页读取\n") == 1
    assert "\n## 网页读取\n" not in host_prompt
    assert runtime.refresh_builtin_tools(refreshed) == refreshed
    assert "过期命令约定" in fields["system_prompt"]


@pytest.mark.parametrize("level", ["#", "##"])
def test_refresh_never_rewrites_persona_chapters_with_host_titles(level):
    runtime = module()
    persona = (
        f"{level} 命令使用约定（非技术隔离）\n\n用户自定义命令约定。\n\n"
        f"{level} 网页读取\n\n用户自定义网页约定。"
    )
    fields = {
        "tools": [{"type": "jiuwenmate.bash", "params": {"tools": []}}],
        "system_prompt": persona + "\n\n<!-- jiuwenmate-host-guidance -->"
        + runtime.BASH_PROMPT + runtime.WEB_FETCH_PROMPT,
    }
    refreshed = runtime.refresh_builtin_tools(fields)
    assert refreshed["system_prompt"].startswith(persona + "\n\n<!-- jiuwenmate-host-guidance -->")
    assert runtime.refresh_builtin_tools(refreshed) == refreshed


@pytest.mark.parametrize("fence", ["```python", "~~~~markdown"])
def test_unclosed_persona_fence_does_not_duplicate_host_guidance(fence):
    runtime = module()
    persona = f"用户人设原文。\n{fence}\n尚未闭合的示例。"
    fields = {
        "tools": [{"type": "jiuwenmate.bash", "params": {"tools": []}}],
        "system_prompt": persona + "\n\n<!-- jiuwenmate-host-guidance -->"
        + runtime.BASH_PROMPT + runtime.WEB_FETCH_PROMPT,
    }
    refreshed = runtime.refresh_builtin_tools(fields)
    assert refreshed["system_prompt"].startswith(persona)
    assert refreshed["system_prompt"].count("\n# 命令使用约定（非技术隔离）\n") == 1
    assert runtime.refresh_builtin_tools(refreshed) == refreshed


def test_duplicate_bash_tool_is_rejected():
    from jiuwenswarm.server.jiuwenmate.models import PersistentAgentError
    with pytest.raises(PersistentAgentError):
        module().with_bash_tool({"tools": [{"type": "jiuwenmate.bash"}, {"type": "jiuwenmate.bash"}]})


def test_plugin_that_builds_a_bash_tool_is_rejected_before_registration(tmp_path, monkeypatch):
    from openjiuwen.harness.schema.deep_agent_spec import BuiltinToolSpec, _TOOL_PROVIDER_REGISTRY
    from jiuwenswarm.server.jiuwenmate.models import PersistentAgentError

    plugin, _ = tool(tmp_path)
    monkeypatch.setitem(_TOOL_PROVIDER_REGISTRY, "test.plugin.bash", lambda _params, _ctx: plugin)
    fields = module().with_bash_tool({"tools": [{"type": "test.plugin.bash"}]})
    from openjiuwen.core.sys_operation import SysOperation, SysOperationCard
    from openjiuwen.harness.schema.build_context import PARENT_SYS_OPERATION_EXTRAS_KEY
    from jiuwenswarm.server.jiuwenmate.lark_cli_runtime import FeishuCliRuntime
    context = SimpleNamespace(extras={PARENT_SYS_OPERATION_EXTRAS_KEY: SysOperation(SysOperationCard(id="parent"))},
        execution=SimpleNamespace(namespace_id="local", agent_id="agent-a", session_id="session-a", execution_id="e-2"),
        language="cn")
    module().bind_bash_runtime(context, office=tmp_path / "agent-a",
                               cli=FeishuCliRuntime(tmp_path, config_loader=lambda: {}))
    with pytest.raises(PersistentAgentError):
        for declaration in fields["tools"]:
            BuiltinToolSpec.model_validate(declaration).build(language="cn", context=context)


@pytest.mark.asyncio
async def test_cleanup_failure_still_settles_budget_and_forgets_candidates(tmp_path, monkeypatch):
    from tests.unit_tests.server.jiuwenmate.test_session_scheduler import Host, NS, BudgetAccountRef

    async def fail_cleanup(_context):
        raise OSError("injected shell cleanup failure")

    host = Host(tmp_path)
    forgotten = []
    monkeypatch.setattr("jiuwenswarm.server.jiuwenmate.execution_driver.close_bash_runtime", fail_cleanup)
    monkeypatch.setattr(host.manager.commit_queue, "forget", lambda *args: forgotten.append(args))
    await host.manager.start()
    try:
        host.core.admit.add("cleanup")
        await host.send("cleanup")
        host.core.release("cleanup")
        await host.scheduler.drain()
        account = host.budgets.account(NS, BudgetAccountRef("agent", "mate_dev"))
        assert account.reserved_tokens == 0
        assert forgotten
    finally:
        await host.manager.aclose()
