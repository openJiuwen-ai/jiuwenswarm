# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""One-shot Linux sandbox engine."""

from __future__ import annotations

from importlib import import_module

_EXPORTS: dict[str, tuple[str, str]] = {
    "LiteSandboxEngine": ("._engine", "LiteSandboxEngine"),
    "InstanceCoordinator": ("._engine", "InstanceCoordinator"),
    "CommandRequest": ("._policy", "CommandRequest"),
    "Deployment": ("._policy", "Deployment"),
    "EgressRules": ("._protocol", "EgressRules"),
    "Endpoint": ("._policy", "Endpoint"),
    "FileOpRequest": ("._policy", "FileOpRequest"),
    "Mount": ("._policy", "Mount"),
    "Network": ("._policy", "Network"),
    "RunResult": ("._policy", "RunResult"),
    "SandboxPolicy": ("._policy", "SandboxPolicy"),
}

__all__ = [
    "CommandRequest",
    "Deployment",
    "EgressRules",
    "Endpoint",
    "FileOpRequest",
    "InstanceCoordinator",
    "LiteSandboxEngine",
    "Mount",
    "Network",
    "RunResult",
    "SandboxPolicy",
]


def __getattr__(name: str):
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    value = getattr(import_module(module_name, __name__), attr_name)
    globals()[name] = value
    return value
