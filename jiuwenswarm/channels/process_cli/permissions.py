# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Process CLI approval orchestration on top of the shield permission decision.

L6 dual-track merge (d5 ruling 2): the conservative command judgment lives in
shield's ``UndeterminedShellGuardComponent`` (enabled by the
``undetermined_shell_guard.enabled`` config key). The component runs inside the
manager's ``check_permission`` and its verdict arrives on the
``PermissionResult`` markers (``undetermined`` / ``undetermined_reason`` /
``manual_approval_required``). This module keeps only host-private facts and
orchestration:

- ``ProcessCliAdmissionPolicy`` consumes the decision result plus
  Process-CLI-private knowledge: execution tools always need a human, workdir
  resolution failures stay fail-closed (same timing as before), and a missing
  verdict (failed admission pre-check) falls back to manual approval;
- ``ProcessCliPermissionInterruptRail`` wires the verdict into the approval
  orchestration points (scene-hook suppression, auto-confirm key, interrupt
  resume clearing, approval prompt, persist suppression) and keeps the
  non-interactive ASK -> DENY path (d5 ruling 3, host duty);
- the admission pre-check runs the same deciding entry
  (``_first_permission_check``) with the original tool args ahead of the rail
  flow, and every deciding run refreshes the shared verdict var, so the
  pre-decision consumers never read a conclusion the deciding check would not
  produce on the same call;
- every republished config is forced to carry
  ``undetermined_shell_guard.enabled: true`` so snapshot refreshes and runtime
  patches cannot silently turn the component off.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import replace
from typing import Any

from agent_shield.tool_permission.fileguard.tool_categories import (
    is_shell_tool, shell_tools_from_config,
)
from openjiuwen.harness.security import PermissionConfirmResponse, PermissionResult, ToolPermissionHost
from openjiuwen.harness.security.models import PermissionLevel

from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import (
    ExactPermissionPersistCallback, JiuwenSwarmPermissionInterruptRail,
)
from jiuwenswarm.common.utils import logger
from jiuwenswarm.runtime.run_context import CURRENT_RUN_CONTEXT


_EXECUTION_TOOLS = frozenset({
    "cmd", "code", "acp_chat", "subagent_spawn", "subagent_resume", "subagent_send_input",
})

# Most recent manager verdict for the tool call currently being resolved. The
# admission pre-check and the deciding check share ``_first_permission_check``,
# which refreshes this var on every run, so pre-decision consumers (auto-confirm
# key, persistence gates) read the same verdict the deciding check produces.
_ADMISSION_RESULT: ContextVar[PermissionResult | None] = ContextVar(
    "process_cli_admission_result", default=None,
)


def _supports_permission_approval(admission: "ProcessCliAdmissionPolicy") -> bool:
    bound = getattr(admission, "supports_permission_approval", None)
    if bound is not None:
        return bound
    context = CURRENT_RUN_CONTEXT.get()
    return context is None or context.supports_permission_approval


