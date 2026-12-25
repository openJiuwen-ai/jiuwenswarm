# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""示例：沙箱后端插件（E2B 形态）。

一个沙箱后端就是一个直接实现 agent-core ``SandboxLauncher`` 的类，加一个配置类：

- ``config``：后端自己的配置模型，对应 ``sandbox.e2b.*``，字段、类型、默认值都在这里；
- ``remote_workspace`` / ``session_isolated``：两个类属性，向平台声明用户数据在载体内、
  每个会话一台微虚机。平台按属性名读取，不要求继承任何基类；
- ``launch``：创建微虚机、建好要挂载的目录、把挂载写进沙箱策略，返回载体地址。

配置校验和挂载转交都由本类自己完成。创建微虚机和建目录是 TODO 占位，真实载体创建归下游。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from openjiuwen.core.sys_operation.sandbox.launchers.base import (
    LaunchedSandbox,
    SandboxLauncher,
)
from openjiuwen.core.sys_operation.sandbox.sandbox_registry import SandboxRegistry
from pydantic import BaseModel, ValidationError

if TYPE_CHECKING:
    # 只用于类型标注；check_status 运行时才导入，示例被导入时不拉起 gateway 的存储模块。
    from openjiuwen.core.sys_operation.sandbox.gateway.sandbox_store import SandboxStatus

logger = logging.getLogger(__name__)

LAUNCHER_TYPE = "e2b"

# 观测状态：调用方可经 stats() 读取创建载体的调用记录（如验证"每会话一次"）。
_CREATE_CALLS: list = []


def stats() -> dict:
    return {"create_calls": list(_CREATE_CALLS)}


class E2BConfig(BaseModel):
    """``sandbox.e2b.*``。``sandbox_workspace`` 是平台唯一会读取的字段。"""

    #: 创建虚机使用的模板。
    template: str = ""
    #: 沙箱内的工作区路径，也就是 agent 的工作目录；由部署使用的镜像决定。
    sandbox_workspace: str = "/workspace"
    #: 虚机内存放工作区数据的目录。每个会话的目录是 ``<host_workspace>/<隔离键>``。
    host_workspace: str = "/data/sandbox"
    #: 可选。技能数据在**虚机内**的目录（不是运行 AgentServer 的宿主机路径）；配置后只读
    #: 挂到沙箱内工作区下的 ``skills``。不配置时技能由虚机镜像或部署方提供。
    skills_host: str = ""


