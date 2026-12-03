import logging
from typing import TYPE_CHECKING, Any, Callable

from openjiuwen.core.runner.callback.framework import AsyncCallbackFramework

from jiuwenswarm.extensions.callback_compat import unregister_callback_sync
from jiuwenswarm.extensions.extension_tool_entry import ExtensionLocalToolEntry
from jiuwenswarm.gateway import AgentServerClient
from jiuwenswarm.extensions.sdk.agent_server_client import AgentServerClientExtension
from jiuwenswarm.extensions.sdk.crypto_utility import CryptoUtility
from jiuwenswarm.extensions.sdk.telemetry_provider import TelemetryProviderExtension
from jiuwenswarm.extensions.sdk.third_agent import ThirdAgentExtension
from jiuwenswarm.extensions.sdk.skill_source import SkillSourceExtension
from jiuwenswarm.extensions.sdk.skill_meta import (
    SkillMeta,
    SkillMetaSourceExtension,
    validate_skill_meta,
)
from jiuwenswarm.extensions.types import ExtensionConfig
from jiuwenswarm.common.security.base_crypto import CryptoProvider
from jiuwenswarm.gateway.routing.third_agent import ThirdAgent

if TYPE_CHECKING:
    from jiuwenswarm.extensions.sdk.config_provider import ConfigProviderExtension
    from jiuwenswarm.extensions.sdk.path_provider import PathProviderExtension

_logger = logging.getLogger(__name__)