class ProcessCliAdmissionPolicy:
    """Host admission facts for Process CLI, consumed from the shield result.

    P3-2 起不再子类化/实例化 ``PermissionEngine``；L6 双轨合并后本类也不复制
    保守判定（动态字符 / glob / _NO_FILE_COMMANDS / _PATH_COMMANDS / AST 结构
    判断已随 shield ``undetermined_shell_guard`` 组件迁移删除），只消费
    ``PermissionResult`` 的 undetermined / manual_approval_required 标记，并
    叠加 process_cli 私有事实。

    ``workspace_root`` 改读已发布配置的 ``runtime.workspace_root``（P1-3 结论），
    经 ``workspace_root_provider`` 惰性取值，不再构造参数传入。
    """

    def __init__(
        self,
        config: dict[str, Any],
        workspace_root_provider: Callable[[], str | None],
    ) -> None:
        self._config = config
        self._workspace_root_provider = workspace_root_provider
        self.supports_permission_approval: bool | None = None

    @property
    def config(self) -> dict[str, Any]:
        return self._config

    def update_config(self, config: dict[str, Any]) -> None:
        """Follow policy hot reloads so admission facts stay current.

        The deciding policy lives in the manager; this copy only feeds the
        host-private admission facts (shell-tool list, file-protection
        switch). Keeping it stale would let a hot-reloaded policy keep the
        old tool classification.
        """
        self._config = config

    @property
    def workspace_root(self) -> str | None:
        return self._workspace_root_provider()

    def _file_protection_enabled(self) -> bool:
        guard = self._config.get("file_guard")
        return (
            bool(self._config.get("enabled"))
            and isinstance(guard, dict)
            and guard.get("enabled") is not False
        )

    @staticmethod
    def _command_args(tool_args: dict[str, Any]) -> dict[str, Any]:
        from jiuwenswarm.agents.harness.common.tools.command_runtime import (
            current_command_runtime_paths, resolve_command_workdir,
        )

        paths = current_command_runtime_paths(require_runtime_cwd=True)
        workdir = resolve_command_workdir(tool_args.get("workdir"), runtime_paths=paths)
        return {**tool_args, "workdir": str(workdir)}

    def needs_engine_verdict(self, tool_name: str) -> bool:
        """Whether the admission verdict needs the manager result for this tool.

        Only shell tools can carry the undetermined-shell-guard marker;
        execution tools are name-based and every other tool never needs
        manual approval from this policy, so the pre-decision evaluation is
        skipped for them.

        Args:
            tool_name: Normalized tool name.

        Returns:
            True when a manager evaluation is required before the deciding
            check to resolve ``requires_manual_command_approval``.
        """
        return tool_name not in _EXECUTION_TOOLS and is_shell_tool(
            tool_name, shell_tools_from_config(self._config),
        )

    def requires_manual_command_approval(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
        result: PermissionResult | None = None,
    ) -> bool:
        """Whether this call must go through an explicit human approval.

        The conservative command judgment itself is shield's
        ``UndeterminedShellGuardComponent``; its verdict reaches this policy as
        the ``undetermined`` / ``manual_approval_required`` markers of the
        manager result. This method only adds host-private facts on top.

        Args:
            tool_name: Normalized tool name.
            tool_args: Parsed tool arguments.
            result: Manager decision for this call. ``None`` means the verdict
                is unavailable (admission pre-check failure); the gate then
                falls back to manual approval so it never sits looser than the
                fail-closed deciding check.

        Returns:
            True when scene auto-approval, session auto-confirm and rule
            persistence must stay off for this call.
        """
        if tool_name in _EXECUTION_TOOLS:
            return True
        if not is_shell_tool(tool_name, shell_tools_from_config(self._config)):
            return False
        if result is None:
            # 判定缺失（manager 异常等）：guard 开启时正式裁决必然 fail-closed，
            # 门闩不得更松，保守回退人工审批。
            return self._file_protection_enabled()
        if result.undetermined or result.manual_approval_required:
            return True
        if not self._file_protection_enabled():
            return False
        if not isinstance(tool_args, dict):
            return True
        if self.workspace_root is None:
            return True
        try:
            self._command_args(tool_args)
        except (OSError, RuntimeError, TypeError, ValueError):
            return True
        return False