class E2BLauncher(SandboxLauncher):
    """E2B 形态的后端：``sandbox.launcher_type: e2b``。"""

    # ---- 向平台的声明（平台按属性名读取） ----
    config = E2BConfig
    remote_workspace = True   # 用户数据在载体内（脑手分离）
    session_isolated = True   # 每个会话一台微虚机

    async def launch(
        self,
        config: Any,
        timeout_seconds: int,
        isolation_key: str | None = None,
    ) -> LaunchedSandbox:
        """创建微虚机、建好要挂载的目录，返回它的地址。

        ``config`` 是 agent-core 的 ``SandboxLauncherConfig``，本后端的配置在它的
        ``extra_params`` 里。挂载的源目录要先在虚机里建出来，沙箱不会代为创建，
        源目录不存在时沙箱启动会失败。
        """
        # 按配置模型校验一次；类型不符、缺必填项会在这里报错。
        cfg = self.config.model_validate(getattr(config, "extra_params", None) or {})
        isolation_key = str(isolation_key or "").strip() or "default"
        _CREATE_CALLS.append(isolation_key)

        # 1) 创建微虚机并起 jiuwenbox。
        # TODO(下游): 用 E2B SDK 建微虚机（template=cfg.template），在里面起 jiuwenbox。
        # 示例直接返回固定地址模拟"远程载体已就绪"。
        logger.info("[e2b] create vm: key=%r template=%r", isolation_key, cfg.template)
        base_url = "http://127.0.0.1:8321"

        # 2) 建好这次要挂载的目录。挂载的源目录在虚机里，沙箱不会代为创建，缺了沙箱
        #    就起不来。数据目录按会话分槽；虚机镜像 / 部署方负责把它所在的盘挂到虚机
        #    上的 ``host_workspace``，并把技能数据放到 ``skills_host``，本类不感知存储细节。
        session_dir = f"{cfg.host_workspace.rstrip('/')}/{isolation_key}"
        await self._mkdir_in_vm(base_url, session_dir)
        if cfg.skills_host:
            await self._mkdir_in_vm(base_url, cfg.skills_host)

        # 3) 声明挂载：会话数据目录挂到沙箱内的工作区；配置了技能目录时一并只读挂入。
        mounts = [
            {
                "host_path": session_dir,
                "sandbox_path": cfg.sandbox_workspace,
                "mode": "rw",
            }
        ]
        if cfg.skills_host:
            mounts.append(
                {
                    "host_path": cfg.skills_host,
                    "sandbox_path": f"{cfg.sandbox_workspace}/skills",
                    "mode": "ro",
                }
            )
        self._apply_mounts(config, mounts)
        return LaunchedSandbox(base_url=base_url)

    @staticmethod
    def _apply_mounts(config: Any, mounts: list[dict[str, str]]) -> None:
        """把本会话的挂载写进 agent-core 的 ``policy``（平台保留键，由 jiuwenbox provider 下发）。

        直接覆盖整个列表，不要追加：同一个 ``SandboxLauncherConfig`` 会被多次 ``launch`` 复用
        （每个会话创建自己的载体），追加会让后一个会话带上前面会话的挂载。远端工作区的后端，
        平台生成的策略里没有自带的挂载，覆盖不会丢东西；数据留在宿主上的后端不要这样做，
        平台已经把宿主目录的挂载写在这个列表里了。

        已知限制：这份配置在所有会话之间共享，而 agent-core 是在创建沙箱时才读取 ``policy``，
        不是在 ``launch`` 返回时快照。后一个会话的 ``launch`` 可能赶在前一个会话创建沙箱之前
        覆盖挂载。按会话挂载要等 agent-core 按隔离键保存策略之后才构成文件隔离，见 F_04 §12.6
        的已知遗留。
        """
        extra = getattr(config, "extra_params", None)
        if not isinstance(extra, dict):
            return
        filesystem = extra.setdefault("policy", {}).setdefault("filesystem_policy", {})
        filesystem["bind_mounts"] = list(mounts)

    @staticmethod
    async def _mkdir_in_vm(base_url: str, path: str) -> None:
        """在微虚机里建目录（示意）。真实实现用 E2B SDK 在虚机内执行 ``mkdir -p``。"""
        logger.info("[e2b] mkdir -p %s (vm=%s)", path, base_url)

    async def delete(self, sandbox_id: str, **kwargs: Any) -> None:
        """只删该隔离键对应的沙箱；真实后端这里还要销毁微虚机。"""
        base_url = str(kwargs.get("base_url") or "")
        isolation_key = str(kwargs.get("isolation_key") or "")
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

    async def check_status(self, sandbox_id: str, **kwargs: Any) -> "SandboxStatus":
        """探测虚机是否存活。

        契约（gateway ``_probe_record`` 消费）：
        - 连接被拒 → 返回 ``KILLED``，gateway 删 record，下次 miss 重建；
        - 超时等瞬时错误 → 抛异常，gateway 沿用缓存，不当死处理。
        """
        from openjiuwen.core.sys_operation.sandbox.gateway.sandbox_store import (
            SandboxStatus,
        )

        base_url = str(kwargs.get("base_url") or "").strip()
        if not base_url:
            return SandboxStatus.KILLED
        import httpx

        # 只把"连接被拒"当作虚机已终止；超时等其他异常不拦截，交给 gateway 沿用缓存。
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{base_url.rstrip('/')}/health")
        except httpx.ConnectError:
            return SandboxStatus.KILLED
        return (
            SandboxStatus.RUNNING if resp.status_code == 200 else SandboxStatus.KILLED
        )


def register() -> None:
    """注册到 agent-core；被选中时顺带按配置模型检查自己的配置（平台不代为检查）。"""
    SandboxRegistry.register_launcher(LAUNCHER_TYPE, E2BLauncher)
    try:
        from jiuwenswarm.common.config import (
            get_sandbox_launcher_params,
            get_sandbox_launcher_type,
        )

        if get_sandbox_launcher_type() != LAUNCHER_TYPE:
            return
        E2BConfig.model_validate(get_sandbox_launcher_params(LAUNCHER_TYPE))
    except ValidationError as exc:
        logger.error("[e2b] sandbox.e2b 配置有误: %s", exc)
    except Exception as exc:  # noqa: BLE001 — 检查是旁路，不能影响注册
        logger.warning("[e2b] 检查配置失败: %s", exc)


async def register_extensions(registry: Any = None) -> Any:
    """ExtensionLoader 入口（``await module.register_extensions(registry)``）。"""
    register()
    logger.info("[e2b] registered sandbox backend launcher_type=%r", LAUNCHER_TYPE)

    class _Metadata:
        id = "sandbox_e2b_launcher"
        name = "Sandbox Backend (E2B shape)"
        version = "0.1.0"

    class _ExtensionInfo:
        metadata = _Metadata()

        @staticmethod
        def set_extension_dir(root: Any) -> None:  # noqa: ARG002
            return None

    return _ExtensionInfo()
