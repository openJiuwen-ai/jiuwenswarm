"""Process CLI keeps conservative shell commands on the human approval path.

L6 双轨合并后，保守判定由 shield ``undetermined_shell_guard`` 组件在 manager
判定之内产出（``undetermined`` / ``manual_approval_required`` 标记），宿主
ProcessCliAdmissionPolicy 收敛为结果消费者。本文件锁定：
- rail 配置强制携带 ``undetermined_shell_guard.enabled=true``，快照刷新等
  部分更新不得静默关闭组件（防回退）；
- 组件判定与决策路径逐类对拍（以 shield 组件输出为准）：动态字符、glob、
  复合 AST、输入/输出重定向、未知命令、空 accesses、简单命令放行；
- Process CLI 宿主编排：非交互拒绝（d5 裁决③，宿主确认回调直接拒绝）、
  不可判定命令不给会话自动确认、不落持久规则、人工授权提示语与元数据；
- manager 策略结论（file_guard workspace 边界、显式 deny、开关语义）经 rail
  入口不变。
"""

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from agent_shield.tool_permission.undetermined_guard import UndeterminedShellGuardComponent
from openjiuwen.core.foundation.llm import ToolCall
from openjiuwen.core.sys_operation.cwd import _cwd_state, init_cwd
from openjiuwen.harness.security import PermissionConfirmResponse, PermissionLevel, PermissionResult
from openjiuwen.harness.security.host import ToolPermissionHost
from openjiuwen.harness.security.permission_checks import check_tool_permission

from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail
from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import (
    _ManagerEngineView, JiuwenSwarmPermissionInterruptRail,
)
from jiuwenswarm.channels.process_cli.permissions import (
    ProcessCliAdmissionPolicy, ProcessCliPermissionInterruptRail,
)
from jiuwenswarm.runtime.run_context import CURRENT_RUN_CONTEXT, RunContext

# auto 模式下 PolicyEvaluation.manual_approval_required 的决策接线属 auto
# permission 子系统，不在 L6 双轨合并范围；保守 shell 判定本身已随 shield
# undetermined_shell_guard 组件恢复。
_DEFERRED_AUTO_MANUAL_MARKER = (
    "auto-mode manual-approval marker wiring (PolicyEvaluation) belongs to the "
    "auto permission subsystem and is out of the L6 dual-track merge scope"
)


@pytest.fixture
def boundary(tmp_path):
    project = tmp_path / "project"
    outside = tmp_path / "shared space"
    project.mkdir()
    outside.mkdir()
    token = _cwd_state.set(None)
    init_cwd(str(project), project_root=str(project), workspace=str(project))
    config = {
        "enabled": True, "schema": "tiered_policy", "mode": "manual",
        "package_builtin_rules": False, "defaults": {"*": "allow"},
        "tools": {"bash": "allow", "write_file": "allow"},
        "shell_guard": {"unknown_structure": False, "interpreter_sink": False},
        # develop 引擎没有命令白名单；迁移映射为显式关闭（缺省键会启用
        # shield 的默认 30 条白名单，语义见 test_shell_allowlist_defaults）。
        "shell_allowlist": None,
        "file_guard": {"enabled": True,
                       "defaults": {"read": "ask", "write": "ask", "exec": "ask"},
                       "workspace": {"read": "allow", "write": "allow", "exec": "ask"}},
    }
    try:
        yield SimpleNamespace(project=project, outside=outside, config=config)
    finally:
        _cwd_state.reset(token)


def _admission(h, config=None):
    return ProcessCliAdmissionPolicy(
        deepcopy(config or h.config), workspace_root_provider=lambda: str(h.project),
    )


def _cli_rail(h, config=None, **host_kwargs):
    return ProcessCliPermissionInterruptRail(
        config=deepcopy(config or h.config), tool_names=[], llm=None, model_name=None,
        host=ToolPermissionHost(resolve_workspace_dir=lambda: h.project, **host_kwargs),
    )


def _call(name, args):
    return ToolCall(id="call", type="function", name=name, arguments=json.dumps(args))


def _guard_component(h):
    """Shield guard configured exactly like the process_cli rail publishes it."""
    component = UndeterminedShellGuardComponent()
    component.configure({
        "enabled": True,
        "undetermined_shell_guard": {"enabled": True},
        "file_guard": {"enabled": True},
        "categories": {"shell": ["bash", "powershell"]},
        "runtime": {"workspace_root": str(h.project)},
    })
    return component


