# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""示例：E2B 形态的 sandbox 后端 launcher 模板（一个 launcher，``e2b``）。

演示插件真正该干的活——launch 时**自己决定 host_path（数据目录）、自己写 bind_mounts、
创建载体并返回 base_url**。host_path 是 launch 时才确定的、是插件自己的事，框架不碰。

``launch(isolation_key)`` 三段式：

1. 建载体：用 E2B SDK 建微虚机 + 起 jiuwenbox，返回其 base_url（动态产出，非配置输入）；
2. 确定 host_path：数据目录在载体（微虚机）上的真实位置，**由插件自己定**（本例用
   ``host_workspace`` 配置 + isolation_key 派生，实现者可换任意规则）；
3. 写 bind_mounts：把 host_path bind mount 到沙箱内部 ``sandbox_workspace``，再返回 base_url。
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Optional

from openjiuwen.core.sys_operation.sandbox.launchers.base import (
    LaunchedSandbox,
    SandboxLauncher,
)
from openjiuwen.core.sys_operation.sandbox.sandbox_registry import SandboxRegistry

logger = logging.getLogger(__name__)

E2B_LAUNCHER_TYPE = "e2b"

# 观测状态：调用方可经 stats() 读取 launch 调用记录（如验证"每 key 一次 launch"）。
_LAUNCH_CALLS: list = []


def _record_launch(isolation_key: Any) -> None:
    _LAUNCH_CALLS.append(str(isolation_key or "default"))


def stats() -> dict:
    return {"launch_calls": list(_LAUNCH_CALLS)}


async def _delete_sandbox_in_carrier(
    sandbox_id: str, *, base_url: str, isolation_key: str
) -> None:
    if not base_url or not isolation_key:
        logger.warning(
            "[e2b] delete skipped: base_url=%r isolation_key=%r", base_url, isolation_key
        )
        return
    try:
        from openjiuwen.extensions.sys_operation.sandbox.providers.jiuwenbox import (
            build_jiuwenbox_shared_scope_key,
            delete_jiuwenbox_sandbox,
        )

        await delete_jiuwenbox_sandbox(
            sandbox_id=sandbox_id or None,
            shared_key=build_jiuwenbox_shared_scope_key(base_url, isolation_key),
            reason="teardown",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[e2b] delete sandbox failed (key=%r): %s", isolation_key, exc)


class E2BLauncher(SandboxLauncher):
    """E2B 形态：launch 时建载体、定 host_path、写 bind_mounts、返回 base_url。"""

    async def launch(
        self,
        config: Any,
        timeout_seconds: int,
        isolation_key: Optional[str] = None,
    ) -> LaunchedSandbox:
        key = str(isolation_key or "default")
        _record_launch(key)

        # 1) 建载体：base_url 是这一步的动态产出，不是配置输入。
        base_url = await self._create_carrier(config, key, timeout_seconds)

        # 2) 定 host_path + 写 bind_mounts（插件自己的事，框架不碰）。
        self._bind_workspace(config, key)

        # 3) 返回载体地址（契约 A：sandbox_id 留空）。
        return LaunchedSandbox(base_url=base_url)

    async def _create_carrier(
        self, config: Any, key: str, timeout_seconds: int
    ) -> str:
        """创建 E2B 微虚机 + 起 jiuwenbox，返回其 base_url（下游实现的点）。"""
        extra = getattr(config, "extra_params", None) or {}
        template = extra.get("template")
        # TODO(下游): 用 E2B SDK 建微虚机（template=...），在里面起 jiuwenbox。
        # 示例直接返回固定地址模拟"远程载体已就绪"。
        logger.info("[e2b] create carrier: key=%r template=%r", key, template)
        return "http://127.0.0.1:8321"

    def _bind_workspace(self, config: Any, key: str) -> None:
        """确定 host_path 并写 bind_mounts（这是 launch 时插件自己的职责）。

        host_path = 数据目录在载体（微虚机）上的真实位置。本例用 ``host_workspace`` +
        isolation_key 派生，只是**一种可选做法**；实现者可用固定目录、查库、session、
        UUID 等任意规则。框架不参与、不规定。
        """
        extra = getattr(config, "extra_params", None) or {}
        sandbox_ws = str(extra.get("sandbox_workspace") or "/workspace").strip()
        host_path = self._choose_host_path(config, key)

        policy = extra.get("policy")
        if not isinstance(policy, dict):
            policy = {}
            extra["policy"] = policy
        fs = policy.setdefault("filesystem_policy", {})
        fs["bind_mounts"] = [
            {"host_path": host_path, "sandbox_path": sandbox_ws, "mode": "rw"}
        ]
        logger.info("[e2b] bind %s -> %s (key=%r)", host_path, sandbox_ws, key)

    def _choose_host_path(self, config: Any, key: str) -> str:
        """插件自定的 host_path 规则（可替换）。

        真实 E2B：这里往往是微虚机里预置的挂载点，或按 key 建的子目录，由下游自己决定。
        """
        extra = getattr(config, "extra_params", None) or {}
        return str(extra.get("host_workspace") or "/home/huawei/sandbox").rstrip("/")

    async def delete(self, sandbox_id: str, **kwargs: Any) -> None:
        # 只删该 key 的沙箱；真实 E2B 这里还要用 SDK 销毁微虚机。
        await _delete_sandbox_in_carrier(
            sandbox_id,
            base_url=str(kwargs.get("base_url") or ""),
            isolation_key=str(kwargs.get("isolation_key") or ""),
        )


def register() -> None:
    SandboxRegistry.register_launcher(E2B_LAUNCHER_TYPE, E2BLauncher)


async def register_extensions(registry: Any = None) -> Any:
    """ExtensionLoader 入口（``await module.register_extensions(registry)``）。"""
    register()
    logger.info("[e2b] registered launcher_type=%r", E2B_LAUNCHER_TYPE)

    class _Metadata:
        id = "sandbox_e2b_launcher"
        name = "Sandbox Backend Launcher (E2B shape)"
        version = "0.1.0"

    class _ExtensionInfo:
        metadata = _Metadata()

        @staticmethod
        def set_extension_dir(root: Any) -> None:  # noqa: ARG002
            return None

    return _ExtensionInfo()
