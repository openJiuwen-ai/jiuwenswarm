# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resolve public Code rails only when the selected profile uses them."""

from importlib import import_module
from typing import Any

_EXPORTS = {
    "CodeTaskPlanningRail": (".code_task_planning_rail", "CodeTaskPlanningRail"),
    "PlanApprovalInterruptRail": (".code_plan_approval_interrupt_rail", "PlanApprovalInterruptRail"),
}

__all__ = ["CodeTaskPlanningRail", "PlanApprovalInterruptRail"]


def __getattr__(name: str) -> Any:
    """Load and cache the real rail class on first use."""
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module, symbol = _EXPORTS[name]
    value = getattr(import_module(module, __name__), symbol)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """List the public exports without loading their implementations."""
    return sorted(set(globals()) | set(__all__))