@pytest.fixture
def noninteractive():
    token = CURRENT_RUN_CONTEXT.set(RunContext(supports_permission_approval=False))
    try:
        yield
    finally:
        CURRENT_RUN_CONTEXT.reset(token)


@pytest.mark.parametrize("tool_name,arguments", [
    ("write_file", {"file_path": "{outside}/out.txt", "content": "BLOCKED"}),
    ("bash", {"command": "printf BLOCKED > '{outside}/out.txt'"}),
    ("bash", {"command": "echo BLOCKED>'{outside}/out.txt'"}),
])
async def test_noninteractive_requests_deny_instead_of_asking(boundary, noninteractive, tool_name, arguments):
    args = {key: value.format(outside=boundary.outside.as_posix()) for key, value in arguments.items()}
    asked = []

    async def confirm(request):
        asked.append(request)
        return PermissionConfirmResponse(approved=True)

    rail = _cli_rail(boundary, request_permission_confirmation=confirm)
    ctx = SimpleNamespace(session=None, extra={})
    decision = await rail.resolve_interrupt(ctx, _call(tool_name, args), None, {})
    assert type(decision).__name__ == "RejectResult"
    # 非交互拒绝由宿主确认回调直接给出（d5 裁决③），不发起 UI 询问。
    assert asked == []
    assert "process_cli:noninteractive_approval_denied" in str(getattr(decision, "tool_result", ""))
    assert not (boundary.outside / "out.txt").exists()


@pytest.mark.parametrize("tool_name,arguments", [
    ("bash", {"command": "python writer.py"}),
])
async def test_unresolved_effects_stay_on_manual_approval(boundary, tool_name, arguments):
    """Manager markers (shield guard) drive the flow onto the human approval path."""
    args = {key: value.format(outside=boundary.outside.as_posix()) for key, value in arguments.items()}
    asked = []

    async def confirm(request):
        asked.append(request)
        return PermissionConfirmResponse(approved=True)

    rail = _cli_rail(boundary, request_permission_confirmation=confirm)
    ctx = SimpleNamespace(session=None, extra={})
    decision = await rail.resolve_interrupt(ctx, _call(tool_name, args), None, {})
    assert type(decision).__name__ == "ApproveResult"
    assert len(asked) == 1
    result = asked[0].result
    assert result.undetermined is True
    assert result.manual_approval_required is True
    # 不可判定命令不给会话自动确认（消费点②③）。
    assert asked[0].auto_confirm_key == ""


async def test_file_guard_deny_wins_over_undetermined_markers(boundary):
    """Strictest merge: an explicit file_guard deny is not masked by the markers."""
    asked = []

    async def confirm(request):
        asked.append(request)
        return PermissionConfirmResponse(approved=True)

    rail = _cli_rail(boundary, request_permission_confirmation=confirm)
    ctx = SimpleNamespace(session=None, extra={})
    decision = await rail.resolve_interrupt(
        ctx,
        _call("powershell", {"command": "$d='C:/x/y'; Set-Content (Join-Path $d 'out.txt') BLOCKED"}),
        None, {},
    )
    assert type(decision).__name__ == "RejectResult"
    assert asked == []


async def test_noninteractive_requests_keep_trusted_writes_and_disabled_guards(boundary, noninteractive):
    rail = _cli_rail(boundary)
    ctx = SimpleNamespace(session=None, extra={})
    for tool_name, args in [
        ("write_file", {"file_path": str(boundary.project / "ok.txt"), "content": "OK"}),
        ("powershell", {"command": f"Set-Content -LiteralPath '{boundary.project / 'ok.txt'}' -Value OK"}),
    ]:
        decision = await rail.resolve_interrupt(ctx, _call(tool_name, args), None, {})
        assert type(decision).__name__ == "ApproveResult"
    for disabled in ["permissions", "file_guard"]:
        config = deepcopy(boundary.config)
        if disabled == "permissions":
            config["enabled"] = False
        else:
            config["file_guard"]["enabled"] = False
        rail = _cli_rail(boundary, config)
        decision = await rail.resolve_interrupt(
            ctx, _call("bash", {"command": "python writer.py"}), None, {},
        )
        assert type(decision).__name__ == "ApproveResult"