class ExtensionRegistry:
    _instance: "ExtensionRegistry | None" = None

    def __init__(
        self,
        callback_framework: AsyncCallbackFramework,
        config: dict[str, Any],
        logger: Any,
    ):
        self._agent_server_client: AgentServerClientExtension | None = None
        self._crypto_tool: CryptoUtility | None = None
        self._third_agent: ThirdAgentExtension | None = None
        self._telemetry_provider: TelemetryProviderExtension | None = None
        self._skill_source_extensions: dict[str, SkillSourceExtension] = {}
        #: 沙箱技能元数据：注册期校验并冻结的清单（装配期喂给 SkillUseRail，运行期零扩展代码执行）。
        self._skill_meta: list[SkillMeta] = []
        self._skill_meta_names: set[str] = set()
        #: 出站事件流扩展：name -> OutboundStreamExtension（用户实现映射）。
        self._outbound_stream_extensions: dict[str, Any] = {}
        self.callback_framework = callback_framework
        self._config = ExtensionConfig(config=config, logger=logger)
        self._extension_local_tool_entries: list[ExtensionLocalToolEntry] = []

    @classmethod
    def get_instance(cls) -> "ExtensionRegistry":
        if cls._instance is None:
            raise RuntimeError("ExtensionRegistry 尚未初始化，请先调用 create_instance()")
        return cls._instance

    def update_config(self, full_config) -> None:
        self._config.config = full_config

    @classmethod
    def create_instance(
        cls,
        callback_framework: AsyncCallbackFramework,
        config: dict[str, Any],
        logger: Any,
    ) -> "ExtensionRegistry":
        if cls._instance is not None:
            logger.warning("ExtensionRegistry 已初始化，将返回已存在实例")
            return cls._instance
        cls._instance = cls(
            callback_framework=callback_framework,
            config=config,
            logger=logger,
        )
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        if cls._instance is not None:
            cls._instance.clear_outbound_stream_extensions()
        cls._instance = None

    @classmethod
    async def trigger_if_initialized(
        cls,
        event: str,
        context: Any | None = None,
        **kwargs: Any,
    ) -> bool:
        """已初始化时触发事件并返回 True；未初始化时记 debug 日志跳过并返回 False。

        仅兜 ``get_instance()`` 的 RuntimeError（registry 未初始化）；
        ``trigger()`` 自身的异常按原语义向上传播——扩展的 abort 不应被吞。
        """
        try:
            instance = cls.get_instance()
        except RuntimeError:
            _logger.debug(
                "[ExtensionRegistry] not initialized, skip hook %s", event
            )
            return False
        await instance.trigger(event, context, **kwargs)
        return True

    def register_agent_server_client(self, extension: AgentServerClientExtension) -> None:
        self._agent_server_client = extension

    @staticmethod
    def register_path_provider(extension: "PathProviderExtension") -> None:
        from jiuwenswarm.common.path_provider import register_path_provider

        provider = extension.get_path_provider()
        register_path_provider(provider)

    @staticmethod
    def register_config_provider(extension: "ConfigProviderExtension") -> None:
        from jiuwenswarm.common.config_provider import register_config_provider

        provider = extension.get_config_provider()
        register_config_provider(provider)

    def register_crypto_utility(self, extension: CryptoUtility) -> None:
        self._crypto_tool = extension

    def register_third_agent(self, extension: ThirdAgentExtension) -> None:
        self._third_agent = extension

    def register_telemetry_provider(
        self, extension: TelemetryProviderExtension
    ) -> None:
        self._telemetry_provider = extension

    def register_skill_source_extension(self, extension: SkillSourceExtension) -> None:
        """Register one trusted Skill Source provider factory.

        A configured ``source_id`` is bound to this factory later by AgentServer;
        extensions must not register tenant-specific provider instances here.
        """
        provider_type = str(extension.provider_type or "").strip()
        if not provider_type:
            raise ValueError("skill source provider_type is required")
        if provider_type in self._skill_source_extensions:
            raise ValueError(f"duplicate skill source provider_type: {provider_type}")
        self._skill_source_extensions[provider_type] = extension

    def get_skill_source_extension(self, provider_type: str) -> SkillSourceExtension | None:
        return self._skill_source_extensions.get(str(provider_type or "").strip())

    def list_skill_source_extensions(self) -> list[SkillSourceExtension]:
        return [self._skill_source_extensions[key] for key in sorted(self._skill_source_extensions)]

    def register_skill_meta_source(self, extension: SkillMetaSourceExtension) -> None:
        """Register one sandbox-skill meta provider; the list freezes at registration.

        注册期调用一次 ``fetch_skills()``，逐条校验并冻结（运行期不再执行扩展代码，
        详见 ``extensions/sdk/skill_meta.py`` 的 v1 契约）。技能名进程内全局唯一；
        违例抛 ``ValueError`` —— 该扩展加载失败，不影响其他扩展（与
        ``register_skill_source_extension`` 同款语义）。校验全部通过之后才写入，
        失败的注册不会留下部分数据。
        """
        metas = extension.fetch_skills()
        if not isinstance(metas, (list, tuple)):
            raise ValueError("fetch_skills() must return a list or tuple")
        frozen: list[SkillMeta] = []
        names: list[str] = []
        for meta in metas:
            normalized = validate_skill_meta(meta)
            if normalized.name in names or normalized.name in self._skill_meta_names:
                raise ValueError(f"duplicate skill meta name: {normalized.name}")
            names.append(normalized.name)
            frozen.append(normalized)
        self._skill_meta.extend(frozen)
        self._skill_meta_names.update(names)
        _logger.info(
            "[ExtensionRegistry] skill meta registered: %s", names or "(none)"
        )

    def list_skill_meta(self) -> list[SkillMeta]:
        """已注册（冻结）的沙箱技能元数据清单；装配期读取。"""
        return list(self._skill_meta)

    def register_outbound_stream_extension(self, name: str, extension: Any) -> None:
        """登记一个出站事件流扩展（用户实现：把 E2A 事件映射成自己的协议）。

        名字由 ``config.yaml`` 的 ``outbound_stream.channels`` 引用；
        同名重复注册直接报错，避免配置命中歧义。
        """
        n = str(name or "").strip()
        if not n:
            raise ValueError("outbound stream extension name must be non-empty")
        if n in self._outbound_stream_extensions:
            raise ValueError(f"duplicate outbound stream extension: {n}")
        self._outbound_stream_extensions[n] = extension

    def get_outbound_stream_extension(self, name: str) -> Any | None:
        """按名字取出出站事件流扩展；未注册时返回 ``None``。"""
        return self._outbound_stream_extensions.get(str(name or "").strip())

    def list_outbound_stream_extensions(self) -> list[str]:
        """已登记的出站事件流扩展名（诊断 / 测试用）。"""
        return sorted(self._outbound_stream_extensions)

    def clear_outbound_stream_extensions(self) -> None:
        """清空已登记的出站事件流扩展（测试 / 进程重启用）。"""
        self._outbound_stream_extensions.clear()

    def get_agent_server_client_extension(self) -> AgentServerClientExtension | None:
        return self._agent_server_client

    def get_agent_server_client(self) -> AgentServerClient | None:
        ext = self._agent_server_client
        return ext.get_client() if ext is not None else None

    def get_crypto_utility_extension(self) -> CryptoUtility | None:
        return self._crypto_tool

    def get_crypto_provider(self) -> CryptoProvider | None:
        ext = self._crypto_tool
        return ext.get_crypto() if ext is not None else None

    def get_third_agent_extension(self) -> ThirdAgentExtension | None:
        return self._third_agent

    def get_telemetry_provider_extension(
        self,
    ) -> TelemetryProviderExtension | None:
        return self._telemetry_provider

    def get_third_agent(self) -> ThirdAgent | None:
        """Return registered ThirdAgent, or None when no extension registered."""
        ext = self._third_agent
        return ext.get_third_agent() if ext is not None else None

    @property
    def extension_local_tool_entries(self) -> list[ExtensionLocalToolEntry]:
        return self._extension_local_tool_entries

    def register_tool(
        self,
        name: str,
        description: str,
        input_params: dict[str, Any],
        func: Callable[..., Any],
        *,
        source_id: str = "extension",
    ) -> None:
        """登记扩展本地工具

        Args:
            name: 工具名（与内置工具冲突时将在 create_instance 合并阶段跳过并打日志）。
            description: 工具说明。
            input_params: 与 ToolCard 一致的入参 schema 字典。
            func: 同步调用实现；返回值需可被框架序列化为工具结果。
            source_id: 扩展标识，用于生成稳定 ToolCard.id 与日志。
        """
        n = (name or "").strip()
        if not n:
            raise ValueError("register_tool: name must be non-empty")
        sid = (source_id or "").strip() or "extension"
        if not isinstance(input_params, dict):
            raise TypeError("register_tool: input_params must be a dict")
        if not callable(func):
            raise TypeError("register_tool: func must be callable")
        self._extension_local_tool_entries.append(
            ExtensionLocalToolEntry(
                name=n,
                description=description or "",
                input_params=input_params,
                func=func,
                source_id=sid,
            )
        )

    def register(
        self,
        event: str,
        handler: Callable,
        priority: int = 100,
        **kwargs,
    ) -> None:
        self.callback_framework.register_sync(event, handler, priority=priority, **kwargs)

    def unregister(self, event: str, handler: Callable | None = None) -> None:
        unregister_callback_sync(self.callback_framework, event, handler)

    async def trigger(self, event: str, context: Any | None = None, **kwargs: Any) -> None:
        """触发事件。约定由调用方传入的 context 承载回调副作用"""
        if context is None and not kwargs:
            await self.callback_framework.trigger(event)
        elif context is not None:
            await self.callback_framework.trigger(event, context, **kwargs)
        else:
            await self.callback_framework.trigger(event, **kwargs)

    @property
    def config(self) -> ExtensionConfig:
        return self._config
