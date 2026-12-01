# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Compose the bundled Work or Code memory Rail on the stable host core."""
from typing import Any

from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    build_jiuwen_memory_rail,
    memory_project_key,
)
from jiuwenswarm.agents.harness.common.memory.plugin import (
    resolve_memory_plugin_options,
)


class MemoryRailFactory(DeepAgentRail):
    @classmethod
    def prepare_plugin_context(cls, runtime: Any) -> dict[str, Any]:
        host = runtime.require("memory_context")
        if runtime.profile not in {"work", "code"}:
            raise ValueError(f"Unsupported Agent Memory profile: {runtime.profile}")
        if set(runtime.options) - {"mode", "base_url", "api_key", "identity_org", "identity_user", "sdk"}:
            raise ValueError("Unknown Agent Memory plugin options")
        return resolve_memory_plugin_options(
            runtime.host_config, runtime.package_config, runtime.options, connection=host.connection,
        )

    @classmethod
    def from_plugin_context(cls, *, params: dict[str, Any], context: Any) -> Any:
        runtime = context.extras["plugin_runtime"]
        host = runtime.require("memory_context")
        rail = build_jiuwen_memory_rail(
            runtime.host_config, options=runtime.options,
            scene="code" if runtime.profile == "code" else "agent",
            project=memory_project_key(host.project_dir),
        )
        return runtime.register_resource(rail)