async def test_noninteractive_rejection_cannot_be_replaced_by_scene_or_cached_approval(
    boundary, noninteractive, tool_name="write_file",
):
    async def scene(_inp):
        return ("approve",)

    async def confirm(_request):
        pytest.fail("Non-interactive execution must not request approval")

    rail = _cli_rail(
        boundary,
        permission_scene_hook=scene, request_permission_confirmation=confirm,
    )
    args = {"file_path": str(boundary.outside / "out.txt"), "content": "BLOCKED"}
    ctx = SimpleNamespace(session=None, extra={})
    decision = await rail.resolve_interrupt(
        ctx, _call(tool_name, args), {"approved": True}, {"": True, "write_file": True},
    )
    assert type(decision).__name__ == "RejectResult"


# 判定矩阵对拍（以 shield 组件输出为准）：每个形态先取组件判定，再验证
# process_cli 决策路径在同一命令上给出等价的人工闸门。命令方言与工具配对，
# 避免撞上 host_guard 的 shell_mismatch（另一组件的既有职责）。
_VERDICT_MATRIX = [
    ("dynamic_chars", "bash", {"command": "cat $UNSET_VAR/readme.txt"}, "dynamic_or_empty_command"),
    ("empty_command", "bash", {"command": "   "}, "dynamic_or_empty_command"),
    ("glob_chars", "bash", {"command": "cat *.txt"}, "glob_characters"),
    ("compound_ast", "bash", {"command": "cat a.txt && cat b.txt"}, "compound_command"),
    ("input_redirect", "bash", {"command": "cat < in.txt"}, "input_redirection"),
    ("output_redirect", "bash", {"command": "cat > out.txt"}, "output_redirection"),
    ("unknown_command", "bash", {"command": "python script.py"}, "unknown_command"),
    ("unknown_command_flag", "bash", {"command": "rm --files0-from list.txt"}, "unknown_command"),
    ("empty_native_accesses", "bash", {"command": "cat"}, "empty_native_accesses"),
]


@pytest.mark.parametrize("case_id,tool_name,args,expected_reason", _VERDICT_MATRIX)
async def test_conservative_verdicts_match_shield_component(boundary, case_id, tool_name, args, expected_reason):
    """Every conservative shape reaches the human gate with the component's markers."""
    component = _guard_component(boundary)
    verdict = await component.evaluate(tool_name, args)
    assert verdict is not None, case_id
    assert verdict.undetermined is True
    assert verdict.undetermined_reason == expected_reason
    assert verdict.manual_approval_required is True

    asked = []

    async def confirm(request):
        asked.append(request)
        return PermissionConfirmResponse(approved=True)

    rail = _cli_rail(boundary, request_permission_confirmation=confirm)
    ctx = SimpleNamespace(session=None, extra={})
    decision = await rail.resolve_interrupt(ctx, _call(tool_name, args), None, {})
    assert type(decision).__name__ == "ApproveResult", case_id
    assert len(asked) == 1, case_id
    result = asked[0].result
    assert result.undetermined is True, case_id
    assert result.undetermined_reason == expected_reason, case_id
    assert result.manual_approval_required is True, case_id
    assert asked[0].auto_confirm_key == "", case_id


@pytest.mark.parametrize("args", [
    # 操作数必须带路径形状（./ 前缀）：sh 分支的 native 抽取只认含 / 的
    # token，裸文件名在 Linux 上提取为空，guard 会保守转人工而非弃权。
    {"command": "cat ./README.md"},
    {"command": "echo OK"},
])
async def test_statically_resolvable_commands_keep_policy_verdict(boundary, args):
    """The component abstains and the plain policy verdict stands (no forced gate)."""
    component = _guard_component(boundary)
    assert await component.evaluate("bash", args) is None

    asked = []

    async def confirm(request):
        asked.append(request)
        return PermissionConfirmResponse(approved=True)

    rail = _cli_rail(boundary, request_permission_confirmation=confirm)
    ctx = SimpleNamespace(session=None, extra={})
    decision = await rail.resolve_interrupt(ctx, _call("bash", args), None, {})
    assert type(decision).__name__ == "ApproveResult"
    assert asked == []


