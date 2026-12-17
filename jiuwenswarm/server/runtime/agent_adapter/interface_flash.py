# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Flash 模式适配器 — 轻量受限 agent profile。

仿照 :class:`JiuwenSwarmCodeAdapter` 的「独立 mode + 继承 DeepAdapter」结构，flash
是和 agent / code 平级的独立 mode：``create_adapter(mode="flash")`` 工厂分叉，
``AgentManager`` 按 ``mode:sub_mode:project_dir`` 缓存到独立 facade，同一 sidecar
进程同时服务 flash 与 agent 两套 agent，互不串味、不重启。

flash 是一个**固定语义的 mode**——它的定义（行为开关 + rail 白名单 + 工具面）和
它的实现都内聚在本文件；工具权限沿用全局 config，其余 profile 行为不依赖
config.yaml。父类只提供通用工具工厂与生命周期扩展点，不感知具体 flash 工具。
这与 code 模式
一致：CodeAdapter 把 ``_FIXED_RAIL_NAMES`` / ``_is_code_agent`` 等定义硬编码为
类常量，flash 同样把行为开关、keep 白名单与工具面裁剪作为类常量/override。

部署组合提示：OfficeClaw 交互请求由 Relay 显式发送 ``mode=flash`` 选型，
不再由 ``flash.enabled`` 将普通 Agent 请求自动转换为 Flash；其它渠道和后台
来源沿用各自的既有路由策略。具体准入与会话续接由 ``_shared`` 的模式解析负责。
flash 白名单包含 ``_context_overflow_recovery_rail``（仅上下文溢出兜底，
正常路径零开销）与 ``_llm_retry_rail``（不保留时工厂回退 SDK 原版 rail，
重试耗尽没有用户可见错误），其余健壮性 rail 不保留，长文档 / 弱网任务的容错
仍弱于 normal，部署时需评估所选 Flash profile 的能力边界。

flash 行为由类常量定义：
- :data:`_FLASH_REACT_OVERRIDE` — react/evolution 覆盖（``enable_task_loop=false``
  等）与渐进式工具的常驻名单（``tool_lazy_load.eager_tools`` 整表替换），深合并
  进 config_base，使 ``_resolve_enable_task_loop`` 读到 task_loop=false。
- :data:`_FLASH_RAIL_KEEP` — rail 白名单（attr_name），``_instantiate_rails`` 实例化
  前据此裁剪 ``_build_agent_rails`` 的全量 rail 表。
- :data:`_PROFILE_PROTECTED_RAILS` — 白名单下也必留的 rail（丢掉会留下半成品
  依赖或破坏安全不变量，如 ``_disabled_tools_rail``）。
- :data:`_FLASH_TOOL_CARD_DROP_NAMES` — ``_get_tool_cards`` 末尾按名剔除的工具卡。

覆盖宿主方法注入 flash 行为，主要分为三组：
- 工具工厂与生命周期 — ``_build_web_tools`` / ``_build_cron_tools`` /
  ``_cron_tool_names`` / ``_build_progressive_tool_rail``，仅为 flash 注册
  ``web_flash`` 与 ``cron_flash``。
- :meth:`_prepare_instance_config_and_checkpoint` — 在 checkpoint I/O 期间补全基础配置并应用 Flash 覆盖。
- :meth:`_apply_reload_config_snapshot` — super 把 ``_config_cache`` 重置成全局
  react，这里再合一次 flash 覆盖并重置两个 cache，防止热重载把 task_loop 翻回 true。
- :meth:`_instantiate_rails` — super 的 ``_build_agent_rails`` 实例化前调用本方法；
  先按白名单裁剪 rail_infos，再 ``super()`` 实例化。
- :meth:`_update_rails_for_mode` — 每请求调用（interface_deep.py:10596）。父类会调
  ``_update_agent_rails()`` 动态注册 context_assemble / memory 等 rail，绕过
  ``_instantiate_rails`` 的白名单裁剪——flash 覆盖此方法不调 ``_update_agent_rails()``，
  单独装配身份上下文和记忆，并卸载白名单外的动态 rail。
- :meth:`try_start_dreaming` / :meth:`try_stop_dreaming` — no-op。flash 支持
  受限 skill 自演进，但不挂 memory dreaming（被动记忆巩固）与 TTSE。

工具面 override（rail 构建 / 工具卡注册两个层面，类都来自
``jiuwenswarm.agents.harness.flash`` 包）：
- :meth:`_build_task_planning_rail` → FlashTodoRail（todo 4→1 统一工具）
- :meth:`_build_memory_rail` → FlashMemoryRail（memory 5→1 统一工具 + 群聊只读开关）
- :meth:`_build_filesystem_rail` → SlimSysOperationRail（不注册 powershell /
  list_files；glob / read 注册 flash 增强版）
- :meth:`_resolve_skill_mode` — 钉死 ALL（ListSkillTool 仅 AUTO_LIST 注册，flash
  技能发现走 search_skill 自动安装闭环，技能卡只保留 skill_tool）
- :meth:`_iter_runtime_audio_tools` — 音频全有或全无（无配置不降级 audio_metadata）
- :meth:`_get_tool_cards` — 裁剪 wiki/acp 与 stock 技能三卡，换装 SlimSkillToolkit
  （search_skill 折叠自动安装）
- :meth:`_update_runtime_config` — super() 后修正统一 memory 卡的群聊只读/恢复

reload 一致性：``_get_current_agent_rails`` 的四个复活点（skill_rail /
skill_credential / skill_active_state / disabled_tools）全部在 keep 白名单内，
冷启动表项经 override 构建 flash 变体后，reload 复用/重建走的也是同一批 override，
冷热两态不漂移。

要调 flash 的行为，改本文件的类常量（纳入代码审查/版本管理），而非 config.yaml。
可选的已安装技能检索扩展独立于固定 profile，由 ``flash.skill_selection.enabled``
控制；扩展缺失或关闭时保留原生技能流程，只在本适配器接入。
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import time
from contextlib import contextmanager
from typing import Any

from openjiuwen.core.foundation.store.base_embedding import EmbeddingConfig
from openjiuwen.harness.rails import SkillUseRail

try:
    from jiuwenswarm.agents.harness.flash.skill_selection import startup_lifecycle
except ImportError:
    # Skill selection remains an optional, removable Flash extension.
    startup_lifecycle = None

from jiuwenswarm.agents.harness.common.memory.config import (
    get_embed_config,
    is_proactive_memory,
)
from jiuwenswarm.agents.harness.common.tools.xiaoyi_phone_tools import (
    add_collection,
    call_phone,
    convert_timestamp_to_utc8_time,
    create_alarm,
    create_calendar_event,
    create_note,
    delete_alarm,
    delete_collection,
    get_user_location,
    image_reading,
    modify_alarm,
    modify_note,
    query_collection,
    save_file_to_file_manager,
    save_media_to_gallery,
    search_alarms,
    search_calendar_event,
    search_contact,
    search_file,
    search_message,
    search_notes,
    search_photo_gallery,
    send_message,
    upload_file,
    upload_photo,
    view_push_result,
    xiaoyi_gui_agent,
)
from jiuwenswarm.agents.harness.flash import (
    FlashMemoryRail,
    FlashSubagentRail,
    FlashTodoRail,
    SlimSkillToolkit,
    SlimSysOperationRail,
)
from jiuwenswarm.agents.harness.flash.rails.flash_stream_event_rail import FlashStreamEventRail
from jiuwenswarm.common.flash_task_snapshot import encode_task_list, execution_rows, flash_task_format, task_update
from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.common.todo_snapshot import versioned_todo_output
from jiuwenswarm.common.config import (
    coerce_config_bool,
    get_evolution_review_trigger_enabled,
    get_skill_create_enabled,
    resolve_string_or_list_config,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
    _CRON_TOOL_NAMES,
    _DEFAULT_PROGRESSIVE_EAGER_TOOLS,
    _RailBuildInfo,
    _TURN_TERMINAL_EVENT_TYPES,
    _build_context_assemble_rail,
    _build_skill_protocol_prompt_rail,
    _is_foreign_stream_source,
    _resolve_instance_config_base,
    acp_chat,
    create_vision_tools,
    generate_image,
    get_config,
    is_skill_retrieval_enabled,
    parse_int,
    SkillToolkit,
    SymphonyToolkit,
    video_understanding,
    wiki_ingest,
    wiki_lint,
    wiki_query,
)
from jiuwenswarm.telemetry.attributes import (
    JIUWENCLAW_AGENT_PROFILE,
    JIUWENCLAW_AGENT_RAILS,
)
from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
    TOOL_PERMISSION_CONTEXT,
)
from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
    TurnFinalizerRail,
    TurnTodoLoader,
)

logger = logging.getLogger(__name__)
_FLASH_TURBO_TOOL_NAME = "skill_acceleration_exec"

# flash 专属配置开关的键名（双读：flash.<key> 优先、react.<key> 兜底）。
# 只覆盖「flash 自有、docstring 声明为 flash.*」的开关；skill_turbo / disabled_tools
# 等与 Deep 共享的 react.* 键不在此列，仍走 react.* 单一语义，避免命名空间串味。
_FLASH_OWNED_CONFIG_KEYS: frozenset[str] = frozenset({
    "persona",
    "safety",
    "tool_guide",
    "response",
    "composer",
    "repeat_call_guard",
    "skill_catalog",
    "state",
    "pressure",
    "relay_merge",
    "section_order",
    "audit",
})


def _flash_evolution_enabled(config: dict[str, Any] | None) -> bool:
    """Return the Flash-only online skill-evolution switch (default false)."""
    flash = config.get("flash") if isinstance(config, dict) else None
    evolution = flash.get("evolution") if isinstance(flash, dict) else None
    if not isinstance(evolution, dict):
        return False
    return coerce_config_bool(evolution.get("enabled", False), default=False)


def _flash_skill_sleep_enabled(config: dict[str, Any] | None) -> bool:
    """Return the Flash-only SkillSleep switch (default true, as in Deep)."""
    flash = config.get("flash") if isinstance(config, dict) else None
    evolution = flash.get("evolution") if isinstance(flash, dict) else None
    skill_sleep = evolution.get("skill_sleep") if isinstance(evolution, dict) else None
    if not isinstance(skill_sleep, dict):
        return True
    return coerce_config_bool(skill_sleep.get("enabled", True), default=True)


class _FlashFileTransitionRail(TurnFinalizerRail):
    """Temporary file-only path until the delivery owner supplies the dedicated Rail."""

    def __init__(self, loader, record):
        super().__init__(todo_loader=loader)
        self._record = record

    async def _load_rows(self, ctx):
        # No Todo read, closing-model verdict or evidence-based writeback. The
        # parent still initializes artifact tracking and checks actual candidates.
        return []

    async def _emit(self, ctx, payload):
        # Suppress the legacy terminal frame. Only forward confirmed file facts.
        self._record(payload)


