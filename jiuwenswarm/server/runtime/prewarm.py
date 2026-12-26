"""AgentServer 端到端启动预热。

进程启动时创建一个临时 JiuWenSwarm DeepAgent 并执行一次简单 query，触发模块
import / checkpointer / 模型 client / DeepAgent 工厂全链路首次初始化，降低首个
真实请求时延。后台执行，失败或超时仅告警不阻塞启动。

模型调用通过 ``WarmupModelClient`` 短路（构造期注入到 ClientRegistry，零
monkeypatch）：走通 DeepAgent 全链路构建，只短路最终 LLM HTTP 调用，不消耗 token。
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import os
import time
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import uuid4

from openjiuwen.core.foundation.llm.model_clients.base_model_client import (
    BaseModelClient,
)
from openjiuwen.core.foundation.llm.schema.message import AssistantMessage
from openjiuwen.core.foundation.llm.schema.message_chunk import (
    AssistantMessageChunk,
)

from jiuwenswarm.common.config import get_config, get_merged_config_dict
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.utils import get_root_dir
from jiuwenswarm.edition import is_enterprise
from jiuwenswarm.server.runtime.chat_startup import mock_warmup
from jiuwenswarm.server.runtime.session import PREWARM_SESSION_ID

logger = logging.getLogger(__name__)


class WarmupModelClient(BaseModelClient):
    """Mock LLM client for startup warmup.

    构造期注入：类定义即触发 ``BaseModelClient.__init_subclass__`` 自动注册到进程级
    ``ClientRegistry``（provider name = "warmup", type = "llm"）。预热 agent 构建时
    ``create_model_client`` 命中本类，走通整个 Model 构建链路（ModelClientConfig 验证、
    create_model_client、callback framework 包装、create_deep_agent 工厂、rails、
    checkpointer），只短路最终 HTTP 调用。
    """

    __client_name__ = "warmup"
    __client_type__ = "llm"

    def __init__(self, model_config: Any, model_client_config: Any) -> None:
        # 跳过 _validate_config（warmup 无需真 api_key/api_base），只存引用。
        self.model_config = model_config
        self.model_client_config = model_client_config

    async def invoke(self, messages: Any, **kwargs: Any) -> AssistantMessage:
        return AssistantMessage(content="warmup ok")

    async def stream(self, messages: Any, **kwargs: Any):  # type: ignore[override]
        yield AssistantMessageChunk(content="warmup ok")

    async def generate_image(self, *args: Any, **kwargs: Any) -> None:
        raise NotImplementedError

    async def generate_speech(self, *args: Any, **kwargs: Any) -> None:
        raise NotImplementedError

    async def generate_video(self, *args: Any, **kwargs: Any) -> None:
        raise NotImplementedError


def _build_warmup_config_base() -> dict[str, Any]:
    """Deep copy 当前 config 并把模型 client_provider 改成 "warmup"。

    覆盖 defaults 列表 + legacy 单条目 + react 段三条路径，确保预热 agent 构建时
    命中 WarmupModelClient。
    """
    cfg = deepcopy(get_config())
    models = cfg.setdefault("models", {})
    # defaults 列表（新格式）。setdefault 确保缺失时回写，避免 mock 不生效。
    if not models.get("defaults"):
        models["defaults"] = [deepcopy(models.get("default") or {})]
    for entry in models["defaults"]:
        client = entry.setdefault("model_client_config", {})
        # Empty deployment placeholders would skip this entry and select a real provider.
        client.update(
            client_provider="warmup",
            model_name=client.get("model_name") or "warmup",
            api_base="https://warmup.invalid",
            api_key=uuid4().hex,  # Nonempty placeholder for model selection, never used for authentication.
            custom_headers={},
        )
    # legacy 单条目
    default_mc = models.get("default", {})
    if isinstance(default_mc.get("model_client_config"), dict):
        default_mc["model_client_config"]["client_provider"] = "warmup"
    # react 段
    react = cfg.get("react", {})
    if isinstance(react.get("model_client_config"), dict):
        react["model_client_config"]["client_provider"] = "warmup"
    return cfg


async def _cleanup_prewarm_agent(agent: Any) -> None:
    """释放预热 agent 持有的 facade / adapter / SessionManager 资源。

    预热 agent 独立构造，不进 AgentManager 缓存，用完即清。必须走门面的
    ``cleanup()``：它会先 ``close_all_sessions()`` 回收 ``__prewarm___session``
    的 processor，再清理 adapter。只调 ``adapter.close`` 会漏掉 SessionManager，
    预热 facade 被 GC 时 asyncio 报 "Task was destroyed but it is pending!"。
    ``agent`` 可能为 None（构造失败时），此时直接返回。
    """
    if agent is None:
        return
    try:
        cleanup = getattr(agent, "cleanup", None)
        if callable(cleanup):
            # 门面 cleanup 是 async；用 isawaitable 判定，兼容测试替身等同步对象，
            # 避免把非协程返回值直接 await。
            result = cleanup()
            if inspect.isawaitable(result):
                await result
                return
        adapter = getattr(agent, "_adapter", None)
        if adapter is None:
            return
        # 兼容非门面实现：DeepAgent 资源释放优先调用 adapter 的 close/teardown。
        close = getattr(adapter, "close", None)
        if callable(close):
            await close()
        elif asyncio.iscoroutinefunction(getattr(adapter, "cleanup", None)):
            await adapter.cleanup()
    except Exception:  # noqa: BLE001
        logger.warning("[Prewarm] cleanup prewarm agent failed", exc_info=True)


def warmup_tiktoken_counter() -> None:
    """阶段0.5：后台预热 tiktoken 词表（仅当精确 token 计数开启）。

    词表缓存位置钉在 ``{root}/cache/tiktoken``，同一部署重启后可直接复用；容器镜像
    已通过 ``TIKTOKEN_CACHE_DIR`` 预置时保持原值。目录由 tiktoken 在首次写缓存时
    自行创建，这里不预建。

    agent-core 在 ``ContextEngine`` 构造时也会触发同一预热（单飞、幂等），本函数只是
    把触发点提前到启动期，避免首个会话等待词表下载。失败仅告警：agent-core 的
    ``TiktokenCounter`` 构造失败会自动回退字符估算，不阻断会话创建。
    """
    try:
        react = get_config().get("react") or {}
        engine = react.get("context_engine_config") or {}
        if not engine.get("enable_tiktoken_counter", False):
            return
        os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(Path(get_root_dir()) / "cache" / "tiktoken"))
        from openjiuwen.core.context_engine.token.tiktoken_counter import (
            start_background_warm_up,
        )

        start_background_warm_up()
        logger.info(
            "[Prewarm] stage=0.5 name=tiktoken_warmup cache_dir=%s",
            os.environ["TIKTOKEN_CACHE_DIR"],
        )
    except Exception:  # noqa: BLE001
        logger.warning("[Prewarm] stage=0.5 tiktoken warm-up failed", exc_info=True)


_skill_index_warmup_task: asyncio.Task | None = None


def _warm_skill_index_sync() -> None:
    from openjiuwen.harness.rails.skills.skill_use_rail import (
        warmup_process_skill_index,
    )

    from jiuwenswarm.common.utils import resolve_agent_registered_skill_dirs

    dirs = [str(p) for p in resolve_agent_registered_skill_dirs()]
    if dirs:
        warmup_process_skill_index(dirs)


def warmup_skill_index_in_background() -> None:
    global _skill_index_warmup_task

    async def _run() -> None:
        t0 = time.perf_counter()
        try:
            await asyncio.to_thread(_warm_skill_index_sync)
        except Exception:
            logger.warning("[Prewarm] stage=0.6 skill_index failed", exc_info=True)
            return
        logger.info(
            "[Prewarm] stage=0.6 name=skill_index elapsed_ms=%.1f",
            (time.perf_counter() - t0) * 1000,
        )

    if _skill_index_warmup_task is None or _skill_index_warmup_task.done():
        _skill_index_warmup_task = asyncio.create_task(_run(), name="startup-warmup-skill-index")


async def _warm_config_and_runtime() -> None:
    from jiuwenswarm.server.agent_ws_server import (
        _warm_interface_deep_module,
    )

    # 阶段0：合并配置缓存预热。
    # ``get_merged_config_dict`` 冷加载（双 YAML 读+合并，实测 ~150ms）会被
    # RuntimePromptRail 的模型名兜底路径在每次模型调用时触发；启动时在线程池里
    # 预热一次，消除首个真实请求的冷加载时延（OA.05000010）。放在快速有界的
    # 阶段1/2 序列里，``ensure_interface_deep_and_checkpointer`` 兜底 await 本
    # task 时即可保证缓存就绪（阶段3 为慢速 fire-and-forget，企业版还会跳过）。
    t0 = time.perf_counter()
    try:
        await asyncio.to_thread(get_merged_config_dict)
    except Exception:  # noqa: BLE001
        logger.warning("[Prewarm] stage=0 merged_config failed", exc_info=True)
    logger.info(
        "[Prewarm] stage=0 name=merged_config elapsed_ms=%.1f",
        (time.perf_counter() - t0) * 1000,
    )

    # 阶段0.5：tiktoken 词表预热。后台线程立即返回，不延后阶段1/2 的完成时间。
    warmup_tiktoken_counter()

    # 阶段0.6：技能索引预热（后台线程，不延后阶段1/2）。
    warmup_skill_index_in_background()

    # 阶段1：interface_deep import（原 _warm_interface_deep_module 职责）。
    # 其内部已有 ``interface_deep_warmup cache=miss ok elapsed_ms=`` 埋点。
    t0 = time.perf_counter()
    try:
        await _warm_interface_deep_module()
    except Exception:  # noqa: BLE001
        logger.warning("[Prewarm] stage=1 import_interface_deep failed", exc_info=True)
    logger.info(
        "[Prewarm] stage=1 name=import_interface_deep elapsed_ms=%.1f",
        (time.perf_counter() - t0) * 1000,
    )


async def _warm_checkpointer() -> None:
    t0 = time.perf_counter()
    try:
        # Import the backend directly: importing its adapter re-export here
        # would wait on the runtime import that this I/O should overlap.
        backend = await asyncio.to_thread(
            importlib.import_module, "jiuwenswarm.server.runtime.agent_adapter.deep.checkpoint_db",
        )
        await backend.ensure_persistent_checkpointer()
    except Exception:  # noqa: BLE001
        logger.warning("[Prewarm] stage=2 checkpointer failed", exc_info=True)
    logger.info(
        "[Prewarm] stage=2 name=checkpointer elapsed_ms=%.1f",
        (time.perf_counter() - t0) * 1000,
    )


async def warmup_import_and_checkpointer(*, parallel_checkpoint: bool = False) -> None:
    """Join both startup stages before requests or the optional warmup query proceed."""
    if parallel_checkpoint:
        await asyncio.gather(_warm_config_and_runtime(), _warm_checkpointer())
    else:
        await _warm_config_and_runtime()
        await _warm_checkpointer()


async def warmup_deep_agent_query(
    *,
    query: str = "hello",
    channel_id: str = "__prewarm__",
    mode: str = "agent",
    timeout_s: float = 120.0,
    mock_model: bool = True,
) -> None:
    """阶段3：创建临时 DeepAgent 并执行一次 query（端到端预热）。

    慢速、独立 fire-and-forget task，**不**由 ``_startup_warmup_task`` 承载——
    这样 ``ensure_interface_deep_and_checkpointer`` 兜底 await 阶段1/2 时不会被
    本阶段的慢速 query（mock ~2-3s / 真实 LLM 最长 timeout_s=120s）阻塞。

    三阶段全部 try/except，失败仅告警不抛。预热 agent 独立构造，不进 AgentManager
    缓存，与生产隔离。本函数应在 ``warmup_import_and_checkpointer`` 之后单独
    ``create_task`` 调用。

    企业版无请求 ``routing`` identity，DeepAgent 预热会误读空模型配置并打 ERROR，
    故跳过阶段3（阶段1/2 import+checkpointer 仍可跑）。
    """
    if is_enterprise():
        logger.info(
            "[Prewarm] skip stage=3 deep agent query on enterprise "
            "(no routing identity for model config)"
        )
        return

    with mock_warmup() if mock_model else nullcontext():
        await _run_query(query, channel_id, mode, timeout_s, mock_model)


async def _run_query(query: str, channel_id: str, mode: str, timeout_s: float, mock_model: bool) -> None:
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm

    t_listen = time.perf_counter()

    # 阶段3a：创建临时 DeepAgent（独立临时实例，不经 AgentManager）。
    config_base = _build_warmup_config_base() if mock_model else get_config()
    # Cloud launchers also call this entry point directly, bypassing AgentWebSocketServer.
    flash = config_base.get("flash")
    if mock_model and mode == "agent":
        if isinstance(flash, dict) and flash.get("enabled") is True:
            mode = "flash"
    agent: Any = None
    t0 = time.perf_counter()
    try:
        agent = JiuWenSwarm()
        await agent.create_instance({}, mode=mode, config_base=config_base)
    except asyncio.CancelledError:
        await _cleanup_prewarm_agent(agent)
        raise
    except Exception:  # noqa: BLE001
        logger.warning("[Prewarm] stage=3a create_instance failed", exc_info=True)
        await _cleanup_prewarm_agent(agent)
        return
    logger.info(
        "[Prewarm] stage=3a name=create_instance elapsed_ms=%.1f",
        (time.perf_counter() - t0) * 1000,
    )

    # 阶段3b：执行 query（复用首请求 latency 风格）。结果不阻塞预热完成。
    request = AgentRequest(
        request_id=f"prewarm-{uuid4().hex[:12]}",
        channel_id=channel_id,
        session_id=PREWARM_SESSION_ID,
        req_method=ReqMethod.CHAT_SEND,
        enable_memory=False if mock_model else None,
        params={"query": query, "mode": mode, "log_as_user": False},
        timestamp=time.time(),
    )
    t0 = time.perf_counter()
    try:
        response = await asyncio.wait_for(agent.process_message(request), timeout=timeout_s)
        if getattr(response, "ok", None) is False:
            logger.warning("[Prewarm] stage=3b query returned an error response, mode=%s", mode)
            return
        logger.info(
            "[Prewarm] stage=3b name=query ok elapsed_ms=%.1f",
            (time.perf_counter() - t0) * 1000,
        )
    except asyncio.CancelledError:
        logger.info("[Prewarm] stage=3b cancelled mode=%s elapsed_ms=%.1f", mode, (time.perf_counter() - t0) * 1000)
        raise
    except asyncio.TimeoutError:
        logger.warning(
            "[Prewarm] stage=3b name=query timeout elapsed_ms=%.1f timeout_s=%.1f",
            (time.perf_counter() - t0) * 1000,
            timeout_s,
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "[Prewarm] stage=3b name=query failed elapsed_ms=%.1f",
            (time.perf_counter() - t0) * 1000,
            exc_info=True,
        )
    finally:
        await _cleanup_prewarm_agent(agent)

    # 总耗时（从阶段3起点起）。
    logger.info(
        "[Prewarm] done mock_model=%s total_ms=%.1f listen_to_ready_ms=%.1f",
        mock_model,
        (time.perf_counter() - t_listen) * 1000,
        (time.perf_counter() - t_listen) * 1000,
    )


async def run_startup_warmup(
    *,
    query: str = "hello",
    channel_id: str = "__prewarm__",
    mode: str = "agent",
    timeout_s: float = 120.0,
    mock_model: bool = True,
) -> None:
    """端到端预热：阶段1/2（import+checkpointer）→ 阶段3（临时 DeepAgent+query）。

    保留向后兼容。新代码应直接调用 ``warmup_import_and_checkpointer`` +
    ``warmup_deep_agent_query`` 并分别 create_task，使 ``_startup_warmup_task``
    只承载阶段1/2（供 ensure_interface_deep_and_checkpointer 兜底 await）。
    """
    await warmup_import_and_checkpointer()
    await warmup_deep_agent_query(
        query=query,
        channel_id=channel_id,
        mode=mode,
        timeout_s=timeout_s,
        mock_model=mock_model,
    )