async def test_execution_tools_stay_on_human_gate_even_when_policy_allows(boundary):
    """执行类工具在 Process CLI 必须人工批准：manager 策略放行不豁免门闩。

    旧 ``ProcessCliPermissionEngine`` 把这类调用的判定级别抬成 ASK；迁移后
    判定在 manager，defaults ``*`` 放行会让 ``code`` 等执行类工具静默执行，
    门闩只在已弹卡的场景生效。判定级别必须在宿主入口抬回 ASK。
    """
    asked = []

    async def confirm(request):
        asked.append(request)
        return PermissionConfirmResponse(approved=True)

    rail = _cli_rail(boundary, request_permission_confirmation=confirm)
    ctx = SimpleNamespace(session=None, extra={})
    decision = await rail.resolve_interrupt(
        ctx, _call("code", {"message": "print('hi')"}), None, {},
    )
    assert type(decision).__name__ == "ApproveResult"
    assert len(asked) == 1
    assert asked[0].result.permission == PermissionLevel.ASK
    assert asked[0].auto_confirm_key == ""


async def test_no_workspace_fails_closed_like_before(boundary):
    """Missing workspace keeps the fail-closed manual verdict (old behavior)."""
    component = UndeterminedShellGuardComponent()
    component.configure({
        "enabled": True,
        "undetermined_shell_guard": {"enabled": True},
        "file_guard": {"enabled": True},
        "categories": {"shell": ["bash"]},
    })
    verdict = await component.evaluate("bash", {"command": "cat readme.txt"})
    assert verdict is not None
    assert verdict.undetermined_reason == "no_workspace"

    admission = ProcessCliAdmissionPolicy(
        deepcopy(boundary.config), workspace_root_provider=lambda: None,
    )
    assert admission.requires_manual_command_approval("bash", {"command": "cat readme.txt"})


async def test_admission_precheck_shares_deciding_entry_and_input(boundary, monkeypatch):
    """workdir≠workspace：预检与正式裁决同入口同输入，结论一致。

    预检不再把宿主解析的绝对 workdir 喂给 manager——那会让两次判定的 shell
    抽取基路径不同（预检按运行时 cwd 解析、正式按原始参数），同一调用可能
    得出不同的 undetermined 结论。预检改为与 core 正式裁决共用
    ``_first_permission_check`` 并传原始参数：同输入同代码路径，幂等保证
    结论一致。
    """
    runtime = boundary.project / "runtime-cwd"
    runtime.mkdir()
    token = _cwd_state.set(None)
    init_cwd(str(runtime), project_root=str(boundary.project), workspace=str(boundary.project))
    calls: list[dict] = []
    real = ProcessCliPermissionInterruptRail._first_permission_check

    async def spy(self, tool_name, normalized_name, tool_args, session_id):
        result = await real(self, tool_name, normalized_name, tool_args, session_id)
        calls.append({"tool_args": dict(tool_args), "result": result})
        return result

    monkeypatch.setattr(ProcessCliPermissionInterruptRail, "_first_permission_check", spy)
    try:
        rail = _cli_rail(boundary)
        ctx = SimpleNamespace(session=None, extra={})
        # 操作数带路径形状（./ 前缀）：sh 分支的 native 抽取只认含 / 的 token，
        # 裸文件名在 Linux 上提取为空，guard 会保守转人工而非弃权（与
        # test_statically_resolvable_commands_keep_policy_verdict 的契约一致）。
        decision = await rail.resolve_interrupt(
            ctx, _call("bash", {"command": "cat ./notes.txt", "workdir": "sub"}), None, {},
        )
    finally:
        _cwd_state.reset(token)
    assert type(decision).__name__ == "ApproveResult"
    # 预检与正式裁决各跑一次判定入口，收到相同的原始参数（workdir 不预解析）。
    assert len(calls) == 2
    expected_args = {"command": "cat ./notes.txt", "workdir": "sub"}
    assert calls[0]["tool_args"] == expected_args
    assert calls[1]["tool_args"] == expected_args
    first, second = calls[0]["result"], calls[1]["result"]
    assert (
        first.permission, first.undetermined, first.undetermined_reason,
    ) == (
        second.permission, second.undetermined, second.undetermined_reason,
    )