class JiuwenSwarmFlashAdapter(JiuWenSwarmDeepAdapter):
    """Flash 模式适配器 — 极简单 agent profile（单轮、无 task loop）。

    继承 :class:`JiuWenSwarmDeepAdapter`，通过工具工厂、配置合并和 rail 生命周期
    扩展点注入 flash 行为；覆盖五个宿主方法
    （``create_instance`` / ``_apply_reload_config_snapshot`` / ``_instantiate_rails``
    / ``_update_rails_for_mode`` / ``try_start_dreaming``）注入 flash 的行为覆盖与
    rail 裁剪，再覆盖一组构建方法/钩子替换工具面（todo / memory 统一、
    文件系统精简、skill 面只留 skill_tool），不重写 ``_build_agent_rails`` 本体
    ——复用父类按 mode 构建的 rail 表，只在其实例化前用白名单裁剪。
    """

    # Keep image SDK initialization out of Flash's first model call path.
    _defer_image_sdk_imports = True
    _deepresearch_requires_todo_owner = True

    # ── flash 行为定义（类常量，仿 CodeAdapter._FIXED_RAIL_NAMES） ─────────
    # react/evolution 覆盖：深合并进 config_base 的 react 段。这些是 flash
    # 「单轮、无 task loop、无 SkillCreate / review follow-up」的定义性属性，
    # 非可调参数。``skill_evolution`` 交给部署配置决定，Flash 只挂受限演进 rail。
    #   enable_task_loop=false       — flash 不跑多轮 task 协调循环，只单轮 ReAct。
    #   skill_create=false           — 与 review_trigger 同为 false，否则触发 force-revive
    #                                  把 enable_task_loop 强拉回 true。
    #   review_trigger=false         — 同上。
    #   tool_lazy_load.eager_tools   — 渐进式工具呈现的常驻名单。深合并对 list 是
    #                                  整表替换，须写全 flash 最终列表（统一 todo
    #                                  替换 todo_create/list/get/modify，去掉
    #                                  list_files；记忆 5→1 归 FlashMemoryRail，
    #                                  「主动模式」任务开始检索一次须直接可调，故入常驻；
    #                                  tools_search/invoke_tool 由
    #                                  _normalize_progressive_eager_tools 自动补回）。
    #                                  enabled 不强制——flash 的精简来自 rail 构建层，
    #                                  lazy load 只影响呈现方式，交给部署配置。
    _FLASH_REACT_OVERRIDE: dict[str, Any] = {
        "enable_task_loop": False,
        "evolution": {
            "skill_create": False,
            "review_trigger": False,
        },
        "tool_lazy_load": {
            "eager_tools": [
                "web_search",
                "fetch_webpage",
                "ask_user",
                # task_tool 必须常驻可见，否则 ProgressiveToolRail 会滤掉、
                # flash 无法把任务委派给 subagent（FlashSubagentRail 每轮提示
                # “一次性发出全部 task_tool 调用”，deep eager 同名常驻）。
                "task_tool",
                # 公共 prompt「文件发送」段强制引导调用，不可见即成幽灵调用。
                "send_file_to_user",
                "read_file",
                "write_file",
                "edit_file",
                "glob",
                "grep",
                "bash",
                # 技能总则（flash_skill_rail _OVERVIEW）引导用 search_skill
                # 检索已安装技能，不 eager 则该引导指向不可见工具。
                "search_skill",
                "skill_tool",
                "skill_complete",
                "todo",
                # FlashMemoryRail 每轮注入 memory(mode=search) 提示，
                # 不 eager 则该 rail 引导形同虚设（deep eager 五件套同理）。
                "memory",
                "office_claw_list_wishes",
            ],
        },
    }

    # 沙箱技能元数据 provider：flash 复用父类的 _build_skill_rail，但按设计不注入——
    # flash 的技能选型只处理本地技能目录，远端条目在选型阶段会被拒绝。
    # 覆盖为 False 兑现 F_07 的 flash 排除；deep / code 保持父类的 True。
    _remote_skill_provider_enabled: bool = False

    # rail 白名单（attr_name）：只保留这些 + PROTECTED，其余 drop。这是 flash 能力
    # 的边界——和 code 模式的 _FIXED_RAIL_NAMES 同性质，是 mode 的固定定义。
    #
    # _skill_rail（SkillUseRail）：技能执行能力的唯一来源——SkillTool /
    # ListSkillTool 由其 setup() 注册（全仓库无其它注册点），技能目录/引导 prompt
    # 也由它注入。「技能执行」≠「技能演进」：前者是跑已安装技能，flash 必须保留
    # （否则 search/install 得到却执行不了，后台 skill_turbo PPT 等直接失败）；
    # 后者中的受限演进 rail（SkillEvolutionRail / EvolutionInterruptRail /
    # SkillSleepRail）由本仓保留，SkillCreate 仍排除。两者分开。
    # _skill_credential_injection_rail：技能 envs（react.skill_envs 凭证）注入，
    # 没有 it 则带凭证的技能跑不起来，与 _skill_rail 同进同出。
    # _ask_user_rail：交互请求由 _set_user_interaction_enabled（在
    # _update_rails_for_mode 之后调用）按 supports_user_interaction 动态挂载/卸载，
    # 非交互请求自动卸载。放进白名单是为了让 _drop_non_whitelist_dynamic_rails
    # 跳过它，避免每请求「卸载→重建」churn；其生命周期交给
    # _set_user_interaction_enabled 管理。
    _FLASH_RAIL_KEEP: frozenset[str] = frozenset({
        "_runtime_prompt_rail",
        "_response_prompt_rail",
        "_stream_event_rail",
        # 上传图片进主模型：MultimodalImageRail 把引用行物化为像素并写入历史；
        # 漏掉它 flash 只能靠 read_file 现读上传图。
        "_multimodal_image_rail",
        
         # deepresearch_execute 依赖此 rail 绑定执行上下文并桥接原生 HITL。
        "_deepresearch_execution_rail",
        # T1 出口归一（priority=82）：flash 是 relay-claw 默认聊天路径，
        # 不挂载会让工具结果的结构化成败标记在该路径完全失效（CR-2 实跑确认）。
        # 归一在 artifact rail(85)/TaskExecution(85) 之后、stream_event(80) 之前，
        # 与 deep 主链顺序一致；skill_turbo 防重占位经 __ 前缀键跳过。
        "_tool_result_normalize_rail",
        # 过渡期仅保留文件核对及补交，任务与终态由 Flash 自己处理。
        "_turn_finalizer_rail",
        
        # 普通工具导出也需触发产物扩展（水印等），独立于 todo / TaskPlan。
        "_flash_artifact_delivery_rail",
        "_flash_artifact_post_process_rail",
        # Turbo 工具会缓存交付总结；保留发送组件，启用仍由父类 Turbo 开关控制。
        "_skill_turbo_delivery_summary_rail",
        # Turbo routing must remain available when skill retrieval is disabled.
        "_skill_turbo_prompt_rail",
        # 技能执行规范（skill_protocol 段，含「执行 skill 前必须建 todo」）。
        # 父类在 _build_agent_rails 用 mode.startswith("agent") 门控，flash 模式
        # 被挡在外；此处进 keep 并在 _instantiate_rails 显式补装配（不改原生门控）。
        "_skill_protocol_prompt_rail",

        "_task_planning_rail",
        # auto 档动态路由：请求级 enable_routing / 进程级 model_routing.enabled
        # 均开启时，Flash 必须保留该 rail 才能执行分类器并真实 set_llm。
        "_model_routing_rail",
        "_security_rail",
        "_heartbeat_rail",
        "_request_summary_rail",
        "_stalled_access_circuit_rail",
        "_last_iteration_finalize_rail",
        "_subagent_rail",
        "_permission_rail",
        "_context_processor_rail",
        # 上下文溢出兜底：413/ModelArts.81001 input-token-limit 时
        # 由该 rail 设置 force_compact 并在重试前压缩上下文。正常请求不触发。
        "_context_overflow_recovery_rail",
        # 重试耗尽要发 chat.error：SDK 原版 rail 不通知，长任务失败时用户只看到“完成”。
        "_llm_retry_rail",
        # _filesystem_rail: SlimSysOperationRail（flash override），init() 注册
        #   Read/Write/Edit/Glob/Grep/Bash，不注册 powershell/list_files；
        #   丢掉=无文件/shell 能力。
        "_filesystem_rail",
        # _progressive_tool_rail: ProgressiveToolRail, 系统提示词中的渐进式工具引导。
        "_progressive_tool_rail",
        # 技能执行 + 凭证注入：见上方注释，flash 必须能跑已安装技能。
        # _skill_rail 由 flash 钉 ALL 模式，只注册 skill_tool。
        "_skill_rail",
        "_flash_skill_selection_rail",
        "_skill_credential_injection_rail",
        # 受限技能自演进：在线被动演进、主动演进审批/中断、离线休眠训练。
        # SkillCreate / review follow-up 仍不进入 Flash profile。
        "_skill_evolution_rail",
        "_evolution_interrupt_rail",
        "_skill_sleep_rail",
        # _skill_active_state_rail / _skill_authorization_rail: 活跃技能状态与
        #   skill_tool 授权门禁——保持与 normal 对等的技能链（上游 flash 裁掉了
        #   这两个，本仓决策保留）。
        "_skill_active_state_rail",
        "_skill_authorization_rail",
        # Workspace identity files are assembled on the request path.
        "_context_assemble_rail",
        # _memory_rail: FlashMemoryRail（5→1 统一 memory 工具）挂在
        #   动态挂载路径上，进 keep 才不会被 _drop_non_whitelist_dynamic_rails
        #   卸载；闸门是 modes.agent.memory.enabled（flash 记忆档归一 agent）。
        "_memory_rail",
        "_external_memory_rail",
        "_office_ace_user_profile_rail",
        # ask_user：交互请求动态挂载，留白名单避免 churn（见上方注释）。
        "_ask_user_rail",
        # 最后审计器：所有段注入后跑 check_compliance（撞号/重复/未渲染/幽灵工具/静态区 hash）。
        "_flash_prompt_audit_rail",
        # 重复调用守卫：attachment 只提醒不否决（瞬态，不占段号）。
        "_flash_repeat_call_guard_rail",
        # 7xx 技能域常驻重组：把原生全量 skills 段翻牌为 700–730 + 精简清单。
        "_flash_skill_rail",
        # ③ 运行时收口：820 时间事实迁 attachment（静态区 hash 稳定）。
        "_flash_state_rail",
        # ⑥ 水位压力注入：70/85 阶梯提醒，挂 90% 强制层之下（瞬态 attachment）。
        "_flash_pressure_rail",
        # Static prompt text reconciliation: identity/safety/tools/response.
        "_flash_prompt_composer_rail",
        # relay 注入内容去重归并：剥除 request_system_prompt 末尾的
        # [文件输出约束]（220 覆盖）+ [记忆纠正规则]（640/120 覆盖）。
        "_flash_relay_merge_rail",
        # 技能执行规范正文修正：skill_protocol 里旧 todo 工具名 → 统一 todo(action=…)，
        # 消除与 430「todo 纪律」段的两套工具名冲突（不改其它规则、不改 priority）。
        "_flash_skill_protocol_rail",
        # 段序收口：旧段迁号/剥除 + 动态段 1000 带。
        "_flash_section_order_rail",
    })

    # PROTECTED rails are always built even under a keep-whitelist (dropping
    # them would orphan a dependent that reuses an engine they build, leaving
    # it half-built, or break a security invariant).
    #
    # _disabled_tools_rail：react.disabled_tools 黑名单的唯一执行机制。基线
    # (_build_agent_rails) 将其标注为 security boundary 并无条件 append（不进
    # keep/drop 表），CodeAdapter 也显式保留并注释「跨 mode 统一执行黑名单」。
    # flash 必须同样保留——裁掉会让被禁工具 advertise 且可执行（安全回归）。
    _PROFILE_PROTECTED_RAILS = frozenset({
        "_permission_rail",
        "_disabled_tools_rail",
    })

    # 工具卡裁剪名单（_get_tool_cards 覆盖里按名剔除）：wiki 三件套与 acp_chat 属
    # normal 会话的能力面，flash 不注册；stock 技能三卡被剔后由 SlimSkillToolkit
    # 的折叠版 search_skill（独立 id）替换。
    _FLASH_TOOL_CARD_DROP_NAMES: frozenset[str] = frozenset({
        "wiki_ingest",
        "wiki_query",
        "wiki_lint",
        "acp_chat",
        "search_skill",
        "install_skill",
        "uninstall_skill",
    })

    def __init__(
        self,
        workspace_dir: str | None = None,
        agent_id: str | None = None,
        service_id: str | None = None,
    ) -> None:
        super().__init__(workspace_dir=workspace_dir, agent_id=agent_id, service_id=service_id)
        self._flash_startup_preparations = {}
        self._flash_context_rail_lock = asyncio.Lock()
        self._flash_evolution_rail_lock = asyncio.Lock()
        self._flash_context_agent_sysop = None

    @contextmanager
    def _prepare_flash_startup(self, request=None):
        if startup_lifecycle is None:
            yield
            return
        request_id = getattr(request, "request_id", "")
        preparations = getattr(self, "_flash_startup_preparations", None)
        if preparations is None:
            preparations = self._flash_startup_preparations = {}
        with startup_lifecycle.preparing(request_id) as preparation:
            previous = preparations.get(request_id)
            if request_id:
                preparations[request_id] = preparation
            try:
                yield
            finally:
                if request_id:
                    if previous is None:
                        preparations.pop(request_id, None)
                    else:
                        preparations[request_id] = previous

    @staticmethod
    def _build_stream_event_rail() -> FlashStreamEventRail:
        return FlashStreamEventRail()

    def _bind_flash_task_outputs(self, rails=None):
        todo = getattr(self, "_task_planning_rail", None)
        stream = getattr(self, "_stream_event_rail", None)
        if todo is None and stream is None:
            return
        if not isinstance(stream, FlashStreamEventRail) or not isinstance(todo, FlashTodoRail):
            raise RuntimeError("Incomplete Flash task assembly")
        if rails is not None and (rails.count(todo) != 1 or rails.count(stream) != 1):
            raise RuntimeError("Stale Flash task binding")
        todo.bind_task_outputs(stream.publish_tasks, getattr(self, "_flash_artifact_delivery_rail", None))

    def _task_format(self, channel_id):
        return flash_task_format(channel_id, getattr(self, "_config_base_cache", None) or {},
                                 versioned=versioned_todo_output())

    def project_task_history(self, snapshot, token, channel_id):
        rows = execution_rows(snapshot, token)
        if rows is None or (not rows and snapshot.todos):
            return None
        mode = self._task_format(channel_id)
        if not snapshot.versioned and mode == "versioned":
            mode = "task"
        return encode_task_list(task_update(rows, snapshot.plan_id, snapshot.revision), mode)

    async def _cancel_pending_todos(self, session_id):
        # User stop cancels the execution only. Do not attach an empty Todo list to its ACK.
        todo = getattr(self, "_task_planning_rail", None)
        if isinstance(todo, FlashTodoRail) and todo.stop_tasks(session_id):
            stream = getattr(self, "_stream_event_rail", None)
            if isinstance(stream, FlashStreamEventRail):
                stream.stop_request()
        return None

    def _record_file_result(self, payload):
        fields = ("request_id", "delivery_source", "auto_delivered_artifacts", "error_type", "reason")
        self._flash_file_result = {key: payload.get(key) for key in fields if key in payload}

    def _readonly_turn(self, request, failure):
        todo = getattr(self, "_task_planning_rail", None)
        stream = getattr(self, "_stream_event_rail", None)
        if not isinstance(todo, FlashTodoRail) or not isinstance(stream, FlashStreamEventRail):
            return None
        summary = todo.task_summary(request.request_id)
        files = getattr(self, "_flash_file_result", None) or {}
        if files.get("request_id") != request.request_id:
            files = {}
        if summary is None:
            if failure is None or todo.was_stopped(request.request_id):
                return None
            summary = {"unfinished_todo_ids": [], "todo_summary": {
                "total": 0, "completed": 0, "pending": 0, "in_progress": 0, "cancelled": 0,
            }, "todo_verdicts": []}
        if failure is not None or files.get("error_type"):
            error = failure or {}
            code = error.get("error_type") or error.get("code") or error.get("error_code")
            reason = error.get("error") or error.get("message") or error.get("reason")
            summary.update(outcome="failed", error_type=code or files.get("error_type") or "unknown",
                           reason=str(reason or files.get("reason") or "")[:500])
        summary.update(request_id=request.request_id, timestamp=time.time(),
                       delivery_source=files.get("delivery_source", "none"))
        artifacts = files.get("auto_delivered_artifacts")
        if artifacts:
            summary["auto_delivered_artifacts"] = artifacts
        return AgentResponseChunk(request_id=request.request_id, channel_id=request.channel_id,
                                  payload=stream.publish_turn_complete(summary), is_complete=False)

    async def process_message_stream_impl(self, request, inputs):
        with self._prepare_flash_startup(request):
            stream = super().process_message_stream_impl(request, inputs)
            terminal = emitted = False
            self._flash_file_result = None
            todo = getattr(self, "_task_planning_rail", None)
            if isinstance(todo, FlashTodoRail):
                todo.set_streaming(True, request.request_id)
            failure = None
            try:
                async for chunk in stream:
                    payload = chunk.payload if isinstance(chunk.payload, dict) else {}
                    event = payload.get("event_type")
                    if _is_foreign_stream_source(payload):
                        yield chunk
                        continue
                    if event == "turn.complete":
                        emitted = True
                    if event in _TURN_TERMINAL_EVENT_TYPES:
                        terminal = True
                        if event != "chat.final":
                            failure = payload
                    stream_ended = chunk.is_complete and not event
                    needs_summary = terminal and not emitted
                    if stream_ended and needs_summary and getattr(self, "_is_session_scoped_adapter", False):
                        summary = self._readonly_turn(request, failure)
                        if summary is not None:
                            emitted = True
                            yield summary
                    yield chunk
            finally:
                if isinstance(todo, FlashTodoRail):
                    todo.set_streaming(False, request.request_id)
                await stream.aclose()

    async def process_message_impl(self, request, inputs):
        with self._prepare_flash_startup(request):
            return await super().process_message_impl(request, inputs)

    def _bind_subagent_model_resolver(self):
        instance = self._instance
        if instance is not None and startup_lifecycle is not None:
            preparations = getattr(self, "_flash_startup_preparations", None)
            if preparations is None:
                preparations = self._flash_startup_preparations = {}
            startup_lifecycle.bind_instance(instance, preparations)
        return super()._bind_subagent_model_resolver()

    def _build_web_tools(self, agent_id: str, cache: Any | None = None) -> list[Any]:
        """Expose the single ``web_flash`` card only for the Flash profile."""
        from jiuwenswarm.agents.harness.flash.tools.web_flash import (
            build_web_flash_tool,
        )

        return [
            build_web_flash_tool(
                agent_id=agent_id,
                language=self._resolve_runtime_language(),
                cache=cache,
            )
        ]

    def _build_cron_tools(self) -> list[Any]:
        """Expose the single ``cron_flash`` card only for the Flash profile."""
        from jiuwenswarm.agents.harness.flash.tools.cron_flash import (
            build_cron_flash_tool,
        )

        service_id = getattr(self, "_env_service_id", None)
        tenant_agent_id = getattr(self, "_env_agent_id", None)
        backend = self._cron_runtime.get_backend(
            service_id=service_id,
            agent_id=tenant_agent_id,
        )
        if backend is None:
            logger.warning(
                "[JiuwenSwarmFlashAdapter] cron backend is not ready, skip cron_flash"
            )
            return []
        self._cron_runtime.ensure_scheduler_started(
            service_id=service_id,
            agent_id=tenant_agent_id,
        )
        return [
            build_cron_flash_tool(
                backend,
                context=self._runtime_cron_tool_context,
                agent_id=self._tool_owner_id(),
                language=self._resolve_runtime_language(),
            )
        ]

    @staticmethod
    def _cron_tool_names() -> frozenset[str]:
        """Use the Flash profile's merged cron card for lifecycle checks."""
        return frozenset({"cron_flash"})

    @staticmethod
    def _permission_rail_factory():
        """Same build path as Deep; only the rail class differs (projection)."""
        from jiuwenswarm.agents.harness.flash.permissions.flash_permission_rail import (
            FlashPermissionRail,
        )

        return FlashPermissionRail.create

    def _build_permission_rail_for_agent(self, config=None, llm=None, model_name=None):
        rail = super()._build_permission_rail_for_agent(
            config=config, llm=llm, model_name=model_name
        )
        if rail is None and self._resolve_permission_config_for_agent().get("enabled", False):
            raise RuntimeError(
                "Flash permission rail could not be built while permissions are enabled"
            )
        return rail

    def _update_permission_rail(self, config_base, *, session_id=None):
        super()._update_permission_rail(config_base, session_id=session_id)
        if self._permission_rail is None and self._resolve_permission_config_for_agent(
            session_id=session_id
        ).get("enabled", False):
            raise RuntimeError("Flash permission rail could not be enabled during reload")

    async def _get_tool_cards(self, agent_id: str):
        """Build flash tool cards.

        这是 :meth:`JiuWenSwarmDeepAdapter._get_tool_cards` 的逐字副本，两处差异：
        1. web 工具段由父类的 ``build_jiuwen_harness_named_web_tools``（web_search +
           fetch_webpage 多卡）换成 flash 的 ``self._build_web_tools``（单张 web_flash
           卡）。整方法复制而非 super(). 后处理，是为避免父类把 Deep web 卡注册进
           ability_manager 后再移除的 add+remove 噪声，也避免动 interface_deep.py。
        2. 尾部追加 flash 工具面裁剪：按名剔除（wiki/acp 与 stock 技能三卡）并
           换装 SlimSkillToolkit 的折叠版 search_skill（独立 id，不受共享注册
           表先到先得影响）。被剔除的工具已注册进共享注册表对其他 adapter 无害
           （agent 模式本就注册它们），剔除只影响本会话的可见卡面。
           cron_flash 不经本方法（由 ``_ensure_cron_tools_registered`` 按会话
           生命周期注册）。
        """
        tool_cards = []

        for wtool in [wiki_ingest, wiki_query, wiki_lint]:
            registered = self._register_shared_tool(wtool)
            tool_cards.append(registered.card)

        from jiuwenswarm.agents.harness.common.tools.web_search.content_cache import (
            get_agent_cache_registry,
        )

        content_cache = await get_agent_cache_registry().get_cache(agent_id)
        for tool_instance in self._build_web_tools(agent_id=agent_id, cache=content_cache):
            registered = self._register_agent_owned_tool(tool_instance, agent_id)
            tool_cards.append(registered.card)

        self._vision_tools = []
        self._vision_tools_registered = False
        if self._vision_model_config is not None:
            try:
                for tool in create_vision_tools(
                    language=self._resolve_runtime_language(),
                    vision_model_config=self._vision_model_config,
                    agent_id=agent_id,
                    operation=self._sys_operation,
                ):
                    registered = self._register_agent_owned_tool(tool, agent_id)
                    tool_cards.append(registered.card)
                    self._vision_tools.append(registered)
                self._vision_tools_registered = bool(self._vision_tools)
            except Exception as exc:
                self._vision_tools = []
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] vision tools registration failed: %s",
                    exc,
                )

        self._audio_tools = []
        self._audio_tools_registered = False
        try:
            self._audio_tools = []
            for tool in self._iter_runtime_audio_tools(agent_id):
                registered = self._register_agent_owned_tool(tool, agent_id)
                tool_cards.append(registered.card)
                self._audio_tools.append(registered)
            self._audio_tools_registered = bool(self._audio_tools)
        except Exception as exc:
            self._audio_tools = []
            logger.warning(
                "[JiuWenSwarmDeepAdapter] audio tools registration failed: %s",
                exc,
            )

        self._video_tool_registered = False
        if self._video_model_config:
            try:
                registered = self._register_shared_tool(video_understanding)
                tool_cards.append(registered.card)
                self._video_tool_registered = True
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] video tool registration failed: %s",
                    exc,
                )

        # generate_image tool: use dedicated image_gen model config
        self._image_gen_tool_registered = False
        if self._image_gen_model_config:
            try:
                registered = self._register_shared_tool(generate_image)
                tool_cards.append(registered.card)
                self._image_gen_tool_registered = True
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] generate_image tool registration failed: %s",
                    exc,
                )

        # 小艺手机端工具：由 channels.xiaoyi.phone_tools_enabled 控制
        config_base = get_config()
        xiaoyi_phone_tools_enabled = (
            config_base.get("channels", {}).get("xiaoyi", {}).get("phone_tools_enabled", False)
        )
        if xiaoyi_phone_tools_enabled and not self._xiaoyi_phone_tools_registered:
            _xiaoyi_tools = [
                get_user_location,
                create_note,
                search_notes,
                modify_note,
                create_calendar_event,
                search_calendar_event,
                search_contact,
                search_photo_gallery,
                upload_photo,
                search_file,
                upload_file,
                call_phone,
                send_message,
                search_message,
                create_alarm,
                search_alarms,
                modify_alarm,
                delete_alarm,
                query_collection,
                add_collection,
                delete_collection,
                save_media_to_gallery,
                save_file_to_file_manager,
                convert_timestamp_to_utc8_time,
                view_push_result,
                image_reading,
                xiaoyi_gui_agent,
            ]
            try:
                for xt in _xiaoyi_tools:
                    registered = self._register_shared_tool(xt)
                    tool_cards.append(registered.card)
                self._xiaoyi_phone_tools_registered = True
                logger.info(
                    "[JiuWenSwarmDeepAdapter] %d xiaoyi phone tools registered", len(_xiaoyi_tools)
                )
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] xiaoyi phone tools registration failed: %s", exc
                )

        try:
            skill_toolkit = SkillToolkit(
                manager=self._skill_manager,
                service_id=self._service_id,
                agent_id=self._agent_id,
                on_installed_skills_changed=self._on_installed_skills_changed,
            )
            skill_tool_names: list[str] = []
            for tool in skill_toolkit.get_tools():
                registered = self._register_shared_tool(tool)
                tool_cards.append(registered.card)
                skill_tool_names.append(registered.card.name)
            logger.info(
                "[JiuWenSwarmDeepAdapter] SkillToolkit registered: tools=%s",
                skill_tool_names,
            )
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] skill tools registration failed: %s", exc)

        if is_skill_retrieval_enabled():
            try:
                self._skill_retrieval_tools = self._create_skill_retrieval_tools()
                skill_retrieval_tool_names: list[str] = []
                for tool in self._skill_retrieval_tools:
                    registered = self._register_shared_tool(tool)
                    tool_cards.append(registered.card)
                    skill_retrieval_tool_names.append(registered.card.name)
                self._skill_retrieval_tools_registered = bool(self._skill_retrieval_tools)
                logger.info(
                    "[JiuWenSwarmDeepAdapter] SkillRetrievalToolkit registered: tools=%s",
                    skill_retrieval_tool_names,
                )
            except Exception as exc:
                self._skill_retrieval_tools = []
                self._skill_retrieval_tools_registered = False
                logger.warning("[JiuWenSwarmDeepAdapter] skill retrieval tools registration failed: %s", exc)
        else:
            self._skill_retrieval_tools = []
            self._skill_retrieval_tools_registered = False
            logger.info("[JiuWenSwarmDeepAdapter] SkillRetrievalToolkit skipped: disabled")

        try:
            symphony_toolkit = SymphonyToolkit()
            symphony_tool_names: list[str] = []
            symphony_tools = symphony_toolkit.get_tools(config_base)
            for tool in symphony_tools:
                registered = self._register_shared_tool(tool)
                tool_cards.append(registered.card)
                symphony_tool_names.append(registered.card.name)
            self._symphony_tools = list(symphony_tools)
            self._symphony_tools_registered = bool(symphony_tools)
            logger.info(
                "[JiuWenSwarmDeepAdapter] SymphonyToolkit registered: tools=%s",
                symphony_tool_names,
            )
        except Exception as exc:
            self._symphony_tools = []
            self._symphony_tools_registered = False
            logger.warning(
                "[JiuWenSwarmDeepAdapter] orchestration tools registration failed: %s",
                exc,
            )

        # acp_chat: forward prompts to external stdio ACP agents (see acp_agents in config.yaml)
        try:
            acp_cfg = get_config().get("acp_agents")
            if isinstance(acp_cfg, dict) and acp_cfg:
                registered = self._register_shared_tool(acp_chat)
                tool_cards.append(registered.card)
                logger.info("[JiuWenSwarmDeepAdapter] acp_chat tool registered")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] acp_chat registration failed: %s", exc)

        self._register_deepresearch_tool_cards(tool_cards)

        # 动态加载环境变量配置的非侵入式工具扩展（AGENT_EXTRA_TOOLS，仅企业版）
        self._append_extra_tool_cards(tool_cards)

        # flash 工具面裁剪（见方法 docstring 差异 2）：按名剔除 + slim 换装。
        drop_names = self._FLASH_TOOL_CARD_DROP_NAMES
        tool_cards = [
            card
            for card in tool_cards
            if str(getattr(card, "name", "") or "") not in drop_names
        ]
        try:
            slim_toolkit = SlimSkillToolkit(
                manager=self._skill_manager,
                service_id=self._service_id,
                agent_id=self._agent_id,
                on_installed_skills_changed=self._on_installed_skills_changed,
            )
            slim_names: list[str] = []
            for tool in slim_toolkit.get_tools():
                registered = self._register_shared_tool(tool)
                tool_cards.append(registered.card)
                slim_names.append(registered.card.name)
            logger.info(
                "[JiuwenSwarmFlashAdapter] SlimSkillToolkit registered: tools=%s",
                slim_names,
            )
        except Exception as exc:
            logger.warning(
                "[JiuwenSwarmFlashAdapter] slim skill tools registration failed: %s",
                exc,
            )

        return tool_cards

    def _ensure_cron_tools_registered(self, session_id: str | None) -> None:
        """Register this agent's cron tools once, rebuilding only when they change.

        这是 :meth:`JiuWenSwarmDeepAdapter._ensure_cron_tools_registered` 的逐字
        副本，唯一差异：cron 卡名集合由父类的 ``_CRON_TOOL_NAMES`` 换成 flash 的
        ``self._cron_tool_names()``（返回 ``{"cron_flash"}``），与 flash 的
        ``cron_flash`` 单卡生命周期对齐。整方法复制而非 super(). 后处理，是因为
        父类方法用 ``_CRON_TOOL_NAMES`` 操作 Deep 的 cron 卡，flash 必须用
        ``cron_flash`` 名集合才能正确注册/移除/指纹缓存自己的 cron_flash 卡——
        super(). 走的是 Deep 名集合，后处理无法干净纠正。
        """
        if session_id is not None and session_id.startswith(("heartbeat", "cron", "diagnosis")):
            return
        if os.getenv("JIUWENCLAW_DISABLE_CRON_TOOLS") == "1":
            for existing in list(self._instance.ability_manager.list() or []):
                if getattr(existing, "name", "") in self._cron_tool_names():
                    self._instance.ability_manager.remove(existing.name)
            self._cron_tools_registered_language = None
            logger.info(
                "[JiuWenSwarmDeepAdapter] skip cron tool registration: disabled by env"
            )
            return
        language = self._resolve_runtime_language()
        registered_names = {
            getattr(existing, "name", "")
            for existing in (self._instance.ability_manager.list() or [])
        }
        # The language fingerprint alone is not enough: rebuilding the agent (a
        # skill or plugin install re-runs ``create_instance``) hands this adapter
        # a fresh, empty AbilityManager while the fingerprint still reads as
        # registered, which would silently drop the cron tools for good.
        if self._cron_tools_registered_language == language and (registered_names & self._cron_tool_names()):
            return
        try:
            cron_tools = self._build_cron_tools()
            if not cron_tools:
                return
            for existing in list(self._instance.ability_manager.list() or []):
                if getattr(existing, "name", "") in self._cron_tool_names():
                    self._instance.ability_manager.remove(existing.name)
            for cron_tool in cron_tools:
                self._register_agent_owned_tool(cron_tool, self._tool_owner_id())
                self._instance.ability_manager.add(cron_tool.card)
            self._cron_tools_registered_language = language
            logger.info(
                "[JiuWenSwarmDeepAdapter] %d cron tools registered: language=%s",
                len(cron_tools),
                language,
            )
        except Exception as exc:
            logger.error("[JiuWenSwarmDeepAdapter] 定时工具注册失败: %s", exc)

    def _build_progressive_tool_rail(self, config: dict[str, Any]) -> Any:
        """Keep merged Flash tools and enabled Turbo visible to the model."""
        flash_config = copy.deepcopy(config) if isinstance(config, dict) else {}
        lazy_config = flash_config.setdefault("tool_lazy_load", {})
        if not isinstance(lazy_config, dict):
            lazy_config = {}
            flash_config["tool_lazy_load"] = lazy_config
        configured = lazy_config.get("eager_tools", _DEFAULT_PROGRESSIVE_EAGER_TOOLS)
        eager_tools = list(configured) if isinstance(configured, list) else list(
            _DEFAULT_PROGRESSIVE_EAGER_TOOLS
        )
        replaced_tool_names = {"web_search", "fetch_webpage", "web_image_search"} | set(
            _CRON_TOOL_NAMES
        )
        retained_tools = []
        for name in eager_tools:
            if name in replaced_tool_names:
                continue
            retained_tools.append(name)
        eager_tools = retained_tools
        for name in ("web_flash", "cron_flash"):
            if name not in eager_tools:
                eager_tools.append(name)
        eager_tools = [name for name in eager_tools if name != _FLASH_TURBO_TOOL_NAME]
        if self._flash_turbo_enabled(flash_config):
            eager_tools.append(_FLASH_TURBO_TOOL_NAME)
        lazy_config["eager_tools"] = eager_tools
        return super()._build_progressive_tool_rail(flash_config)

    # ── 宿主方法覆盖 ──────────────────────────────────────────────

    async def create_instance(
        self,
        config: dict[str, Any] | None = None,
        *,
        mode: str = "agent",
        sub_mode: str = None,
        config_base: dict[str, Any] | None = None,
    ) -> None:
        """初始化 DeepAgent 实例（flash 模式）.

        准备 checkpoint 时合并模板默认值和 Flash 的 react/evolution 覆盖。
        父类绑定请求环境后会再 resolve
        一次 config_base（``fill_template_defaults`` 幂等补缺，flash 的显式 react 值
        不被覆盖），且后续 coalesce / merge_memory / merge_enterprise_models 各只动
        自己的字段，故 flash 的 ``enable_task_loop=false`` 等配置一路传到
        ``_resolve_enable_task_loop`` 与 ``_build_agent_rails``。
        """
        request = config.get("request") if isinstance(config, dict) else None
        with self._prepare_flash_startup(request):
            await super().create_instance(
                config=config, mode=mode, sub_mode=sub_mode, config_base=config_base
            )

    async def _prepare_instance_config_and_checkpoint(
        self, config_base: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if self._checkpointer is not None:
            # Session children normally inherit the tenant handle from the parent.
            resolved = self._resolve_flash_instance_config(config_base)
            await self.set_checkpoint()
            return resolved

        checkpoint = asyncio.create_task(self.set_checkpoint())
        try:
            # to_thread copies the tenant context and lets database round trips
            # progress while the local template is read and parsed.
            resolved = await asyncio.to_thread(self._resolve_flash_instance_config, config_base)
            await checkpoint
            return resolved
        except BaseException:
            checkpoint.cancel()
            await asyncio.gather(checkpoint, return_exceptions=True)
            raise

    def _resolve_flash_instance_config(
        self, config_base: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        return self._apply_flash_react_override(_resolve_instance_config_base(config_base))

    async def _apply_reload_config_snapshot(
        self,
        config_base: dict[str, Any] | None,
        env_overrides: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Reload 后重合 flash react 覆盖，防止热重载把 task_loop 翻回 true.

        父类 ``_apply_reload_config_snapshot`` 把 ``_config_base_cache`` /
        ``_config_cache`` 重置成全局 react；这里在 super 返回后再合一次 flash 覆盖，
        并重置这两个 cache，使后续 model / configure 路径读到 flash 配置。等价于
        旧 per-session 方案里 reload 的 profile 重合，但通过覆盖方法实现，父类无需
        预埋 hook。
        """
        config_base = await super()._apply_reload_config_snapshot(config_base, env_overrides)
        config_base = self._apply_flash_react_override(config_base)
        self._config_base_cache = config_base.copy()
        self._config_cache = config_base.get("react", {}).copy()
        return config_base

    def _instantiate_rails(
        self,
        rail_infos: list["_RailBuildInfo"],
        config_base: dict[str, Any],
    ) -> list[Any]:
        """按 flash 白名单过滤后再实例化 rails.

        父类 ``_build_agent_rails`` 末尾调用本方法；先按 ``_FLASH_RAIL_KEEP`` 白名单
        裁剪 rail_infos，补充独立产物后处理，再委托父类逐个构建并挂载 standing rails。
        """
        rail_infos = self._filter_rail_infos_by_keep(rail_infos)
        if any(info.attr_name == "_flash_artifact_delivery_rail" for info in rail_infos):
            # Never combine the migration path with a real delivery owner.
            transitional = {"_turn_finalizer_rail", "_flash_artifact_post_process_rail"}
            rail_infos = [info for info in rail_infos if info.attr_name not in transitional]
        else:
            rail_infos.append(_RailBuildInfo(
                "_flash_artifact_post_process_rail",
                self._build_flash_artifact_post_process_rail,
            ))
        rail_infos.append(_RailBuildInfo(
            "_flash_prompt_audit_rail",
            self._build_flash_prompt_audit_rail,
        ))
        rail_infos.append(_RailBuildInfo(
            "_flash_prompt_composer_rail",
            self._build_flash_prompt_composer_rail,
        ))
        rail_infos.append(_RailBuildInfo(
            "_flash_repeat_call_guard_rail",
            self._build_flash_repeat_call_guard_rail,
        ))
        rail_infos.append(_RailBuildInfo(
            "_flash_skill_rail",
            self._build_flash_skill_rail,
        ))
        rail_infos.append(_RailBuildInfo(
            "_flash_state_rail",
            self._build_flash_state_rail,
        ))
        rail_infos.append(_RailBuildInfo(
            "_flash_pressure_rail",
            self._build_flash_pressure_rail,
        ))
        rail_infos.append(_RailBuildInfo(
            "_flash_relay_merge_rail",
            self._build_flash_relay_merge_rail,
        ))
        rail_infos.append(_RailBuildInfo(
            "_flash_section_order_rail",
            self._build_flash_section_order_rail,
        ))
        rail_infos.append(_RailBuildInfo(
            "_flash_skill_protocol_rail",
            self._build_flash_skill_protocol_rail,
        ))
        # 父类 _build_agent_rails 对 skill_protocol 用 mode.startswith("agent") 门控，
        # flash 模式拿不到；这里显式补装配技能执行规范（不改原生门控）。
        # 两个 rail 均常开、无开关、保持同步装配：上方 FlashSkillProtocolRail 负责把
        # 原生段里的旧 todo 工具名改成 todo(action=…)，本原生 skill_protocol_prompt_rail
        # 负责注入该段正文。只装原生段会重新带出 Deep 旧工具名（todo_create/todo_modify），
        # 与 430「todo 纪律」段的两套工具名冲突会复现。
        rail_infos.append(_RailBuildInfo(
            "_skill_protocol_prompt_rail",
            _build_skill_protocol_prompt_rail,
        ))
        rails = super()._instantiate_rails(rail_infos, config_base)
        if any(info.attr_name == "_flash_artifact_delivery_rail" for info in rail_infos):
            delivery = getattr(self, "_flash_artifact_delivery_rail", None)
            if (delivery not in rails or not callable(getattr(delivery, "has_candidates", None))
                    or not callable(getattr(delivery, "pending_delivery", None))):
                raise RuntimeError("Flash delivery queries are not bound")
        self._bind_flash_task_outputs(rails)
        selection = self._build_flash_skill_selection_rail(config_base)
        if selection is not None:
            rails.extend((selection.load_rail, selection))
        return rails

    @staticmethod
    def _build_flash_artifact_post_process_rail():
        """复用独立产物后处理组件；Flash 不注入 Code 署名或任务生命周期。"""
        from jiuwenswarm.agents.harness.code.rails.coding_artifact_post_process_rail import (
            CodingArtifactPostProcessRail,
        )

        return CodingArtifactPostProcessRail(coauthor_header_enabled=False)

    def _build_turn_finalizer_rail(self) -> TurnFinalizerRail:
        """Legacy compatibility loader only. The mounted transition never reads or writes Todo."""
        async def _load_todo_rows(ctx: Any) -> list[Any] | None:
            todo_rail = getattr(self, "_task_planning_rail", None)
            session = getattr(ctx, "session", None)
            list_engine = getattr(todo_rail, "engines", {}).get("list") if todo_rail else None
            if list_engine is None or session is None:
                return None
            try:
                return await list_engine.load_todos(session.get_session_id())
            except Exception as exc:  # noqa: BLE001
                # 会话还没有待办文件等于空表：新会话的首个回合同样要发终态帧，
                # 只有真正的读盘失败才返回 None（不编造判定）。
                if "not found" in str(exc).lower():
                    return []
                raise

        return _FlashFileTransitionRail(TurnTodoLoader(load=_load_todo_rows), self._record_file_result)

    def _flash_config(self, key: str, default: Any = None) -> Any:
        """双读 flash.* 优先、react.* 兜底。

        flash 专属开关读 ``flash.<key>``（新命名空间），缺省回退 ``react.<key>``
        （旧命名空间），迁移期两者并存。仅用于 :data:`_FLASH_OWNED_CONFIG_KEYS` 内的
        键；与 Deep 共享的 react.* 键（disabled_tools / skill_turbo 等）不走本方法。
        """
        base = getattr(self, "_config_base_cache", None)
        flash_section = base.get("flash") if isinstance(base, dict) else None
        if isinstance(flash_section, dict) and key in flash_section:
            return flash_section[key]
        cache = getattr(self, "_config_cache", None)
        if isinstance(cache, dict):
            return cache.get(key, default)
        return default

    @staticmethod
    def _rail_enabled(config: Any) -> bool:
        if not isinstance(config, dict):
            return True
        return bool(config.get("enabled", True))

    def _build_flash_prompt_audit_rail(self) -> Any | None:
        """最后审计器：运行期只告警，fail_closed 由 flash.audit.fail_closed 控制（默认关）。

        fail_closed 经 provider 每轮现读，热重载后下一轮即生效（评审 #6）；
        配置指纹 provider 用于在合法配置变更后重置静态 hash 基线（评审 #2）。
        """
        try:
            from jiuwenswarm.agents.harness.flash.rails.flash_prompt_audit_rail import (
                FlashPromptAuditRail,
            )

            return FlashPromptAuditRail(
                fail_closed_provider=self._read_audit_fail_closed,
                config_fingerprint_provider=self._read_prompt_config_fingerprint,
            )
        except Exception as exc:
            logger.warning("[FlashAdapter] FlashPromptAuditRail create failed: %s", exc, exc_info=True)
            return None

    def _read_audit_fail_closed(self) -> bool:
        """每轮现读 fail_closed（热重载同步，评审 #6）。"""
        audit_config = self._flash_config("audit", {})
        return bool(audit_config.get("fail_closed", False)) if isinstance(audit_config, dict) else False

    def _read_prompt_config_fingerprint(self) -> str:
        """提示词配置指纹（评审 #2）：覆盖影响静态区正文的 flash 开关。

        指纹变化 = 已生效的合法配置变更，audit 据此重置静态 hash 基线；verify_only /
        fail_closed 不影响提示词正文，不纳入。语言由 audit rail 拼入指纹（热重载改语言同触发）。
        """
        composer = self._read_composer_config()
        section_order = self._flash_config("section_order", {})
        try:
            disabled_tools = sorted(
                resolve_string_or_list_config((self._config_cache or {}).get("disabled_tools"))
            )
        except Exception as exc:
            logger.warning(
                "[FlashAdapter] ignore malformed disabled_tools for prompt fingerprint: %s", exc
            )
            disabled_tools = []
        payload = {
            "persona_enabled": composer.get("persona_enabled"),
            "safety_enabled": composer.get("safety_enabled"),
            "tool_guide_enabled": composer.get("tool_guide_enabled"),
            "response_enabled": composer.get("response_enabled"),
            "takeover_domains": sorted(composer.get("takeover_domains") or ()),
            "section_order_enabled": (
                bool(section_order.get("enabled", True))
                if isinstance(section_order, dict) else True
            ),
            # 禁用 todo/task_tool/skill_acceleration_exec 会撤下对应 system 段
            # （430/440/skill_turbo_guide），改静态 hash；把 disabled_tools 纳入指纹，
            # 让这类合法配置变更触发基线重设，而不是被判成静态漂移。
            "disabled_tools": disabled_tools,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()

    def _read_disabled_tools(self) -> list[str]:
        """每轮现读 react.disabled_tools（供各 rail 判断 todo 是否被禁，评审 #2）。"""
        try:
            return resolve_string_or_list_config(
                (self._config_cache or {}).get("disabled_tools")
            )
        except Exception as exc:
            logger.warning("[FlashAdapter] ignore malformed disabled_tools: %s", exc)
            return []

    def _read_fallback_skills(self) -> list[tuple[str, str]]:
        """实际已加载且允许执行的技能清单，供 manifest 缺失时兜底（评审 #3）。"""
        skill_rail = self._skill_rail
        if skill_rail is None:
            return []
        try:
            metas = skill_rail.skills_meta
        except Exception as exc:
            logger.warning("[FlashAdapter] skills_meta read failed: %s", exc)
            return []
        disabled: set[str] = set()
        try:
            if self._skill_manager is not None:
                disabled = set(self._skill_manager.list_execution_disabled_skills())
        except Exception as exc:
            logger.debug("[FlashAdapter] list_execution_disabled_skills failed: %s", exc)
        out: list[tuple[str, str]] = []
        for meta in (metas or []):
            name = getattr(meta, "name", None)
            if not name or str(name) in disabled:
                continue
            desc = getattr(meta, "description", None)
            out.append((str(name), str(desc or "")))
        return out

    def _build_flash_prompt_composer_rail(self) -> Any | None:
        """Build the single static text-composition entry for Flash.

        ``flash.composer.takeover_domains``（列表或逗号分隔串）指定走声明式接管的域；
        缺省接管 safety/response（已证明与 rail 路径字节等价），显式空列表可全部关闭。
        ``flash.composer.verify_only`` 开启漂移校验（仅告警不裁决）。
        双读：``flash.composer.*`` 优先，``react.composer.*`` 兜底（见 ``_flash_config``）。

        各域 enabled / takeover_domains / verify_only 经 provider 每轮现读，热重载后
        下一轮即生效（评审 #6）。
        """
        try:
            from jiuwenswarm.agents.harness.flash.prompt.composer import (
                FlashPromptComposerRail,
            )

            return FlashPromptComposerRail(config_provider=self._read_composer_config)
        except Exception as exc:
            # Composer 是 Flash 静态提示词的唯一入口：构建失败会让 persona/safety/
            # tools/response 四域重组整段静默丢失，影响面远大于单个瞬态 rail，故提级 error。
            logger.error(
                "[FlashAdapter] FlashPromptComposerRail create failed: %s",
                exc,
                exc_info=True,
            )
            return None

    def _read_composer_config(self) -> dict[str, Any]:
        """每轮现读 composer 各域配置（热重载同步，评审 #6）。"""
        persona = self._flash_config("persona", {})
        safety = self._flash_config("safety", {})
        tool_guide = self._flash_config("tool_guide", {})
        response = self._flash_config("response", {})
        composer_config = self._flash_config("composer", {})
        composer_config = composer_config if isinstance(composer_config, dict) else {}
        from jiuwenswarm.agents.harness.flash.prompt.composer import (
            TAKEOVERABLE_DOMAINS,
            coerce_takeover_domains,
        )

        raw_takeover = composer_config.get("takeover_domains")
        if raw_takeover is None:
            takeover_domains = frozenset(TAKEOVERABLE_DOMAINS)
        else:
            takeover_domains = coerce_takeover_domains(
                frozenset(resolve_string_or_list_config(raw_takeover))
            )
        return {
            "persona_enabled": self._rail_enabled(persona),
            "safety_enabled": self._rail_enabled(safety),
            "tool_guide_enabled": self._rail_enabled(tool_guide),
            "response_enabled": self._rail_enabled(response),
            "verify_only": bool(composer_config.get("verify_only", False)),
            "takeover_domains": takeover_domains,
        }

    def _build_flash_skill_protocol_rail(self) -> Any | None:
        """技能执行规范正文修正：旧 todo 工具名 → 统一 todo(action=…)（常开，不可关）。

        此修正 rail 必须常开：单独关闭会让原生 skill_protocol 段（及 FlashSkillRail
        输出的 730 执行规范）重新带上 Deep 的旧工具名，与 430「todo 纪律」段的两套
        工具名冲突重新出现，故不读配置、不暴露开关。
        """
        try:
            from jiuwenswarm.agents.harness.flash.rails.flash_skill_protocol_rail import (
                FlashSkillProtocolRail,
            )

            return FlashSkillProtocolRail(
                disabled_tools_provider=self._read_disabled_tools,
            )
        except Exception as exc:
            logger.warning("[FlashAdapter] FlashSkillProtocolRail create failed: %s", exc, exc_info=True)
            return None

    def _build_flash_repeat_call_guard_rail(self) -> Any | None:
        """重复调用守卫：attachment 只提醒不否决（flash.repeat_call_guard，每轮现读）。"""
        try:
            from jiuwenswarm.agents.harness.flash.rails.flash_repeat_call_guard_rail import (
                FlashRepeatCallGuardRail,
            )

            return FlashRepeatCallGuardRail(
                config_provider=lambda: self._flash_config("repeat_call_guard", {}),
            )
        except Exception as exc:
            logger.warning("[FlashAdapter] FlashRepeatCallGuardRail create failed: %s", exc, exc_info=True)
            return None

    def _build_flash_skill_rail(self) -> Any | None:
        """7xx 技能域常驻重组：manifest 启用集精简清单翻牌（flash.skill_catalog，enabled 每轮现读）。"""
        try:
            catalog_config = self._flash_config("skill_catalog", {})
            if not isinstance(catalog_config, dict):
                catalog_config = {}
            kwargs: dict[str, Any] = {}
            manifest_path = catalog_config.get("manifest_path")
            if isinstance(manifest_path, str) and manifest_path.strip():
                kwargs["manifest_path"] = manifest_path
            max_len = catalog_config.get("catalog_description_max_length")
            if isinstance(max_len, int) and max_len >= 1:
                kwargs["catalog_description_max_length"] = max_len
            max_entries = catalog_config.get("catalog_max_entries")
            if isinstance(max_entries, int) and max_entries >= 1:
                kwargs["catalog_max_entries"] = max_entries
            try:
                kwargs["skills_dirs"] = list(self._resolve_skill_dirs())
            except Exception:
                kwargs["skills_dirs"] = []
            from jiuwenswarm.agents.harness.flash.rails.flash_skill_rail import (
                FlashSkillRail,
            )

            return FlashSkillRail(
                config_provider=lambda: self._flash_config("skill_catalog", {}),
                fallback_skills_provider=self._read_fallback_skills,
                disabled_tools_provider=self._read_disabled_tools,
                **kwargs,
            )
        except Exception as exc:
            logger.warning("[FlashAdapter] FlashSkillRail create failed: %s", exc, exc_info=True)
            return None

    def _build_flash_state_rail(self) -> Any | None:
        """③ 运行时收口：820 时间事实迁 attachment（flash.state，每轮现读）。"""
        try:
            from jiuwenswarm.agents.harness.flash.rails.flash_state_rail import (
                FlashStateRail,
            )

            return FlashStateRail(config_provider=lambda: self._flash_config("state", {}))
        except Exception as exc:
            logger.warning("[FlashAdapter] FlashStateRail create failed: %s", exc, exc_info=True)
            return None

    def _build_flash_pressure_rail(self) -> Any | None:
        """⑥ 水位压力注入：70/85 阶梯提醒（flash.pressure，每轮现读）。"""
        try:
            from jiuwenswarm.agents.harness.flash.rails.flash_pressure_rail import (
                FlashPressureRail,
            )

            return FlashPressureRail(config_provider=lambda: self._flash_config("pressure", {}))
        except Exception as exc:
            logger.warning("[FlashAdapter] FlashPressureRail create failed: %s", exc, exc_info=True)
            return None

    def _build_flash_relay_merge_rail(self) -> Any | None:
        """relay 注入去重归并：剥 [文件输出约束]（flash.relay_merge，每轮现读）。"""
        try:
            from jiuwenswarm.agents.harness.flash.rails.flash_relay_merge_rail import (
                FlashRelayMergeRail,
            )

            return FlashRelayMergeRail(config_provider=lambda: self._flash_config("relay_merge", {}))
        except Exception as exc:
            logger.warning("[FlashAdapter] FlashRelayMergeRail create failed: %s", exc, exc_info=True)
            return None

    def _build_flash_section_order_rail(self) -> Any | None:
        """段序收口：旧段迁号/剥除 + 动态段 1000 带（flash.section_order，每轮现读）。"""
        try:
            from jiuwenswarm.agents.harness.flash.rails.flash_section_order_rail import (
                FlashSectionOrderRail,
            )

            return FlashSectionOrderRail(config_provider=lambda: self._flash_config("section_order", {}))
        except Exception as exc:
            logger.warning("[FlashAdapter] FlashSectionOrderRail create failed: %s", exc, exc_info=True)
            return None

    def _build_skill_turbo_prompt_rail(self) -> Any | None:
        """Use Flash guidance independently of the optional skill retriever."""
        try:
            turbo_config = self._config_cache.get("skill_turbo", {})
            if not isinstance(turbo_config, dict) or not turbo_config.get("enabled", False):
                return None
            disabled_tools = resolve_string_or_list_config(self._config_cache.get("disabled_tools"))
            from jiuwenswarm.agents.harness.flash.rails.flash_turbo_prompt_rail import (
                FlashTurboPromptRail,
            )

            # Keep a disabled rail so it can remove a stale guide, as the parent does.
            return FlashTurboPromptRail(
                acceleration_disabled=_FLASH_TURBO_TOOL_NAME in disabled_tools,
                config=self._config_cache.get("skill_turbo", {}),
            )
        except Exception as exc:
            logger.warning("[FlashAdapter] FlashTurboPromptRail create failed: %s", exc, exc_info=True)
            return None

    def _build_skill_turbo_delivery_summary_rail(self) -> Any | None:
        """仅在 Turbo 开启时装配 Flash 专用的总结与收尾组件。"""
        try:
            config_base = get_config()
            react_config = config_base.get("react", {}) if isinstance(config_base, dict) else {}
            turbo_config = react_config.get("skill_turbo", {}) if isinstance(react_config, dict) else {}
            if not isinstance(turbo_config, dict) or not turbo_config.get("enabled", False):
                return None

            from jiuwenswarm.agents.harness.flash.rails.flash_delivery_summary_rail import (
                FlashDeliverySummaryRail,
            )

            return FlashDeliverySummaryRail()
        except Exception:
            logger.warning("[FlashAdapter] 创建 Turbo 总结组件失败", exc_info=True)
            return None

    def _build_flash_skill_selection_rail(self, config_base: dict[str, Any]):
        """Optional Flash-only extension; removing its package restores native skills."""
        try:
            from jiuwenswarm.agents.harness.flash.skill_selection import build_rail

            rail = getattr(self, "_flash_skill_selection_rail", None)
            if rail is None:
                rail = build_rail(
                    config_provider=lambda: self._config_base_cache or config_base,
                    skill_rail_provider=lambda: self._skill_rail,
                )
                self._flash_skill_selection_rail = rail
            return rail
        except ImportError:
            logger.info("[FlashSkillSelection] optional module unavailable; native skills retained")
        except Exception:
            logger.warning("[FlashSkillSelection] optional module failed; native skills retained", exc_info=True)
        return None

    def _get_current_agent_rails(self, config, config_base):
        rails, removed = super()._get_current_agent_rails(config, config_base)
        # The SDK retains callbacks when reconfiguring with the same rail
        # instance, so requeueing it would register its callbacks again.
        context_rail = getattr(self, "_context_assemble_rail", None)
        if context_rail is not None:
            rails = [rail for rail in rails if rail is not context_rail]
        # FlashTodoRail 实例在 reload 时保留，而 DisabledToolsRail 已按最新
        # react.disabled_tools 重建——须重灌 todo rail 的 disabled_tools 快照，
        # 否则 todo 被禁后仍会注入 430 todo 纪律段（提示词要求调 todo、工具面没有）。
        self._sync_flash_todo_disabled_tools()
        if isinstance(getattr(self, "_stream_event_rail", None), FlashStreamEventRail):
            self._bind_flash_task_outputs()
        old = getattr(self, "_flash_skill_selection_rail", None)
        selection = self._build_flash_skill_selection_rail(config_base)
        if selection is not None:
            # Existing rails read the latest config/native rail through providers.
            # Passing the same instances to configure() registers their callbacks
            # again in the SDK, so only newly created rails belong in this list.
            if selection is not old:
                rails.extend((selection.load_rail, selection))
        elif old is not None:
            removed.extend((old.load_rail, old))
            self._flash_skill_selection_rail = None
        return rails, removed

    def _sync_flash_todo_disabled_tools(self) -> None:
        """reload 后把最新 disabled_tools 重灌给 FlashTodoRail（实例保留，避免旧值）。"""
        todo_rail = getattr(self, "_task_planning_rail", None)
        update = getattr(todo_rail, "update_disabled_tools", None)
        if not callable(update):
            return
        live_disabled = getattr(self._disabled_tools_rail, "_disabled_tools", None)
        try:
            update(list(live_disabled or ()))
        except Exception as exc:
            logger.warning(
                "[JiuwenSwarmFlashAdapter] FlashTodoRail update_disabled_tools failed: %s",
                exc,
            )

    async def _update_rails_for_mode(self, mode: str) -> None:
        """flash 的 rail 生命周期：闭合白名单，不动态注册全量 rail.

        父类 ``_update_rails_for_mode``（interface_deep.py:9990，每请求由
        :10595 调用）调 ``_update_agent_rails()`` 动态注册 ``_context_assemble_rail`` /
        ``_memory_rail`` / ``_external_memory_rail`` 等 rail——这些大多不在 flash 白名单
        内，却会绕过 ``_instantiate_rails`` 的冷启动裁剪被挂上，使白名单形同虚设。

        flash 覆盖此方法：**不调** ``_update_agent_rails()``，仅装配身份上下文和记忆，
        并卸载白名单外的动态 rail——
        1. 记 ``_last_mode``（父类首行本就做）；
        2. 身份上下文及记忆 rail：flash 用 FlashMemoryRail（5→1 统一工具 +
           巨石记忆段），走动态挂载路径，这里按归一后的 agent 档调
           ``_handle_memory_rail_by_config``（闸门 ``modes.agent.memory.enabled``，未开启则卸载）；
           ``_memory_rail`` 在 keep 白名单内，不会被后续卸载步骤误删。外接记忆与云画像沿用父类的
           engine/provider 配置入口，独立于内置 memory 的模式开关。
        3. 受限自演进 reconcile：只挂载/卸载 ``SkillEvolutionRail``、
           ``EvolutionInterruptRail`` 和 ``SkillSleepRail``，不进入父类全量
           ``_update_agent_rails()``；
        4. 卸载白名单（``_FLASH_RAIL_KEEP`` ∪ ``_PROFILE_PROTECTED_RAILS``）外的、
           可能被父类/旧 reload 残留注册的动态 rail。

        白名单内的 rail（task_planning / context_processor / skill 等）冷启动已由
        ``_instantiate_rails`` 挂好，这里不重复注册。

        关于 ``_ask_user_rail``：它在白名单内，故本方法的卸载步骤**跳过** it——其
        生命周期交由紧随本方法之后调用的 ``_set_user_interaction_enabled``（interface_deep.py:
        10599）按 ``supports_user_interaction`` 管理：交互请求挂载、非交互请求卸载。
        把它留在白名单正是为了避免每请求「本方法卸载→_set_user_interaction_enabled
        重建」的 churn（参见 PR6431 review #4 修正）。
        """
        self._last_mode = mode
        await self._ensure_flash_context_rail()
        await self._handle_memory_rail_by_config("agent")
        await self._handle_external_memory_rail_by_config()
        await self._handle_office_ace_user_profile_rail_by_config()
        await self._reconcile_flash_evolution_rails()
        await self._drop_non_whitelist_dynamic_rails()
        self._refresh_rail_observability_snapshot()

    async def _reconcile_flash_evolution_rails(self) -> None:
        """Reconcile only the restricted skill-evolution rails for Flash.

        Online evolution is Flash-only and opt-in through
        ``flash.evolution.enabled``. SkillSleep is independently gated by
        ``flash.evolution.skill_sleep.enabled`` and defaults to the same
        resident-rail contract as DeepAdapter; whether it trains is still
        decided by the per-skill ``selfEvolution`` setting. A dedicated lock
        serializes registration, unregistration, and reconciliation across
        concurrent requests and reloads. The register→await→cache sequence has
        suspend points, so sharing the context-rail lock would mix two
        unrelated failure domains and permit interleaved half-mounted state.

        Registration is best-effort: both rails are auxiliary to answering the
        user, so a rail that cannot be mounted is skipped for this turn instead
        of aborting it.
        """
        async with self._flash_evolution_rail_lock:
            full_config = self._config_base_cache
            if _flash_evolution_enabled(full_config):
                await self._ensure_active_evolution_rails_registered_best_effort()
            elif (
                self._skill_evolution_rail is not None
                or self._evolution_interrupt_rail is not None
            ):
                try:
                    await self._unconfigure_active_evolution_rails()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuWenSwarmFlashAdapter] active evolution rail unconfigure failed: %s",
                        exc,
                    )

            if _flash_skill_sleep_enabled(full_config):
                try:
                    await self._reconcile_skill_sleep_rail()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuwenSwarmFlashAdapter] SkillSleepRail reconcile failed: %s",
                        exc,
                    )
            elif self._skill_sleep_rail is not None:
                try:
                    await self._unconfigure_skill_sleep_rail()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuwenSwarmFlashAdapter] SkillSleepRail unconfigure failed: %s",
                        exc,
                    )

    async def _reconcile_evolution_rails(self) -> None:
        """Keep Flash reloads on the restricted evolution rail set.

        The inherited DeepAdapter reconcile also mounts TTSE. Flash intentionally
        excludes TTSE and reads only the Flash evolution switches above, so
        reload must not widen the Flash profile through the parent implementation.
        """
        await self._reconcile_flash_evolution_rails()

    def _sync_active_evolution_review_agent_after_reload(self) -> None:
        """Restore the Flash evolution reviewer after a DeepAgent reload.

        Flash online evolution is gated by the Flash-specific switch, not the
        inherited global ``react.evolution`` switch. A retained rail must
        therefore restore its review subagent even when the global switch is
        disabled.
        """
        if self._instance is None or self._skill_evolution_rail is None:
            return
        if not _flash_evolution_enabled(self._config_base_cache):
            return

        register_review_agent = getattr(
            self._skill_evolution_rail,
            "_register_evolution_review_agent",
            None,
        )
        if callable(register_review_agent):
            register_review_agent(self._instance)

        self._refresh_active_evolution_rail_refs()

    async def _ensure_flash_context_rail(self) -> None:
        """Attach workspace identity without enabling the full agent profile."""
        async with self._flash_context_rail_lock:
            if self._context_assemble_rail is not None:
                is_registered = getattr(self._instance, "is_registered_rail", None)
                is_pending = getattr(self._instance, "is_pending_rail", None)
                mounted = not callable(is_registered) or is_registered(self._context_assemble_rail)
                if not mounted and callable(is_pending):
                    mounted = is_pending(self._context_assemble_rail)
                if mounted:
                    self._sync_flash_context_bindings()
                    return
                self._context_assemble_rail = None
                self._context_assemble_mode = None
            disabled = []
            try:
                rail_names = getattr(self._disabled_tools_rail, "_disabled_tools", None)
                if rail_names:
                    disabled = [str(name).strip() for name in rail_names if str(name).strip()]
                else:
                    disabled = resolve_string_or_list_config((self._config_cache or {}).get("disabled_tools"))
            except Exception as exc:
                logger.warning("[FlashAdapter] ignore malformed disabled_tools for ContextAssembleRail: %s", exc)
            progressive = self._progressive_tool_rail
            rail = _build_context_assemble_rail(
                disabled_tools=disabled or None,
                tool_name_allowlist=(
                    progressive.prompt_tool_allowlist() if progressive is not None else None
                ),
            )
            if rail is None:
                return
            try:
                await self._instance.register_rail(rail)
            except BaseException:
                # Registration may have installed some callbacks before failing.
                try:
                    await self._instance.unregister_rail(rail)
                except Exception:
                    logger.warning("[FlashAdapter] context rail rollback failed", exc_info=True)
                raise
            self._context_assemble_rail = rail
            self._context_assemble_mode = "agent"
            config = getattr(self._instance, "deep_config", None)
            self._flash_context_agent_sysop = getattr(config, "sys_operation", None)
            self._rebind_late_read_rails_to_local()

    def _sync_flash_context_bindings(self) -> None:
        """Refresh retained context bindings after an agent reconfiguration."""
        rail = self._context_assemble_rail
        config = getattr(self._instance, "deep_config", None)
        if rail is None or config is None:
            return
        workspace = getattr(config, "workspace", None)
        sysop = getattr(config, "sys_operation", None)
        if rail.workspace is workspace and self._flash_context_agent_sysop is sysop:
            return
        rail.set_workspace(workspace)
        rail.set_sys_operation(sysop)
        self._flash_context_agent_sysop = sysop
        self._rebind_late_read_rails_to_local()

    async def try_start_dreaming(self, busy_checker=None) -> None:
        """no-op：flash 不启 memory dreaming.

        flash 的受限 skill 自演进不包含 memory dreaming。memory dreaming
        （被动记忆巩固，跑在 idle 时合并会话记忆）属于 memory 子系统，与
        flash 语义不符。父类 ``try_start_dreaming`` 对 flash 落到
        ``_dreaming_mode="agent"``（interface_deep.py:9044，``mode.startswith("agent")``
        else ``"agent"``）仍会启 dreaming，故这里显式 no-op 拦截，避免 flash facade
        误启后台记忆巩固。
        """
        return

    async def try_stop_dreaming(self) -> None:
        """no-op：与 ``try_start_dreaming`` 对称，flash 从未启 dreaming，停亦空操作."""
        return

    # ── 工具面覆盖（rail 构建 / 工具卡注册） ──────────────────────

    def _flash_general_agent_cfg(self) -> dict[str, Any]:
        """读取 react.subagents.general_agent 配置（缺失时返回空 dict）。"""
        react_cfg = getattr(self, "_config_cache", None)
        if not isinstance(react_cfg, dict):
            try:
                react_cfg = (get_config() or {}).get("react") or {}
            except Exception:
                react_cfg = {}
        subagents_cfg = (
            react_cfg.get("subagents") if isinstance(react_cfg, dict) else None
        )
        general_cfg = (
            subagents_cfg.get("general_agent")
            if isinstance(subagents_cfg, dict)
            else None
        )
        return general_cfg if isinstance(general_cfg, dict) else {}

    def _flash_general_agent_enabled(self) -> bool:
        """react.subagents.general_agent.enabled 显式 true 才注入（对齐 stock 门控语义）。

        flash 冷启动门控（interface_deep 的 mode 检查）不含 flash，工厂不注入
        general-purpose 子代理；此开关交由 FlashSubagentRail 自注入 spec。
        """
        return bool(self._flash_general_agent_cfg().get("enabled", False))

    def _flash_general_agent_max_iterations(self) -> int | None:
        """general-purpose 子代理轮次上限，跟随 react.subagents.general_agent。

        与 deep 路径共用 ``parse_int``：环境变量占位符展开后是字符串
        （如 ``${JW_TEST_GP_BUDGET:-37}`` → ``"37"``），只认 int 会让冷启动
        回落到继承父级上限，与热更新路径行为分叉。
        """
        return parse_int(self._flash_general_agent_cfg().get("max_iterations"), None)

    def _build_subagent_rail(
        self, config_base: dict[str, Any] | None = None
    ) -> FlashSubagentRail | None:
        """flash 用调优版 subagent rail 替换 stock SubagentRail.

        spec 自注入 + 提示段/工具卡描述替换（见 FlashSubagentRail docstring）；
        注册机制（task_tool / available_agents / 授权绑定）全部复用 stock。
        兼容两处调用：冷启动 rail 表传 ``config_base`` 关键字参数（与
        ``_build_task_planning_rail`` 同理），当前实现未用到，接收并忽略。
        """
        _ = config_base
        try:
            rail = FlashSubagentRail(
                inject_general_purpose=self._flash_general_agent_enabled(),
                general_purpose_max_iterations=self._flash_general_agent_max_iterations(),
            )
            logger.info("[JiuwenSwarmFlashAdapter] FlashSubagentRail create success")
        except Exception as exc:
            logger.warning("[JiuwenSwarmFlashAdapter] FlashSubagentRail create failed: %s", exc)
            rail = None
        return rail

    def _build_task_planning_rail(
        self, config: dict[str, Any] | None = None
    ) -> FlashTodoRail | None:
        """flash 用统一 todo rail 替换 TaskPlanningRail（todo 4→1）.

        兼容两处调用：冷启动 rail 表传 react config，agent 模式动态挂载不传参。
        ``react.disabled_tools`` 含 "todo" 时，本 rail 不再注入 430 todo 纪律段
        （避免提示词要求调用 todo、工具面却没有 todo）。
        """
        try:
            source = config if isinstance(config, dict) else self._config_cache
            disabled_tools = resolve_string_or_list_config(
                (source or {}).get("disabled_tools")
            )
            todo_rail = FlashTodoRail(disabled_tools=disabled_tools)
            logger.info("[JiuwenSwarmFlashAdapter] FlashTodoRail create success")
        except Exception as exc:
            logger.warning("[JiuwenSwarmFlashAdapter] FlashTodoRail create failed: %s", exc)
            raise
        return todo_rail

    def _get_todo_modify_tool(self, session_id: str):
        """Reuse the Flash engine, including its session lifecycle guard."""
        if self._instance is None or not isinstance(self._task_planning_rail, FlashTodoRail):
            return None
        return self._task_planning_rail.engines.get("modify")

    def _build_memory_rail(self, mode: str) -> FlashMemoryRail | None:
        """flash 用统一 memory rail 替换 MemoryRail（memory 5→1，mode 分发）.

        与父类 ``_build_memory_rail`` 保持同步（差异仅 rail 类与日志标签）。
        flash 记忆档归一到 modes.agent（``is_agent_mode`` 含 "flash"）。
        """
        try:
            config = (
                self._startup_config_base
                if isinstance(self._startup_config_base, dict)
                else get_config()
            )
            embed_config = get_embed_config()
            has_api_key = embed_config.get("api_key") if isinstance(embed_config, dict) else None
            has_base_url = embed_config.get("base_url") if isinstance(embed_config, dict) else None
            has_model = embed_config.get("model") if isinstance(embed_config, dict) else None
            if not all([has_api_key, has_base_url, has_model]):
                embed_cfg = config.get("embed") if isinstance(config, dict) else None
                embed_cfg = embed_cfg if isinstance(embed_cfg, dict) else {}
                embed_config = {
                    "api_key": embed_cfg.get("embed_api_key"),
                    "base_url": embed_cfg.get("embed_base_url") or embed_cfg.get("embed_api_base"),
                    "model": embed_cfg.get("embed_model"),
                }
                has_api_key = embed_config.get("api_key")
                has_base_url = embed_config.get("base_url")
                has_model = embed_config.get("model")
            if not all([has_api_key, has_base_url, has_model]):
                logger.warning(
                    "[JiuwenSwarmFlashAdapter] Incomplete embedding config; "
                    "FlashMemoryRail will attempt keyword search"
                )
                # The SDK uses an absent key to select its no-embedding provider.
                # Keep the required string fields valid without using partial credentials.
                embed_config = {
                    "model": has_model or "",
                    "base_url": has_base_url or "",
                    "api_key": None,
                }
            self._is_proactive_memory = is_proactive_memory(mode, config)
            memory_rail = FlashMemoryRail(
                embedding_config=EmbeddingConfig(
                    model_name=embed_config.get("model"),
                    base_url=embed_config.get("base_url"),
                    api_key=embed_config.get("api_key"),
                ),
                is_proactive=self._is_proactive_memory,
            )
            logger.info("[JiuwenSwarmFlashAdapter] FlashMemoryRail create success")
        except Exception as exc:
            logger.warning("[JiuwenSwarmFlashAdapter] FlashMemoryRail create failed: %s", exc)
            memory_rail = None
        return memory_rail

    @staticmethod
    def _build_filesystem_rail() -> SlimSysOperationRail | None:
        """flash 文件系统 rail：不注册 powershell / list_files，
        glob / read 注册 flash 增强版（mtime 排序、多文件并行读）。"""
        try:
            fs_rail = SlimSysOperationRail()
            logger.info("[JiuwenSwarmFlashAdapter] SlimSysOperationRail create success")
        except Exception as exc:
            logger.warning("[JiuwenSwarmFlashAdapter] SlimSysOperationRail create failed: %s", exc)
            fs_rail = None
        return fs_rail

    @staticmethod
    def _resolve_skill_mode(config: dict[str, Any]) -> str:
        """flash 钉死 ALL：ListSkillTool 仅在 AUTO_LIST 注册，flash 的技能发现走
        search_skill 自动安装闭环，技能卡只保留 skill_tool。同时使 reload 的
        skill_mode 变更检测读到稳定值，不会把 rail 拨回 AUTO_LIST。"""
        _ = config
        return SkillUseRail.SKILL_MODE_ALL

    def _iter_runtime_audio_tools(self, agent_id: str | None) -> list[Any]:
        """flash 音频全有或全无：未配置音频模型时不降级注册 audio_metadata.

        flash 会话的音频工具只经本方法进入工具面；无配置返回空列表即完全不
        注册，配置了则与 normal 同等注册全套。
        """
        if self._audio_model_config is None:
            return []
        from openjiuwen.harness.tools import create_audio_tools

        return list(
            create_audio_tools(
                language=self._resolve_runtime_language(),
                audio_model_config=self._audio_model_config,
                agent_id=agent_id,
            )
        )

    async def _update_runtime_config(self, runtime_config: Any) -> None:
        """每回合 super() 后刷新 Turbo 描述并修正统一 memory 卡的可见性。

        super() 的群聊块只认 stock 五件套（对 flash 全是 no-op），且其恢复分支
        会把 stock write_memory/edit_memory 加回 flash 会话（统一卡才是 flash 的
        记忆面）——这里先防御性清扫五件套，再按同一套权限上下文对统一卡做
        三场景修正（全禁→摘卡；群聊分身→只读；其他→恢复+解除只读）。
        """
        await super()._update_runtime_config(runtime_config)
        stream = getattr(self, "_stream_event_rail", None)
        if isinstance(stream, FlashStreamEventRail):
            stream.bind_request(runtime_config.request_id, self._task_format(runtime_config.channel_id))
            self._bind_flash_task_outputs()
            self._task_planning_rail.set_runtime_request(runtime_config.request_id)
        self._sync_unified_memory_tool_visibility()
        self._refresh_flash_turbo_description()

    @staticmethod
    def _flash_turbo_enabled(config: dict[str, Any]) -> bool:
        turbo = config.get("skill_turbo", {})
        return (
            isinstance(turbo, dict)
            and bool(turbo.get("enabled", False))
            and _FLASH_TURBO_TOOL_NAME not in resolve_string_or_list_config(
                config.get("disabled_tools")
            )
        )

    def _refresh_flash_turbo_description(self) -> None:
        """Keep navigation generic; model-call rails render request-specific cards."""
        if self._instance is None or not self._flash_turbo_enabled(self._config_cache):
            return
        card = self._instance.ability_manager.get(_FLASH_TURBO_TOOL_NAME)
        if card is None:
            return

        card.description = (
            "Skill acceleration: use an exact visible skill and accelerator id. "
            "Load the skill for schemas and progress. Standard tools and segments may alternate; "
            "intermediate success is not final delivery."
        )

    def _sync_unified_memory_tool_visibility(self) -> None:
        """按 TOOL_PERMISSION_CONTEXT 调整统一 memory 工具的可见性/只读。

        与父方法的守卫一致：无权限上下文（普通请求不 set 该 contextvar）时
        不做任何调整。
        """
        perm_ctx = TOOL_PERMISSION_CONTEXT.get()
        if perm_ctx is None:
            return

        instance = self._instance
        if instance is None:
            return

        # 防御性清扫：super() 恢复分支可能把 stock 记忆五件套加回 flash 会话。
        # remove 对不存在的能力是安全 no-op（内部 in 检查 + pop，返回 None），
        # 无需异常包裹。
        for tool_name in (
            "write_memory",
            "edit_memory",
            "read_memory",
            "memory_search",
            "memory_get",
        ):
            instance.ability_manager.remove(tool_name)

        is_group_avatar = perm_ctx.group_digital_avatar and perm_ctx.avatar_mode
        should_disable_memory = (
            not perm_ctx.enable_memory and is_group_avatar
        )
        memory_rail = getattr(self, "_memory_rail", None)

        if should_disable_memory:
            instance.ability_manager.remove("memory")
            if memory_rail is not None:
                memory_rail.set_read_only(True)
        elif is_group_avatar:
            if memory_rail is not None:
                memory_rail.set_read_only(True)
        else:
            if memory_rail is not None:
                memory_rail.restore_memory_tool(instance)
                memory_rail.set_read_only(False)

    # ── flash react 覆盖 / rail 裁剪 helpers ──────────────────────

    def _apply_flash_react_override(
        self, config_base: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Deep-merge ``_FLASH_REACT_OVERRIDE`` into config_base's react section.

        Only the react section (incl. nested sub-trees like evolution) is
        overlaid; models, routing, etc. are untouched. Force-revive safe: the
        merge runs before _resolve_enable_task_loop so flash's
        evolution.skill_create=false keeps task_loop=false.

        Recursive: a profile sub-tree (e.g. ``react.evolution``) is deep-merged
        into the base rather than wholesale-replaced, so global deep keys under a
        partially-overridden sub-tree are not silently lost. Non-dict values
        replace outright, matching the intent of an explicit override.
        """
        out = copy.deepcopy(config_base) if isinstance(config_base, dict) else {}
        base_react = out.get("react")
        if not isinstance(base_react, dict):
            base_react = {}
            out["react"] = base_react
        base_lazy = base_react.get("tool_lazy_load")
        base_eager = (
            base_lazy.get("eager_tools") if isinstance(base_lazy, dict) else None
        )
        for k, v in self._FLASH_REACT_OVERRIDE.items():
            base_react[k] = self._deep_merge_react_value(base_react.get(k), v)
        if self._flash_turbo_enabled(base_react):
            lazy_config = base_react.setdefault("tool_lazy_load", {})
            eager_tools = lazy_config.setdefault("eager_tools", [])
            eager_tools.append(_FLASH_TURBO_TOOL_NAME)
        # eager_tools 是整表替换（设计上 flash 须写全最终名单）：部署配置过的
        # 自定义常驻工具会退到 deferred，这里把差异打出来，避免工具呈现变化
        # 不可观测。
        if isinstance(base_eager, list):
            merged_lazy = out["react"].get("tool_lazy_load")
            merged_eager = (
                merged_lazy.get("eager_tools") if isinstance(merged_lazy, dict) else None
            )
            dropped = [t for t in base_eager if t not in (merged_eager or [])]
            if dropped:
                logger.warning(
                    "[JiuwenSwarmFlashAdapter] flash eager_tools override replaces "
                    "the deployment list; these tools fall back to deferred: %s",
                    dropped,
                )
        self._warn_evolution_env_bypass(out)
        return out

    @staticmethod
    def _deep_merge_react_value(base: Any, override: Any) -> Any:
        """Deep-merge ``override`` onto ``base`` for the react overlay.

        Two dicts => recurse so a partially-overridden sub-tree keeps the base's
        sibling keys (e.g. overriding react.evolution.skill_create keeps the
        base's react.evolution.review_trigger). Anything else => the override
        replaces the base (deepcopy so the merged config owns its own copy and
        later mutation never leaks back).
        """
        if isinstance(base, dict) and isinstance(override, dict):
            merged = {k: copy.deepcopy(v) for k, v in base.items()}
            for k, v in override.items():
                merged[k] = JiuwenSwarmFlashAdapter._deep_merge_react_value(
                    merged.get(k), v
                )
            return merged
        return copy.deepcopy(override)

    def _warn_evolution_env_bypass(self, config_base: dict[str, Any] | None) -> None:
        """env 级开关优先于 react.evolution，可把 flash 的 evolution 覆盖翻回 true，
        进而触发 force-revive 把 enable_task_loop 拉回 true（flash 单轮语义失效）。
        适配器层无法覆盖 env，只能告警暴露。"""
        if get_skill_create_enabled(config_base):
            logger.warning(
                "[JiuwenSwarmFlashAdapter] SKILL_CREATE env overrides flash "
                "evolution.skill_create=false; task_loop force-revive may "
                "re-enable the multi-round loop"
            )
        if get_evolution_review_trigger_enabled(config_base):
            logger.warning(
                "[JiuwenSwarmFlashAdapter] EVOLUTION_REVIEW_TRIGGER env overrides "
                "flash evolution.review_trigger=false; task_loop force-revive may "
                "re-enable the multi-round loop"
            )

    def _filter_rail_infos_by_keep(
        self,
        rail_infos: list["_RailBuildInfo"],
    ) -> list["_RailBuildInfo"]:
        """Filter rail_infos by ``_FLASH_RAIL_KEEP`` + PROTECTED rails.

        keep: whitelist (attr_names); only these plus PROTECTED are built. All
        others are dropped (PROTECTED always kept — these are rails whose
        absence breaks a dependent or a security invariant, e.g.
        ``_disabled_tools_rail``).
        """
        if not self._FLASH_RAIL_KEEP:
            return rail_infos
        out: list["_RailBuildInfo"] = []
        dropped: list[str] = []
        for info in rail_infos:
            name = info.attr_name
            if name in self._PROFILE_PROTECTED_RAILS or name in self._FLASH_RAIL_KEEP:
                out.append(info)
            else:
                dropped.append(name)
        if dropped:
            logger.info(
                "[JiuwenSwarmFlashAdapter] profile=flash dropped rails: %s",
                dropped,
            )
        return out

    # _update_rails_for_mode 动态注册的 rail attr_name → 人类可读标签。
    # 父类 _update_agent_rails() 会动态注册这一组 rail（task_planning /
    # context_assemble / memory / evolution / skill_create 等）。flash 只保留
    # 白名单内的，故逐个检查：白名单外的若被挂上则卸载——闭合 _instantiate_rails
    # 的冷启动裁剪，防止每请求的动态注册穿透白名单。
    _DYNAMIC_RAIL_ATTRS: tuple[tuple[str, str], ...] = (
        ("_task_planning_rail", "TaskPlanningRail"),
        ("_ask_user_rail", "StructuredAskUserRail"),
        ("_context_assemble_rail", "ContextAssembleRail"),
        ("_context_processor_rail", "ContextProcessorRail"),
        ("_memory_rail", "FlashMemoryRail"),
        ("_external_memory_rail", "ExternalMemoryRail"),
        ("_office_ace_user_profile_rail", "OfficeAceUserProfileRail"),
        ("_skill_evolution_rail", "SkillEvolutionRail"),
        ("_evolution_interrupt_rail", "EvolutionInterruptRail"),
        ("_skill_sleep_rail", "SkillSleepRail"),
        ("_skill_create_rail", "SkillCreateRail"),
    )

    def _rail_snapshot(self) -> str:
        """Return the live rail names in stable adapter-attribute order."""
        attrs = (
            item[0]
            for item in self._DYNAMIC_RAIL_ATTRS
            if item[0] in self._FLASH_RAIL_KEEP
        )
        attrs = (
            *attrs,
            *sorted(
                self._FLASH_RAIL_KEEP
                - {item[0] for item in self._DYNAMIC_RAIL_ATTRS}
            ),
            *sorted(self._PROFILE_PROTECTED_RAILS),
        )
        names = [attr.lstrip("_") for attr in attrs if getattr(self, attr, None) is not None]
        return ",".join(names)

    def _profile_fingerprint(self) -> str:
        """Return a stable hash of the profile-defining class constants."""
        payload = "\n".join(
            (
                ",".join(sorted(self._FLASH_RAIL_KEEP)),
                ",".join(sorted(self._PROFILE_PROTECTED_RAILS)),
                ",".join(sorted(self._FLASH_TOOL_CARD_DROP_NAMES)),
                ",".join(
                    self._FLASH_REACT_OVERRIDE.get("tool_lazy_load", {}).get(
                        "eager_tools", []
                    )
                ),
            )
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]

    def _rail_observability_snapshot(self) -> tuple[str, str]:
        return self._rail_snapshot(), f"flash:{self._profile_fingerprint()}"

    def _refresh_rail_observability_snapshot(self) -> None:
        """Expose the flash rail set through trace-inherited attributes.

        Rail updates happen before the run root span starts, so spans started
        later inherit these values through the trace binding.
        """
        try:
            from opentelemetry import trace

            from jiuwenswarm.telemetry import get_telemetry_runtime

            span_context = trace.get_current_span().get_span_context()
            if not span_context.is_valid:
                return
            runtime = get_telemetry_runtime()
            if not runtime.is_unified_active():
                return
            span_registry = runtime.span_registry
            if span_registry is None:
                return
            names, profile = self._rail_observability_snapshot()
            span_registry.bind_trace_attributes(
                span_context.trace_id,
                {
                    JIUWENCLAW_AGENT_RAILS: names,
                    JIUWENCLAW_AGENT_PROFILE: profile,
                },
            )
        except Exception as error:
            logger.debug(
                "[JiuwenSwarmFlashAdapter] rail observability snapshot failed: %s",
                error,
                exc_info=True,
            )

    async def _drop_non_whitelist_dynamic_rails(self) -> None:
        """Unregister any dynamically-registered rail outside the flash whitelist.

        Called from :meth:`_update_rails_for_mode` each request. Rails inside
        ``_FLASH_RAIL_KEEP`` ∪ ``_PROFILE_PROTECTED_RAILS`` are left mounted
        (they belong to the flash profile); anything else the parent may have
        registered via ``_update_agent_rails`` is unregistered so the live rail
        set stays within the profile boundary. Idempotent: rails already None
        are skipped.
        """
        keep = self._FLASH_RAIL_KEEP | self._PROFILE_PROTECTED_RAILS
        dropped: list[str] = []
        for attr, label in self._DYNAMIC_RAIL_ATTRS:
            if attr in keep:
                continue
            rail = getattr(self, attr, None)
            if rail is None:
                continue
            try:
                await self._instance.unregister_rail(rail)
            except Exception:
                logger.warning(
                    "[JiuwenSwarmFlashAdapter] failed to unregister %s (%s)",
                    label, attr, exc_info=True,
                )
            setattr(self, attr, None)
            dropped.append(label)
        if dropped:
            logger.info(
                "[JiuwenSwarmFlashAdapter] profile=flash dropped dynamic rails: %s",
                dropped,
            )


__all__ = ["JiuwenSwarmFlashAdapter"]
