"""Build invocation-local Smart Approval rails from a published employee policy."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from openjiuwen.harness.security import ToolPermissionHost


class EmployeePermissionRailFactory:
    """Create a fresh, non-persistent permission rail for one employee execution."""

    @staticmethod
    def build(
        *,
        execution,
        permissions: dict[str, Any],
        model: Any,
        model_name: str | None,
        workspace_root: str | None,
        sys_operation: Any,
        tool_names: tuple[str, ...],
    ):
        from jiuwenswarm.agents.harness.common.rails.permissions.auto_config import (
            normalize_auto_permission_options,
            normalize_permissions_for_runtime,
        )
        from jiuwenswarm.server.jiuwenmate.employee_permission_rail import EmployeeAutoPermissionRail
        from jiuwenswarm.agents.harness.common.rails.permissions.auto_reviewer import (
            AutoReviewer,
            IsolatedModelReviewerClient,
            build_isolated_reviewer_model,
        )
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import (
            JiuwenSwarmPermissionInterruptRail,
        )

        policy = deepcopy(permissions)
        policy["enabled"] = True
        policy["mode"] = "auto"
        policy = normalize_permissions_for_runtime(policy)
        workspace = Path(workspace_root).resolve(strict=False) if workspace_root else None
        host = ToolPermissionHost(
            get_permissions_snapshot=lambda session_id=None: deepcopy(policy),
            persist_allow_rule=lambda _: False,
            persist_session_allow_rule=lambda *_args, **_kwargs: False,
            resolve_workspace_dir=lambda: workspace,
        )
        # 员工执行 rail 为一次性装配（S4）：独立 key 隔离于会话 rail，
        # 随执行 Agent 的 uninit 由 core rail remove_config 回收。即使承载
        # 会话 id 与普通会话 rail 相同，employee 段也保证互不覆盖、互不注销。
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_key import (
            employee_permission_key,
        )
        base_rail = JiuwenSwarmPermissionInterruptRail(
            config=policy,
            tool_names=tool_names,
            llm=model,
            model_name=model_name,
            host=host,
            permission_key=employee_permission_key(getattr(execution, "session_id", None)),
            exact_persist_callback=None,
        )
        options = normalize_auto_permission_options(policy.get("auto"))
        reviewer_model = build_isolated_reviewer_model(model)
        reviewer = (
            AutoReviewer(
                client=IsolatedModelReviewerClient(model=reviewer_model, display_language_getter=lambda: "zh"),
                timeout_ms=options["reviewer_timeout_ms"],
                reviewer_output_format=options["reviewer_output_format"],
            )
            if reviewer_model is not None
            else None
        )
        return EmployeeAutoPermissionRail(
            base_rail=base_rail,
            permission_config=policy,
            workspace_root=workspace,
            sys_operation=sys_operation,
            auto_reviewer=reviewer,
            swarmchat=str(getattr(execution, "source_ref", "")).startswith("swarmchat:"),
        )


EMPLOYEE_PERMISSION_RAIL_FACTORY = EmployeePermissionRailFactory()