async def test_unresolvable_workdir_keeps_fail_closed_fallback(boundary, monkeypatch):
    """workdir 越界：预检传原始参数，宿主兜底仍禁止自动确认。

    ``resolve_command_workdir`` 对 workspace 外的 workdir 抛 ValueError；
    预检不做宿主预解析（与正式裁决同输入），workdir 解析失败的兜底由
    ``requires_manual_command_approval`` 承担——把调用拉回人工审批路径。
    """
    calls: list[dict] = []
    real = ProcessCliPermissionInterruptRail._first_permission_check

    async def spy(self, tool_name, normalized_name, tool_args, session_id):
        result = await real(self, tool_name, normalized_name, tool_args, session_id)
        calls.append(dict(tool_args))
        return result

    monkeypatch.setattr(ProcessCliPermissionInterruptRail, "_first_permission_check", spy)
    asked = []

    async def confirm(request):
        asked.append(request)
        return PermissionConfirmResponse(approved=True)

    rail = _cli_rail(boundary, request_permission_confirmation=confirm)
    ctx = SimpleNamespace(session=None, extra={})
    outside_wd = str(boundary.outside / "sub")
    decision = await rail.resolve_interrupt(
        ctx, _call("bash", {"command": "cat notes.txt", "workdir": outside_wd}), None, {},
    )
    assert type(decision).__name__ == "ApproveResult"
    # 预检与正式裁决同输入：workdir 原样传递，未做宿主预解析。
    assert len(calls) == 2
    assert calls[0] == calls[1] == {"command": "cat notes.txt", "workdir": outside_wd}
    # 决策路径：workspace 外的 read 走 ASK，人工确认后放行。
    assert len(asked) == 1
    # 宿主兜底：workdir 解析失败 → 不给会话自动确认（消费点②）。
    assert asked[0].auto_confirm_key == ""


async def test_persist_gate_consumes_latest_deciding_verdict(boundary, monkeypatch):
    """预检判确定、正式裁决判 undetermined：记住消费最近正式判定，不落规则。

    ``_first_permission_check`` 的每次运行（预检、正式裁决、恢复轮 recheck）
    都刷新共享判定；持久化门闩因此跟随正式结论——UI 提示「无法确定」时，
    永久记住 / 会话记住不会被旧的预检结论放行。
    """
    from jiuwenswarm.channels.process_cli.permissions import _ADMISSION_RESULT

    rail = _cli_rail(boundary)
    stale = PermissionResult(permission=PermissionLevel.ALLOW, reason="stale admission verdict")
    token = _ADMISSION_RESULT.set(stale)
    undetermined = PermissionResult(
        permission=PermissionLevel.UNDETERMINED,
        undetermined=True,
        undetermined_reason="glob_characters",
        manual_approval_required=True,
    )

    async def deciding_run(self, tool_name, normalized_name, tool_args, session_id):
        return undetermined

    monkeypatch.setattr(JiuwenSwarmPermissionInterruptRail, "_first_permission_check", deciding_run)
    try:
        result = await rail._first_permission_check("bash", "bash", {"command": "cat *.txt"}, None)
        assert result is undetermined
        # 正式判定已覆盖旧的预检结论，持久化门闩随之收紧。
        assert _ADMISSION_RESULT.get() is undetermined
        assert not rail._persist_allow_always("bash", {"command": "cat *.txt"})
        assert not rail._persist_session_allow("bash", {"command": "cat *.txt"})
    finally:
        _ADMISSION_RESULT.reset(token)


async def test_admission_failure_falls_back_to_conservative_gate(boundary, monkeypatch):
    """预检异常 → 判定缺失 → 门闩保守回退人工审批。

    预检失败不再让自动确认门闩落空：``requires_manual_command_approval``
    对缺失判定保守回退，门闩不松于 fail-closed 的正式裁决。
    """
    asked = []

    async def confirm(request):
        asked.append(request)
        return PermissionConfirmResponse(approved=True)

    real = ProcessCliPermissionInterruptRail._first_permission_check
    state = {"calls": 0}

    async def flaky(self, tool_name, normalized_name, tool_args, session_id):
        state["calls"] += 1
        if state["calls"] == 1:
            raise RuntimeError("manager transient failure")
        return await real(self, tool_name, normalized_name, tool_args, session_id)

    monkeypatch.setattr(ProcessCliPermissionInterruptRail, "_first_permission_check", flaky)
    rail = _cli_rail(boundary, request_permission_confirmation=confirm)
    ctx = SimpleNamespace(session=None, extra={})
    decision = await rail.resolve_interrupt(
        ctx, _call("bash", {"command": "python script.py"}), None, {},
    )
    assert type(decision).__name__ == "ApproveResult"
    # 预检失败一次，正式裁决成功一次；流程不被预检异常打断。
    assert state["calls"] == 2
    assert len(asked) == 1
    # 判定缺失 → 门闩保守：不给会话自动确认。
    assert asked[0].auto_confirm_key == ""
    assert rail._admission.requires_manual_command_approval("bash", {"command": "cat a.txt"})
    assert rail._get_auto_confirm_key(_call("bash", {"command": "cat a.txt"})) == ""


