# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Entry points shared by the observer and the opt-in startup probe."""

from pathlib import Path

MODULES = {
    "jiuwenswarm.start_services": "launcher",
    "jiuwenswarm.app": "app",
    "jiuwenswarm.channels.web.app_web": "web",
    "agent_gateway.app_gateway": "gateway",
    "jiuwenswarm.server.app_agentserver": "agentserver",
    "jiuwenswarm.server.worker.main": "worker",
    "jiuwenswarm.common.system_plugin_recovery_sidecar": "recovery",
}


def role_from_argv(argv: list[str]) -> str | None:
    """Accept exact service entrypoints, never a substring in a shell or user argument."""
    if not argv or "--dotenv" in argv or "--name" in argv:
        return None
    if "-m" in argv:
        index = argv.index("-m")
        if index + 1 < len(argv) and all(arg.startswith("-") for arg in argv[1:index]):
            return MODULES.get(argv[index + 1])
    if any(Path(arg).stem in {"jiuwenswarm-start", "jiuwenswarm-start-script"} for arg in argv[:2]):
        return "launcher"
    return None