class ProcessCliPermissionInterruptRail(JiuwenSwarmPermissionInterruptRail):
    """Keep conservative shell commands on the existing human approval path.

    判定走 manager（shield ``undetermined_shell_guard`` 组件在
    ``check_permission`` 之内产出 undetermined 标记）；本类只做宿主编排：
    非交互环境拒绝、不可判定命令不给会话自动确认、不落持久规则。
    """

    def __init__(
        self, *, config: dict[str, Any], tool_names: Any, llm: Any = None,
        model_name: str | None = None, host: ToolPermissionHost,
        exact_persist_callback: ExactPermissionPersistCallback | None = None,
        **kwargs: Any,
    ) -> None:
        admission = ProcessCliAdmissionPolicy(
            config, workspace_root_provider=lambda: self._runtime_workspace_root(),
        )
        scene_hook = host.permission_scene_hook
        if scene_hook is not None:
            async def preserve_human_gate(scene_input: Any) -> Any:
                outcome = await scene_hook(scene_input)
                if outcome is None or outcome[0] != "approve":
                    return outcome
                if not _supports_permission_approval(admission):
                    return None
                if admission.requires_manual_command_approval(
                    scene_input.normalized_tool_name, scene_input.tool_args,
                    _ADMISSION_RESULT.get(),
                ):
                    return None
                return outcome

            host = replace(host, permission_scene_hook=preserve_human_gate)
        # 非交互编排（d5 裁决③，宿主职责）：环境无审批通道时，宿主确认回调直接
        # 返回拒绝，不发起 UI 询问——旧引擎 ASK→DENY 转换的等价编排点。
        confirm_hook = host.request_permission_confirmation
        if confirm_hook is not None:
            async def deny_without_approval_channel(req: Any) -> Any:
                if not _supports_permission_approval(admission):
                    return PermissionConfirmResponse(
                        approved=False,
                        auto_confirm=False,
                        feedback=(
                            "[process_cli:noninteractive_approval_denied] "
                            "Non-interactive Process CLI denied this operation because it "
                            "requires approval. Use an interactive CLI or explicitly trusted paths."
                        ),
                    )
                return await confirm_hook(req)

            host = replace(host, request_permission_confirmation=deny_without_approval_channel)
        super().__init__(
            config=config, tool_names=tool_names, llm=llm,
            model_name=model_name, host=host, exact_persist_callback=exact_persist_callback,
            **kwargs,
        )
        self._admission = admission

    def update_config(self, config: Any, tool_names: Any = None) -> None:
        """Republish the policy with ``undetermined_shell_guard`` forced on.

        Snapshot refreshes, runtime patches and run-policy overlays republish
        sparse configs; without this key the conservative component silently
        turns off and the human gate degrades to the plain policy verdict.
        The injection never mutates the caller's config.

        Args:
            config: Effective permission policy to publish.
            tool_names: Optional display-only tool labels.
        """
        if isinstance(config, dict):
            merged = dict(config)
            section = merged.get("undetermined_shell_guard")
            section = dict(section) if isinstance(section, dict) else {}
            section["enabled"] = True
            merged["undetermined_shell_guard"] = section
            config = merged
        # super().__init__ 装配期可能先于 _admission 赋值触发本入口。
        super().update_config(config, tool_names)
        if getattr(self, "_admission", None) is not None:
            # 门闩与裁决共享同一份配置事实：core 发布副本（keep-key 合并后的
            # ``_static_config``）才是 manager 实际生效的策略。直接消费调用方
            # 原始入参会在稀疏重发布时与裁决错位（入参缺 ``enabled`` 等键，
            # 而发布副本已从既有配置恢复它们）。
            self._admission.update_config(deepcopy(self._static_config))

    async def _admission_verdict(
        self, ctx: Any, tool_call: Any,
    ) -> PermissionResult | None:
        """One deciding-entry run ahead of the rail flow, for pre-decision consumers.

        The pre-check calls the same ``_first_permission_check`` the deciding
        check inside ``resolve_interrupt`` uses, with the original tool args:
        one input and one code path, so the verdict cannot disagree with the
        deciding check on the same call (no workdir pre-resolution — both runs
        let shield extract shell accesses from the same base). Failures stay
        silent here: the deciding check remains fail-closed and reports its
        own error, and ``requires_manual_command_approval`` falls back to
        manual approval on the missing verdict.

        Args:
            ctx: Agent callback context (session id routing).
            tool_call: The pending tool call.

        Returns:
            The manager verdict, or ``None`` when the tool does not need one.
        """
        if tool_call is None:
            return None
        normalized_name = self._normalize_tool_name(tool_call.name or "")
        if not self._admission.needs_engine_verdict(normalized_name):
            return None
        try:
            return await self._first_permission_check(
                tool_call.name, normalized_name, self.parse_tool_args(tool_call),
                self._resolve_session_id(ctx),
            )
        except Exception:  # noqa: BLE001 — the deciding check stays fail-closed
            logger.debug(
                "[ProcessCliPermission] admission pre-check failed tool=%s",
                normalized_name,
                exc_info=True,
            )
            return None

    async def _first_permission_check(
        self, tool_name: str, normalized_name: str, tool_args: dict,
        session_id: str | None,
    ) -> PermissionResult:
        """Deciding entry; refresh the shared admission verdict on every run.

        Both the pre-check and the deciding check inside ``resolve_interrupt``
        (including the resume-round recheck) go through here, so
        ``_ADMISSION_RESULT`` always holds the most recent deciding verdict
        and the persist/auto-confirm gates consume what the deciding check
        actually produced.

        旧 ``ProcessCliPermissionEngine`` 契约的等价落点：Process CLI 的执行类
        工具与不可判定命令必须经显式人工批准——manager 策略放行（ALLOW）不豁免
        该门闩，判定级别在宿主入口抬成 ASK 走弹卡流程。``_ADMISSION_RESULT``
        保留原始判定，门闩消费的 undetermined 标记不受抬升影响。
        """
        result = await super()._first_permission_check(
            tool_name, normalized_name, tool_args, session_id,
        )
        _ADMISSION_RESULT.set(result)
        if (
            result.permission == PermissionLevel.ALLOW
            and self._admission.requires_manual_command_approval(
                normalized_name, tool_args, result,
            )
        ):
            return replace(
                result,
                permission=PermissionLevel.ASK,
                matched_rule="|".join(filter(None, (result.matched_rule, "process_cli.manual_gate"))),
                reason=(
                    "Process CLI requires explicit human approval for this operation; "
                    "the configured policy does not waive that gate."
                ),
            )
        return result

    @property
    def supports_permission_approval(self) -> bool | None:
        return self._admission.supports_permission_approval

    @supports_permission_approval.setter
    def supports_permission_approval(self, enabled: bool | None) -> None:
        self._admission.supports_permission_approval = enabled

    def _get_auto_confirm_key(self, tool_call: Any) -> str:
        if tool_call is None:
            return ""
        if self._admission.requires_manual_command_approval(
            self._normalize_tool_name(tool_call.name), self.parse_tool_args(tool_call),
            _ADMISSION_RESULT.get(),
        ):
            return ""
        return super()._get_auto_confirm_key(tool_call)

    async def resolve_interrupt(
        self, ctx: Any, tool_call: Any, user_input: Any,
        auto_confirm_config: dict | None = None,
    ) -> Any:
        if not _supports_permission_approval(self._admission):
            user_input = None
            auto_confirm_config = {}
        token = _ADMISSION_RESULT.set(await self._admission_verdict(ctx, tool_call))
        try:
            if tool_call is not None and self._admission.requires_manual_command_approval(
                self._normalize_tool_name(tool_call.name), self.parse_tool_args(tool_call),
                _ADMISSION_RESULT.get(),
            ):
                auto_confirm_config = {}
            return await super().resolve_interrupt(ctx, tool_call, user_input, auto_confirm_config)
        finally:
            _ADMISSION_RESULT.reset(token)

    def _build_message(self, tool_call: Any, result: PermissionResult) -> str:
        if tool_call is not None and self._admission.requires_manual_command_approval(
            self._normalize_tool_name(tool_call.name), self.parse_tool_args(tool_call),
            result,
        ):
            arguments = json.dumps(self.parse_tool_args(tool_call), ensure_ascii=False, indent=2)
            return ("无法确定该操作的文件访问范围，需要本次人工授权。\n"
                    f"工具：{tool_call.name}\n参数：\n{arguments}")
        return super()._build_message(tool_call, result)

    def _build_interrupt_metadata(self, tool_call: Any, result: PermissionResult) -> dict:
        metadata = super()._build_interrupt_metadata(tool_call, result)
        if tool_call is not None and self._admission.requires_manual_command_approval(
            self._normalize_tool_name(tool_call.name), self.parse_tool_args(tool_call),
            result,
        ):
            metadata["process_cli_allow_once_only"] = True
        if result is not None and result.undetermined_reason:
            metadata["undetermined_reason"] = result.undetermined_reason
        return metadata

    def _persist_allow_always(
        self, normalized_name: str, tool_args: dict, ask_accesses: list[tuple[str, str]] | None = None,
        *, session_id: str | None = None,
    ) -> bool:
        if self._admission.requires_manual_command_approval(
            normalized_name, tool_args, _ADMISSION_RESULT.get(),
        ):
            return False
        return super()._persist_allow_always(
            normalized_name, tool_args, ask_accesses, session_id=session_id,
        )

    def _persist_session_allow(
        self, normalized_name: str, tool_args: dict, ask_accesses: list[tuple[str, str]] | None = None,
        *, session_id: str | None = None,
    ) -> bool:
        if self._admission.requires_manual_command_approval(
            normalized_name, tool_args, _ADMISSION_RESULT.get(),
        ):
            return False
        return super()._persist_session_allow(
            normalized_name, tool_args, ask_accesses, session_id=session_id,
        )