def test_admission_policy_consumes_result_markers(boundary):
    """Execution tools are name-based; shell tools need the manager markers."""
    admission = _admission(boundary)
    assert admission.requires_manual_command_approval("code", {"message": "x"})
    assert not admission.requires_manual_command_approval("write_file", {"file_path": "x"})
    marker = PermissionResult(
        permission=PermissionLevel.ASK,
        undetermined=True,
        undetermined_reason="glob_characters",
        manual_approval_required=True,
    )
    assert admission.requires_manual_command_approval("bash", {"command": "cat *.txt"}, marker)
    # A plain ASK without the b2 markers is not a manual-approval fact.
    plain = PermissionResult(permission=PermissionLevel.ASK, reason="policy asks")
    assert not admission.requires_manual_command_approval("bash", {"command": "cat *.txt"}, plain)
    # Shell tool without a verdict (failed admission pre-check): the gate
    # falls back to manual approval — never looser than the deciding check.
    assert admission.requires_manual_command_approval("bash", {"command": "cat a.txt"})
    # With file_guard off the guard itself would be off, matching the
    # deciding semantics (no conservative gate without path protection).
    disabled_guard = deepcopy(boundary.config)
    disabled_guard["file_guard"] = {"enabled": False}
    assert not _admission(boundary, disabled_guard).requires_manual_command_approval(
        "bash", {"command": "cat a.txt"},
    )


async def test_literal_paths_still_use_existing_policy(boundary):
    rail = _cli_rail(boundary)
    ctx = SimpleNamespace(session=None, extra={})
    set_ok_command = f"Set-Content -LiteralPath '{boundary.project / 'ok.txt'}' -Value OK"
    for tool_name, args, expected in [
        ("write_file", {"file_path": str(boundary.project / "ok.txt"), "content": "OK"}, "ApproveResult"),
        ("powershell", {"command": set_ok_command}, "ApproveResult"),
        ("bash", {"command": f"printf OK > '{boundary.outside / 'out.txt'}'"}, "InterruptResult"),
        ("bash", {"command": "echo OK"}, "ApproveResult"),
    ]:
        decision = await rail.resolve_interrupt(ctx, _call(tool_name, args), None, {})
        assert type(decision).__name__ == expected


async def test_explicit_deny_and_disabled_guards_keep_their_meaning(boundary):
    ctx = SimpleNamespace(session=None, extra={})
    config = deepcopy(boundary.config)
    config["tools"]["bash"] = "deny"
    rail = _cli_rail(boundary, config)
    decision = await rail.resolve_interrupt(
        ctx, _call("bash", {"command": "python script.py"}), None, {},
    )
    assert type(decision).__name__ == "RejectResult"
    for disabled in ["permissions", "file_guard"]:
        config = deepcopy(boundary.config)
        if disabled == "permissions":
            config["enabled"] = False
        else:
            config["file_guard"]["enabled"] = False
        rail = _cli_rail(boundary, config)
        decision = await rail.resolve_interrupt(
            ctx, _call("bash", {"command": "python script.py"}), None, {},
        )
        assert type(decision).__name__ == "ApproveResult"


