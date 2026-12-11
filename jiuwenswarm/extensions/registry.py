import logging
import threading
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

#: 每轮向扩展取技能清单时最多等多久（秒）。扩展跑在独立线程里：超时就不再等它，
#: 沿用上一份清单并告警一次；那个线程没结束之前，后续轮次直接跳过，不会每轮都卡。
_SKILL_META_FETCH_TIMEOUT_SECONDS = 2.0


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
        #: 沙箱技能元数据：已注册的扩展，以及每个扩展最近一次通过校验的清单（两者按下标一一对应）。
        #: 清单不是注册后就不变的：平台每轮对话刷新技能列表时都会重新向扩展获取（refresh_skill_meta）。
        self._skill_meta_sources: list[SkillMetaSourceExtension] = []
        self._skill_meta_by_source: list[list[SkillMeta]] = []
        #: 沙箱技能清单的共享状态锁：``_skill_meta_by_source`` / 进行中的取数与刷新标记
        #: 会被后台刷新线程读写，事件循环线程只读快照。
        self._skill_meta_lock = threading.Lock()
        #: 是否有一次后台刷新在跑：True 时新的刷新请求记为待办、由该线程结束后补跑。
        self._skill_meta_refresh_running = False
        #: 在飞的一轮结束后是否需要再补一轮（有刷新请求落在飞行期间时置位）。
        self._skill_meta_refresh_pending = False
        #: 正在后台取数的扩展下标；取数没返回时后续刷新跳过该扩展，避免反复起线程。
        self._skill_meta_inflight: set[int] = set()
        #: 已就取数超时告警过的扩展下标，每种只告警一次（成功刷新后清除）。
        self._skill_meta_timeout_warned: set[int] = set()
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

    @staticmethod
    def _validated_skill_meta(extension: SkillMetaSourceExtension) -> list[SkillMeta]:
        """向扩展取清单并逐条校验，返回校验后的新列表。

        清单不是列表、有条目不合法、或条目之间重名时抛 ``ValueError``。
        """
        metas = extension.fetch_skills()
        if not isinstance(metas, (list, tuple)):
            raise ValueError("fetch_skills() must return a list or tuple")
        validated: list[SkillMeta] = []
        for meta in metas:
            normalized = validate_skill_meta(meta)
            if any(item.name == normalized.name for item in validated):
                raise ValueError(f"duplicate skill meta name: {normalized.name}")
            validated.append(normalized)
        return validated

    @staticmethod
    def _reject_taken_names(metas: list[SkillMeta], taken: set[str]) -> None:
        for meta in metas:
            if meta.name in taken:
                raise ValueError(f"duplicate skill meta name: {meta.name}")

    def _other_skill_meta_names(self, index: int) -> set[str]:
        """除第 ``index`` 个扩展之外，其余扩展当前清单占用的技能名。"""
        names: set[str] = set()
        with self._skill_meta_lock:
            snapshot = [list(metas) for metas in self._skill_meta_by_source]
        for position, metas in enumerate(snapshot):
            if position == index:
                continue
            for meta in metas:
                names.add(meta.name)
        return names

    def _warn_skill_meta_timeout(
        self, index: int, extension: SkillMetaSourceExtension, reason: str
    ) -> None:
        """扩展取数超时或仍在进行：沿用上一份清单，每种情况只告警一次。"""
        with self._skill_meta_lock:
            if index in self._skill_meta_timeout_warned:
                return
            self._skill_meta_timeout_warned.add(index)
        _logger.warning(
            "[ExtensionRegistry] 沙箱技能清单取数超时，沿用上一次的清单"
            "（extension=%s，%s）",
            type(extension).__name__,
            reason,
        )

    def _fetch_skill_meta_bounded(
        self, index: int, extension: SkillMetaSourceExtension
    ) -> list[SkillMeta] | None:
        """在独立线程里向扩展取一次清单，最多等一个超时；超时返回 ``None``。

        只被后台刷新线程调用，所以这里的等待不会碰到事件循环：超时只用来防止一个
        卡死的扩展把刷新线程永远占住，让之后的轮次还能刷新其他扩展。取数成功后由
        调用线程写快照，共享状态经 ``_skill_meta_lock`` 保护。
        """
        with self._skill_meta_lock:
            busy = index in self._skill_meta_inflight
            if not busy:
                self._skill_meta_inflight.add(index)
        if busy:
            self._warn_skill_meta_timeout(index, extension, "上一次取数仍未返回")
            return None
        outcome: dict[str, Any] = {}

        def _run() -> None:
            try:
                outcome["value"] = self._validated_skill_meta(extension)
            except Exception as exc:  # noqa: BLE001 — 线程内异常交回调用线程处理
                outcome["error"] = exc
            finally:
                with self._skill_meta_lock:
                    self._skill_meta_inflight.discard(index)

        worker = threading.Thread(target=_run, name=f"skill-meta-{index}", daemon=True)
        worker.start()
        worker.join(_SKILL_META_FETCH_TIMEOUT_SECONDS)
        if worker.is_alive():
            self._warn_skill_meta_timeout(
                index,
                extension,
                f"超过 {_SKILL_META_FETCH_TIMEOUT_SECONDS:g}s 未返回",
            )
            return None
        error = outcome.get("error")
        if error is not None:
            raise error
        value = outcome.get("value")
        return value if isinstance(value, list) else []

    def register_skill_meta_source(self, extension: SkillMetaSourceExtension) -> None:
        """注册一个沙箱技能清单的提供方。

        注册时调用一次 ``fetch_skills()`` 并校验。技能名进程内唯一；违例抛
        ``ValueError``：该扩展加载失败，不影响其他扩展。校验全部通过之后才写入，失败的
        注册不会留下部分数据。

        注册之后清单仍然会变：平台每轮对话刷新技能列表时都会重新向扩展获取，见
        :meth:`refresh_skill_meta`。
        """
        validated = self._validated_skill_meta(extension)
        taken = self._other_skill_meta_names(len(self._skill_meta_sources))
        self._reject_taken_names(validated, taken)
        with self._skill_meta_lock:
            self._skill_meta_sources.append(extension)
            self._skill_meta_by_source.append(validated)
        _logger.info(
            "[ExtensionRegistry] skill meta registered: %s",
            [meta.name for meta in validated] or "(none)",
        )

    def refresh_skill_meta(self) -> list[SkillMeta]:
        """向扩展重新获取沙箱技能清单；**当轮立即返回当前生效的清单**。

        刷新在后台线程里进行（同时至多一个）：调用方是每轮对话的技能刷新，跑在
        AgentServer 的事件循环线程上，这里从不同步等待扩展取数——慢扩展只会让
        清单晚一两轮生效，不会阻塞任何会话。新清单写好后从下一轮对话起可见。
        已经有一次刷新在跑时，本轮不再叠加新的刷新线程；但会**记下这次请求**，
        在飞的那轮结束后立刻再补一轮，所以改源后紧跟的那次调用不会被正在跑的
        旧一轮吞掉（测试依赖这一点保证「改源后必有一轮刷新观察到新清单」）。

        每个扩展各自刷新：某个扩展抛出异常、返回不合法的条目、与其他扩展的技能
        重名，或者取数超过 ``_SKILL_META_FETCH_TIMEOUT_SECONDS`` 时，这个扩展沿用
        上一次的清单并记一条告警；其他扩展照常更新。
        """
        with self._skill_meta_lock:
            if not self._skill_meta_sources:
                return [meta for metas in self._skill_meta_by_source for meta in metas]
            if self._skill_meta_refresh_running:
                # 有刷新在飞：不叠加线程，标记结束后补一轮。
                self._skill_meta_refresh_pending = True
                return [meta for metas in self._skill_meta_by_source for meta in metas]
            self._skill_meta_refresh_running = True
            sources = list(self._skill_meta_sources)
        threading.Thread(
            target=self._refresh_skill_meta_worker,
            args=(sources,),
            name="skill-meta-refresh",
            daemon=True,
        ).start()
        with self._skill_meta_lock:
            return [meta for metas in self._skill_meta_by_source for meta in metas]

    def _refresh_skill_meta_worker(
        self, sources: list[SkillMetaSourceExtension]
    ) -> None:
        """后台刷新线程：逐个扩展取数并写入快照（ ``refresh_skill_meta`` 触发）。"""
        try:
            self._refresh_skill_meta_pass(sources)
            while True:
                with self._skill_meta_lock:
                    if not self._skill_meta_refresh_pending:
                        self._skill_meta_refresh_running = False
                        return
                    self._skill_meta_refresh_pending = False
                    sources = list(self._skill_meta_sources)
                self._refresh_skill_meta_pass(sources)
        finally:
            with self._skill_meta_lock:
                self._skill_meta_refresh_running = False

    def _refresh_skill_meta_pass(
        self, sources: list[SkillMetaSourceExtension]
    ) -> None:
        """一轮刷新：逐个扩展取数并写入快照。调用方持有刷新循环。"""
        for index, extension in enumerate(sources):
            try:
                validated = self._fetch_skill_meta_bounded(index, extension)
                if validated is None:
                    # 超时或上一次取数还没返回：沿用上一份清单，已经告警过。
                    continue
                self._reject_taken_names(validated, self._other_skill_meta_names(index))
            except Exception as exc:  # noqa: BLE001 — 扩展取数失败不得影响对话
                _logger.warning(
                    "[ExtensionRegistry] 刷新沙箱技能清单失败，沿用上一次的清单"
                    "（extension=%s）: %s",
                    type(extension).__name__,
                    exc,
                )
                continue
            with self._skill_meta_lock:
                self._skill_meta_timeout_warned.discard(index)
                if index >= len(self._skill_meta_by_source):
                    # 快照之后又注册了新扩展：注册时已取过一次，跳过。
                    continue
                previous = self._skill_meta_by_source[index]
            if [(meta.name, meta.description) for meta in validated] != [
                (meta.name, meta.description) for meta in previous
            ]:
                _logger.info(
                    "[ExtensionRegistry] skill meta changed（extension=%s）: %s -> %s",
                    type(extension).__name__,
                    [meta.name for meta in previous],
                    [meta.name for meta in validated],
                )
            with self._skill_meta_lock:
                self._skill_meta_by_source[index] = validated

    def list_skill_meta(self) -> list[SkillMeta]:
        """当前生效的沙箱技能清单（各扩展按注册顺序拼接）；每次返回新列表。"""
        with self._skill_meta_lock:
            return [meta for metas in self._skill_meta_by_source for meta in metas]

    def has_skill_meta_source(self) -> bool:
        """是否有扩展注册了沙箱技能清单。注册了的扩展当前可以一个技能都没有。"""
        return bool(self._skill_meta_sources)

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