def test_process_cli_rail_forces_undetermined_shell_guard_on(boundary):
    """Anti-fallback: every republish must keep the guard enabled.

    Snapshot refreshes (``_first_permission_check``), runtime patches
    (``set_workspace_root`` / ``set_trusted_dirs``) and run-policy overlays
    republish sparse configs; the rail must re-inject the key each time or
    the conservative component silently turns off.
    """
    rail = _cli_rail(boundary)
    installed = rail.installed_permission_config()
    assert installed["undetermined_shell_guard"] == {"enabled": True}

    rail.update_config({"enabled": True, "defaults": {"*": "allow"}})
    assert rail.installed_permission_config()["undetermined_shell_guard"] == {"enabled": True}
    # Runtime patches go through the same override.
    rail.set_workspace_root(boundary.project)
    assert rail.installed_permission_config()["undetermined_shell_guard"] == {"enabled": True}


def test_admission_consumes_the_published_config_not_the_raw_payload(boundary):
    """Sparse republish must not split the gate facts from the verdict facts.

    core ``update_config`` 是 replace + keep-key 恢复语义：发布副本
    （``installed_permission_config()``）才是 manager 实际生效的策略。
    admission 若直接消费调用方原始入参，稀疏 payload 缺 ``enabled`` 等键时
    门闩会与裁决劈开（入参 False / 发布副本 True），fail-closed 兜底随之
    走样。两条通道必须永远同源。
    """
    rail = _cli_rail(boundary)
    rail.update_config({"enabled": True, "defaults": {"*": "allow"}})
    installed = rail.installed_permission_config()
    for key in ("enabled", "host_guard", "always_on_components", "undetermined_shell_guard"):
        assert rail._admission._config.get(key) == installed.get(key)


async def test_undetermined_guard_survives_snapshot_refresh(boundary):
    """After a sparse republish the manager still carries the guard markers."""
    rail = _cli_rail(boundary)
    rail.update_config({"enabled": True, "defaults": {"*": "allow"}})

    gated = await check_tool_permission(
        "bash", {"command": "cat $UNSET_VAR/readme.txt"}, rail.permission_key,
    )
    assert gated.undetermined is True
    assert gated.undetermined_reason == "dynamic_or_empty_command"
    assert gated.manual_approval_required is True
    allowed = await check_tool_permission("bash", {"command": "echo OK"}, rail.permission_key)
    assert allowed.permission == PermissionLevel.ALLOW


@pytest.mark.parametrize("smart", [False, True])
@pytest.mark.parametrize("channel_id", ["process_cli", "web", "tui", "acp", "a2a", "feishu", ""])
def test_builder_selects_cli_guard_without_changing_other_channels(boundary, monkeypatch, channel_id, smart):
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers
    monkeypatch.setattr(permissions_layers, "load_user_permissions", lambda: {})
    monkeypatch.setattr(permissions_layers, "load_session_permissions", lambda _sid: {})
    original = deepcopy(boundary.config)
    config = {**boundary.config, "mode": "auto" if smart else "manual"}
    rail = build_permission_rail(
        {"permissions": config}, session_id="boundary", channel_id=channel_id,
        enable_auto_permission=smart, installed_permissions=config if smart else None,
        workspace_root=boundary.project,
    )
    assert rail is not None
    if smart:
        rail = rail.base_rail
    assert isinstance(rail, ProcessCliPermissionInterruptRail) is (channel_id == "process_cli")
    if channel_id != "process_cli":
        assert type(rail) is JiuwenSwarmPermissionInterruptRail
        # 判定统一走 manager（P3-2）；_engine 只是指向 manager 态的无状态只读
        # 视图，rail 不持有任何引擎实例。
        assert type(rail._engine) is _ManagerEngineView
        # 组件只对 process_cli 渠道打开（评审修正 A1 的渠道范围约束）。
        assert "undetermined_shell_guard" not in rail.installed_permission_config()
    else:
        installed = rail.installed_permission_config()
        assert installed["undetermined_shell_guard"] == {"enabled": True}
    assert boundary.config == original


@pytest.mark.parametrize("tool_name", ["code", "acp_chat", "subagent_spawn", "subagent_resume", "subagent_send_input"])
async def test_delegated_execution_requires_manual_approval_in_process_cli(boundary, tool_name):
    assert _admission(boundary).requires_manual_command_approval(
        tool_name, {"message": "write outside project"},
    )


async def test_user_approval_is_once_and_cannot_be_replaced_by_scene_allow(boundary):
    asked = []
    async def scene(_inp):
        return ("approve",)
    async def confirm(request):
        asked.append(request)
        return PermissionConfirmResponse(approved=True, auto_confirm=True, persist_allow=True)
    rail = _cli_rail(
        boundary,
        permission_scene_hook=scene, request_permission_confirmation=confirm,
    )
    ctx = SimpleNamespace(session=None, extra={})
    for _ in range(2):
        decision = await rail.resolve_interrupt(
            ctx, _call("bash", {"command": "python script.py"}), None,
            {"bash_python": True, "": True},
        )
        assert type(decision).__name__ == "ApproveResult"
    assert len(asked) == 2
    assert all(req.auto_confirm_key == "" for req in asked)
    installed = rail.installed_permission_config()
    # 注入的 undetermined_shell_guard 与 runtime.* 为 rail 层发布事实，不属入参策略。
    assert {
        key: value for key, value in installed.items()
        if key not in ("runtime", "undetermined_shell_guard")
    } == boundary.config
    # workspace_root 经 runtime.* 发布（P1-3），不再走构造参数。
    assert installed["runtime"]["workspace_root"] == str(boundary.project)


async def test_unknown_command_prompt_shows_arguments_and_only_once_choices(
    boundary, monkeypatch: pytest.MonkeyPatch
):
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import _question_options_from_ui_options

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    rail = _cli_rail(boundary)
    args = {"command": "python script.py"}
    call = _call("bash", args)
    result = PermissionResult(
        permission=PermissionLevel.ASK, reason="policy asks",
        undetermined=True, undetermined_reason="unknown_command",
        manual_approval_required=True,
    )
    message = rail._build_message(call, result)
    metadata = rail._build_interrupt_metadata(call, result)
    options = _question_options_from_ui_options({"metadata": metadata}, "permission_interrupt", "bash", message)
    assert "python script.py" in message
    assert metadata["undetermined_reason"] == "unknown_command"
    assert [option["value"] for option in options] == ["allow_once", "reject"]
    original_options = _question_options_from_ui_options({}, "permission_interrupt", "bash", "old prompt")
    assert len(original_options) == 4


@pytest.mark.skip(reason=_DEFERRED_AUTO_MANUAL_MARKER)
async def test_smart_policy_preserves_manual_marker(boundary):
    pass


async def test_shell_allowlist_defaults_deny_unknown_prefixes(boundary):
    """shield 新增语义（develop 无命令白名单）：缺省 ``shell_allowlist`` 键启用
    默认 30 条白名单，未列前缀直接 deny——迁移侧需显式 ``shell_allowlist: None``
    关闭。本用例锁定该差异，防止静默回归。"""
    config = deepcopy(boundary.config)
    config.pop("shell_allowlist")
    config["runtime"] = {"workspace_root": str(boundary.project)}
    result = await check_tool_permission(
        "bash", {"command": f"Set-Content -LiteralPath '{boundary.project / 'ok.txt'}' -Value OK"},
        config=config,
    )
    assert result.permission == PermissionLevel.DENY
    assert result.matched_rule == "shell_allowlist:not_allowed"


async def test_smart_unknown_command_never_reaches_automatic_reviewer(boundary):
    from tests.unit_tests.agentserver.permissions.auto_permission_test_support import (
        AutoPermissionInterruptRail, AutoReviewer, FakeBaseRail, PolicyEvaluation,
        ReviewerOutcome, StaticPolicyEvaluator, StaticReviewerClient,
    )
    class ManualBase(FakeBaseRail):
        async def before_tool_call(self, ctx, tool_call):
            self.calls.append((tool_call.name, tool_call.arguments))
            return {"interrupt": True, "value": {"message": "human approval required"}}

    base = ManualBase()
    reviewer = StaticReviewerClient(outcome=ReviewerOutcome.ALLOW_ONCE)
    rail = AutoPermissionInterruptRail(
        base_rail=base, permission_config={"enabled": True, "mode": "auto"},
        workspace_root=boundary.project,
        policy_evaluator=StaticPolicyEvaluator(PolicyEvaluation(
            level="ask", reason="unresolved", manual_approval_required=True,
        )),
        auto_reviewer=AutoReviewer(client=reviewer),
    )
    result = await rail.before_tool_call(
        tool_name="bash", tool_args={"command": "python script.py"}, session_id="cli-session",
    )
    assert result["interrupt"] is True
    assert len(base.calls) == 1
    assert reviewer.requests == []
