# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SkillTurboEnvironment -- 灵魂、工具、模型、技能配置环境。"""

from __future__ import annotations

import logging
import os
import uuid
import copy
import time

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from openjiuwen.core.foundation.llm import Model
from openjiuwen.core.runner import Runner

from jiuwenswarm.server.runtime.skill_turbo.validator import PlanCodeValidator
from jiuwenswarm.server.runtime.skill_turbo.accelerator_manifest import AcceleratorSpec
from jiuwenswarm.server.runtime.skill_turbo.skill_meta import (
    find_skill_root_file,
    load_skill_meta,
)

if TYPE_CHECKING:
    from jiuwenswarm.server.runtime.skill_turbo.tools_loader import ToolLoaderContext

logger = logging.getLogger(__name__)

# 当 config 未显式指定时，使用本仓库内置 skills 目录。
_DEFAULT_SKILLS_DIR = str((Path(__file__).resolve().parent / "skills"))

# skill_code 文件系统目录 -> import 包前缀（用于 Validator/Executor 白名单）。
# 注意：plan_code 里只允许 ``from {prefix}xxx import root`` 形式的 import。
_DEFAULT_SKILL_CODE_IMPORT_PACKAGE = (
    "jiuwenswarm.server.runtime.skill_turbo.skill_codes"
)

# _load_skill_meta / find_skill_root_file 已提取到 skill_meta.py
# （消除 loader↔environment 循环依赖；本模块经顶部 import 引入）


@dataclass
class Skill:
    """技能定义 -- 包含描述和预规划的 plan_code。"""

    name: str
    description: str
    skill_md: str
    plan_code: str | None = None
    match_keywords: list[str] = field(default_factory=list)
    # [TEMP-EXTERNAL-SKILL] 外部 skill 目录名（meta.json external_name，
    # 如 office-claw-skills/pptx-content-summarizer）。planner 路由选中后
    # 由 env.set_skill_name 同步为 executor 注入的 inputs["skill_name"]。
    external_name: str = ""

    # 外部 turbo（技能目录）来源信息；内置 skill_codes 注册时为空。
    package_name: str = ""      # 动态包名（如 "skill_turbo_codes_ppt"）
    turbo_codes_dir: str = ""   # turbo_codes 目录绝对路径
    accelerators: tuple[AcceleratorSpec, ...] = ()
    manifest_fingerprint: str = ""
    manifest_source: str = ""
    manifest_valid: bool = True
    manifest_errors: tuple[str, ...] = ()
    full_plan_code: str | None = None

    # match() 方法已移除：实际路由走 planner 的 LLM 通道，
    # match_keywords 字段保留，仅作为 LLM 路由 payload 的描述输入。


class SkillTurboEnvironment:
    """Agent 环境 -- 灵魂、工具、模型、技能。

    职责：
    - 给 Planner 提供 ``skills`` / ``get_skill``。
    - 给 Executor 提供 ``tools`` / ``get_tool_function`` / ``model_client`` /
      ``skill_code_import_prefixes`` / ``skill_codes_parent_dir``。
    - 提供 ``register_skill`` 让上层、未来的扫描器和测试统一注册 skill。
    """

    # 类级 skill 扫描缓存：key=skill_codes_dir 绝对路径，
    # value=(目录内所有 .py 的最大 mtime, 注册的 Skill 列表)
    # 用于跨请求复用扫盘 + AST 校验结果，仅在文件 mtime 变化时重新扫描。
    _scan_cache: ClassVar[dict[str, tuple[float, list["Skill"]]]] = {}

    # 有序来源 + 文件集合/stat；TTL保证同stat内容替换不会永久保留旧声明。
    _external_scan_cache: ClassVar[
        dict[tuple[str, ...], tuple[tuple, list["Skill"], float]]
    ] = {}

    _tool_info_last_export: ClassVar[dict[str, str]] = {}

    def __init__(self, config: dict[str, Any]):
        self._config = config
        self.external_scan_ok = True
        self._soul: str = config.get("soul", "")
        self._tools: dict[str, Any] = {}
        self._tools_loaded: bool = False
        self._mcp_request = ("", "")
        # 本环境注册进进程级 resource_mgr 的工具 id（send_file_to_user 等
        # 每请求刷新的 uuid 实例）。环境随 invocation 结束销毁，但实例挂在
        # 全局注册表上不会自动回收，需在 finally 中 release_registered_tools()
        # 统一移除，否则每次调用（含 HITL resume）泄漏一个实例（issue #5908）。
        self._self_registered_tool_ids: set[str] = set()
        self._model_client: Model | None = None
        self._skills: dict[str, Skill] = {}

        # fallback_handler: 由 DeepAdapter 注入，替代 Executor 自建 ReActAgent。
        # 类型为 SkillTurboFallbackHandler | None，延迟 import 避免循环依赖。
        self._fallback_handler: Any = config.get("fallback_handler")

        # agent card: executor 创建 session 时需要它来初始化 checkpointer。
        # 没有 card 时 session.pre_run/post_run 会崩溃，导致 HITL resume_ctx 无法持久化。
        self._card: Any = config.get("card")

        # skills 路径默认兜底到包内目录；skill_codes 内置目录已随迁移删除
        # 语义：config 缺失或显式空串 -> 禁用内置扫描；
        # 非空但无效 -> _scan 时 warning 并跳过。
        self._skills_dir: str = config.get("skills_dir") or _DEFAULT_SKILLS_DIR
        self._skill_codes_dir: str = str(config.get("skill_codes_dir") or "")
        # skill_code 的 Python 包前缀，独立于文件系统路径，由配置或默认值决定。
        self._skill_code_import_package: str = (
            config.get("skill_code_import_package")
            or _DEFAULT_SKILL_CODE_IMPORT_PACKAGE
        )
        # skill_root: 技能根目录，用于 skill_code 定位外部资源（如 pptx-craft）。
        # [TEMP-EXTERNAL-SKILL] 统一走 JIUWENSWARM_SHARED_SKILLS_DIRS 标准链路，
        # 不再保留 SKILL_ROOT 环境变量和 config.skill_root 两级优先级。
        # 解析优先级：skills_dir -> resolve_agent_registered_skill_dirs()
        self._skill_root: str = self._resolve_skill_root()
        self._selected_skill_root: str = ""
        # [TEMP-EXTERNAL-SKILL] skill_name: PPT skill 的外部目录名（默认 pptx-craft）。
        self._skill_name: str = config.get("skill_name") or "pptx-craft"
        # skill_code 静态安全校验器，使用 builtin_skill_code profile：
        # 允许安全标准库和 skill_turbo 内部模块 import，禁止 os/subprocess 等危险模块，
        # 禁止 getattr/eval/open 等危险调用，禁止 Path 文件 IO 和 dunder 属性访问。
        # 未来 LLM 动态生成的 skill_code 应使用 for_generated_skill_code() 更严格规则。
        self._skill_code_validator = PlanCodeValidator.for_skill_code(
            allowed_import_prefixes=self.skill_code_import_prefixes
        )
        # 严格模式：True 时内置 skill_code 校验失败直接抛 ValueError 阻止启动；
        # False（默认）时仅打 WARNING 日志并跳过该 skill 注册，不影响其他 skill。
        # 过渡期默认关闭，待所有内置 skill 整改通过后可在 config 中开启。
        self._strict_builtin_skill_validation: bool = bool(
            config.get("strict_builtin_skill_validation", False)
        )
        # 外部 turbo code 门面注册：保证任何 code import 前
        # sys.modules["skill_turbo_runtime"] 可解析（幂等）。
        from jiuwenswarm.server.runtime.skill_turbo.runtime import ensure_runtime_facade

        ensure_runtime_facade()
        self._load(config)

    def _resolve_skill_root(self) -> str:
        """解析 skill_root 路径。

        skill_root 是技能根目录，用于 skill_code 定位外部资源（如 pptx-craft）。
        每个 skill（如 pptx-craft/）是一个包含 SKILL.md + 代码的完整目录。

        [TEMP-EXTERNAL-SKILL] 统一走 JIUWENSWARM_SHARED_SKILLS_DIRS 标准链路。
        不再保留 config["skill_root"] 和 SKILL_ROOT 环境变量两级优先级。

        解析优先级：
        1. skills_dir - 如果 skills_dir 存在且是有效目录
        2. DeepAgent 的 skills 目录 - 通过 resolve_agent_registered_skill_dirs() 获取
           （SkillTurbo 由 interface_deep.py 调用，此时 DeepAgent 已初始化，
            其 skills 目录通过 JIUWENSWARM_SHARED_SKILLS_DIRS 环境变量由 OfficeClaw 注入）
        """
        # 1. 使用 skills_dir（如果存在且是有效目录）
        if self._skills_dir:
            skills_path = Path(self._skills_dir)
            if skills_path.is_dir():
                logger.info(
                    "[SkillTurboEnvironment] skill_root from skills_dir: %s",
                    self._skills_dir,
                )
                return str(skills_path.resolve())

        # 2. 使用 DeepAgent 的 skills 目录（运行时由 jiuwenswarm 管理）
        try:
            from jiuwenswarm.common.utils import resolve_agent_registered_skill_dirs

            skill_dirs = resolve_agent_registered_skill_dirs()
            if skill_dirs:
                first_dir = str(skill_dirs[0].resolve())
                logger.info(
                    "[SkillTurboEnvironment] skill_root from DeepAgent skills_dir: %s",
                    first_dir,
                )
                return first_dir
        except Exception as exc:
            logger.debug(
                "[SkillTurboEnvironment] resolve_agent_registered_skill_dirs unavailable: %s",
                exc,
            )

        logger.info("[SkillTurboEnvironment] skill_root not resolved")
        return ""

    def _resolve_sys_operation(self) -> Any:
        """解析 sys_operation。

        sys_operation 是 openjiuwen 提供的系统操作抽象层，bash/filesystem
        等工具依赖它。DeepAgent 在初始化时已将 sys_operation 注册到全局
        Runner.resource_mgr 中，SkillTurbo 可直接获取，无需 interface_deep.py
        显式传入。

        解析优先级：
        1. config["sys_operation"] - 显式配置（最高优先级）
        2. Runner.resource_mgr - 从全局资源管理器获取 DeepAgent 已注册的实例
        """
        # 1. 显式配置
        config_value = self._config.get("sys_operation")
        if config_value is not None:
            return config_value

        # 2. 从全局资源管理器获取（DeepAgent 已注册）
        try:
            from openjiuwen.core.runner import Runner as _Runner

            sys_ops = _Runner.resource_mgr.get_sys_operation()
            if sys_ops is not None:
                # get_sys_operation() 无参数时可能返回列表或单个实例
                if isinstance(sys_ops, list):
                    if sys_ops:
                        logger.info(
                            "[SkillTurboEnvironment] sys_operation from Runner.resource_mgr: %s",
                            sys_ops[0],
                        )
                        return sys_ops[0]
                else:
                    logger.info(
                        "[SkillTurboEnvironment] sys_operation from Runner.resource_mgr: %s",
                        sys_ops,
                    )
                    return sys_ops
        except Exception as exc:
            logger.debug(
                "[SkillTurboEnvironment] sys_operation from Runner.resource_mgr unavailable: %s",
                exc,
            )

        logger.info("[SkillTurboEnvironment] sys_operation not resolved")
        return None

    # ────────────────────── 只读属性 ──────────────────────

    @property
    def soul(self) -> str:
        return self._soul

    @property
    def model_client(self) -> Model | None:
        return self._model_client

    @property
    def config(self) -> dict[str, Any]:
        """对外暴露原始配置 dict（含 ``permissions``），供 PermissionInterruptRail 使用。"""
        return self._config

    @property
    def tools(self) -> dict[str, Any]:
        return self._tools

    @property
    def fallback_handler(self) -> Any:
        """节点级 fallback 委托 handler，由 DeepAdapter 注入。"""
        return self._fallback_handler

    @property
    def card(self) -> Any:
        """agent card，executor 创建 session 时用于初始化 checkpointer。"""
        return self._card

    @property
    def skills(self) -> dict[str, Skill]:
        return self._skills

    @property
    def skills_dir(self) -> str:
        return self._skills_dir

    @property
    def skill_root(self) -> str:
        """技能根目录，用于 skill_code 定位外部资源（如 pptx-craft）。"""
        return self._selected_skill_root or self._skill_root

    @property
    def skill_name(self) -> str:
        """[TEMP-EXTERNAL-SKILL] PPT skill 的外部目录名。"""
        return self._skill_name

    def set_skill_name(self, skill: "Skill") -> None:
        """[TEMP-EXTERNAL-SKILL] planner 路由选中 skill 后同步外部目录名。

        多外部 skill 场景（pptx-craft / pptx-content-summarizer）：config 构造期
        的默认值只覆盖首个技能，路由命中其他技能时必须以 meta.json
        external_name 为准更新 _skill_name，executor 注入 inputs["skill_name"]
        与 persist_node_artifacts 的技能归属才能对上。不影响构造期已完成的
        checksum 校验（其目标目录在 _load 时已锁定）。
        """
        external = str(getattr(skill, "external_name", "") or "").strip()
        self._selected_skill_root = ""
        if external and skill.turbo_codes_dir:
            directory = Path(skill.turbo_codes_dir).parent.parent
            if directory.name == external:
                self._selected_skill_root = str(directory.parent)
        if external and external != self._skill_name:
            logger.info(
                "[SkillTurboEnvironment] set_skill_name: %s -> %s",
                self._skill_name,
                external,
            )
            self._skill_name = external

    @property
    def skill_codes_dir(self) -> str:
        return self._skill_codes_dir

    @property
    def skill_code_import_package(self) -> str:
        return self._skill_code_import_package

    @property
    def skill_code_import_prefixes(self) -> list[str]:
        """Validator 用：允许的 import 包前缀（内置包 + 已注册动态包）。"""
        prefixes: list[str] = []
        package = self._skill_code_import_package.strip().strip(".")
        if package:
            prefixes.append(f"{package}.")
        from jiuwenswarm.server.runtime.skill_turbo.turbo_package_loader import (
            registered_packages,
        )

        for pkg in registered_packages():
            prefixes.append(f"{pkg}.")
        return prefixes

    @property
    def skill_codes_parent_dir(self) -> str:
        """skill_codes 包的父目录，用于 sys.path 注入。"""
        if not self._skill_codes_dir:
            return ""
        return str(Path(self._skill_codes_dir).resolve().parent)

    @property
    def tool_names(self) -> list[str]:
        return list(self._tools.keys())

    # ────────────────────── 工具相关 ──────────────────────

    def get_tool_function(
        self, tool_name: str
    ) -> Callable[..., Awaitable[Any]] | None:
        """获取工具的可调用函数。

        统一返回签名：``async def fn(**kwargs) -> Any``，调用方只关心 kwargs。

        匹配优先级（兼容多种工具协议）：
        1. ``tool.invoke(inputs: dict, **kwargs)``  ← openjiuwen ``Tool`` 标准协议
        2. ``tool.run(**kwargs)``                   ← 老式 callable 工具
        """
        tool_card = self._resolve_tool_card(tool_name)
        tool_id = getattr(tool_card, "id", None)
        if not tool_id:
            return None
        # 注意：这里按全局 tool_id 从共享的 Runner.resource_mgr 现取实例。
        # 与 deep agent 不同--deep 每个 session 持有独立 adapter/ability_manager 实例，
        # 工具实例天然按 session 隔离；而 skill_turbo 各 session 注册的工具用同一个固定 tool_id，
        # 后注册者会覆盖前者，并发请求下这里必然取到"最后注册"的那个实例。
        # 因此对 send_file_to_user 这类携带 session 路由信息的工具，绝不能依赖其实例字段，
        # 必须在工具执行时从请求级 ContextVar 解析 session（见 send_file_to_user._resolve_route）。
        tool = Runner.resource_mgr.get_tool(tool_id)
        if tool is None:
            return None

        invoke_fn = getattr(tool, "invoke", None)
        if callable(invoke_fn):
            async def _invoke_adapter(**kwargs: Any) -> Any:
                # Tool 协议：invoke 第一参数是 inputs dict
                return await invoke_fn(kwargs)

            return _invoke_adapter

        run_fn = getattr(tool, "run", None)
        if callable(run_fn):
            return run_fn

        logger.warning(
            "[SkillTurboEnvironment] tool=%s has no invoke/run callable", tool_name
        )
        return None

    def get_tool_info_list(self) -> list[dict[str, Any]]:
        """获取工具描述列表（供 Planner prompt 和 CodeGen 使用）。

        返回每个工具的 name、description 和 input_params（参数 schema）。
        CodeGen 据此生成正确的 call_tool 参数名。
        """
        result: list[dict[str, Any]] = []
        for name, card in self._tools.items():
            entry: dict[str, Any] = {
                "name": name,
                "description": getattr(card, "description", ""),
            }
            input_params = getattr(card, "input_params", None)
            if input_params:
                if isinstance(input_params, dict):
                    entry["input_params"] = input_params
                elif hasattr(input_params, "model_json_schema"):
                    entry["input_params"] = input_params.model_json_schema()
            result.append(entry)
        return result

    # ────────────────────── Skill 注册/查询 ──────────────────────

    def register_skill(self, skill: Skill) -> None:
        """注册或覆盖一个 skill。统一入口，便于扫描器、测试、上层注入。"""
        if not skill or not skill.name:
            logger.warning("[SkillTurboEnvironment] register_skill ignored: invalid skill")
            return
        if skill.name in self._skills:
            logger.info(
                "[SkillTurboEnvironment] register_skill overwrite skill=%s", skill.name
            )
        self._skills[skill.name] = skill
        if skill.full_plan_code is None:
            from jiuwenswarm.server.runtime.skill_turbo.planner import SkillTurboPlanner

            skill.full_plan_code = SkillTurboPlanner(self).build_plan_code(skill)

    def has_skill(self, name: str) -> bool:
        return name in self._skills

    def get_skill(self, name: str) -> Skill | None:
        return self._skills.get(name)

    def reload(self) -> None:
        """重新加载 skills：清空并重新执行加载流程（硬编码 + 目录扫描）。"""
        logger.info("[SkillTurboEnvironment] reload skills")
        self._skills.clear()
        self._load(self._config)

    # ────────────────────── Tool 注册/查询 ──────────────────────

    def register_tool(self, tool_card: Any) -> None:
        """注册一个工具 ToolCard。重复注册以最新一次为准并写 info 日志。"""
        if tool_card is None:
            logger.warning("[SkillTurboEnvironment] register_tool ignored: None card")
            return
        name = getattr(tool_card, "name", None)
        if not name:
            logger.warning(
                "[SkillTurboEnvironment] register_tool ignored: card without name"
            )
            return
        if name in self._tools:
            logger.info("[SkillTurboEnvironment] register_tool overwrite tool=%s", name)
        self._tools[name] = tool_card

    def _resolve_tool_card(self, name: str) -> Any | None:
        card = self._tools.get(name)
        if card is not None:
            return card

        lookup = self._config.get("lookup_tool_card")
        session_id, request_id = self._mcp_request
        if not lookup or not session_id or not request_id:
            return None

        from jiuwenswarm.common.mcp_config import get_request_scoped_mcp_registration

        # 后续批次沿用启动时的工具快照，仅补充父会话当前可见且属于本请求的工具。
        current = get_request_scoped_mcp_registration(session_id)
        if current is None or current.request_id != request_id:
            return None
        card = lookup(name)
        return card if card is not None and card.id in current.tool_ids else None

    @property
    def mcp_request(self) -> tuple[str, str]:
        return self._mcp_request

    def has_tool(self, name: str) -> bool:
        return self.get_tool_function(name) is not None

    async def register_tools(self, context: "ToolLoaderContext | None" = None) -> None:
        """装载 jiuwenswarm + openjiuwen 工具到 environment。

        - 静态工具仅在首次调用时加载，重复调用幂等；
        - ``send_file_to_user`` 每次请求刷新（依赖 request_id / session_id）；
        - 所有可用性判断 100% 复用上游已有逻辑（``tools_loader`` 内不重写）；
        - 通过 ``ToolLoaderContext`` 透传 sys_operation / 模型配置 / 各类开关。
        """
        from jiuwenswarm.server.runtime.skill_turbo.tools_loader import (
            load_all,
            load_send_file_tools,
        )

        ctx = context or self.build_tool_loader_context()
        self._mcp_request = (ctx.session_id, ctx.request_id)

        if not self._tools_loaded:
            tools = await load_all(ctx)
            for tool in tools:
                card = getattr(tool, "card", None)
                if card is not None:
                    self.register_tool(card)
            self._tools_loaded = True
            logger.info(
                "[SkillTurboEnvironment] register_tools static done loaded=%d tool_names=%s",
                len(tools),
                list(self._tools.keys()),
            )

        self._refresh_send_file_tools(ctx, load_send_file_tools)
        # 在 send_file_to_user 注册之后再导出，确保 tool_info.json 含全部工具 schema
        self._export_tool_info()

    def _export_tool_info(self) -> None:
        """将已注册工具的元数据（含参数 schema）导出为 JSON 文件。

        导出路径优先取 config["tool_info_export_path"]，未配置时默认
        ``<workspace>/tool_info.json``（workspace 由 ``get_user_workspace_dir``
        解析，OfficeAce 部署下为 ``~/.office-claw/.jiuwenclaw``）。
        CodeGen（skill-turbo-converter）通过 read_file 查询该文件，获取
        call_tool 参数名/类型的 ground truth。

        并发/一致性策略：
        - 内容去重：与类级缓存中上次导出文本一致时直接跳过写盘，
          消除每请求重复 I/O（工具 schema 在请求间基本不变）；
        - 原子写：内容变化时先写同目录临时文件再 ``os.replace`` 原子替换，
          读方（CodeGen）要么看到旧完整文件要么新完整文件，不会读到撕裂 JSON，
          多实例写同一路径时也以最后写者为准（内容一致则无损）；
        - 降级：任何异常仅 WARNING 不抛出，导出失败不影响主任务流程。
        """
        import json

        from jiuwenswarm.common.utils import get_user_workspace_dir

        export_path = self._config.get("tool_info_export_path") or str(
            get_user_workspace_dir() / "tool_info.json"
        )
        try:
            tool_info = self.get_tool_info_list()
            payload = json.dumps(tool_info, ensure_ascii=False, indent=2)
            p = Path(str(export_path))
            if (
                self._tool_info_last_export.get(str(p)) == payload
                and p.is_file()
            ):
                logger.debug(
                    "[SkillTurboEnvironment] tool_info unchanged, skip export: %s",
                    p,
                )
                return
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(f"{p.name}.tmp-{uuid.uuid4().hex[:8]}")
            try:
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, p)
            finally:
                # replace 成功后 tmp 已不存在；失败时 best-effort 清理残留
                try:
                    tmp.unlink()
                except OSError:
                    pass
            self._tool_info_last_export[str(p)] = payload
            logger.info(
                "[SkillTurboEnvironment] tool_info exported to %s (tools=%d)",
                p,
                len(tool_info),
            )
        except Exception as exc:
            logger.warning(
                "[SkillTurboEnvironment] _export_tool_info failed: %s", exc
            )

    def build_tool_loader_context(
        self,
        *,
        request_id: str = "",
        session_id: str = "",
        channel_id: str = "",
        request_metadata: dict[str, Any] | None = None,
    ) -> "ToolLoaderContext":
        from jiuwenswarm.server.runtime.skill_turbo.tools_loader import ToolLoaderContext

        return ToolLoaderContext(
            agent_id=str(self._config.get("agent_id") or "skill_turbo"),
            language=str(self._config.get("language") or "zh"),
            sys_operation=self._resolve_sys_operation(),
            vision_model_config=self._config.get("vision_model_config"),
            audio_model_config=self._config.get("audio_model_config"),
            video_model_enabled=bool(self._config.get("video_model_enabled", False)),
            image_gen_enabled=bool(self._config.get("image_gen_enabled", False)),
            skill_manager=self._config.get("skill_manager"),
            request_id=request_id,
            session_id=session_id,
            channel_id=channel_id,
            request_metadata=request_metadata,
        )

    def _refresh_send_file_tools(
        self,
        ctx: "ToolLoaderContext",
        loader: Callable[[Any], list[Any]],
    ) -> None:
        """按请求刷新 send_file_to_user（仅刷新本环境绑定，不动父 agent 的全局注册）。

        环境从父 agent 继承的 send_file_to_user 卡片带有父的限定 id
        （``send_file_to_user_<owner>``），对应实例注册在进程级 resource_mgr
        中，是父 agent 同一 run 内后续发送文件的唯一凭据。此处严禁调用
        ``Runner.resource_mgr.remove_tool`` 移除它——技能管道结束后父 agent
        再发文件会报 instance not found（issue #5908）。这里只把继承卡片
        从本环境工具表弹出让位，全局注册表交由下方注册的技能自有实例补充。
        """
        unbound: list[str] = []
        for name in list(self._tools.keys()):
            if not name.startswith("send_file_to_user"):
                continue
            self._tools.pop(name)
            unbound.append(name)

        tools = loader(ctx)
        for tool in tools:
            card = getattr(tool, "card", None)
            if card is None:
                continue
            tool_id = getattr(card, "id", None)
            # 白名单准入（[[B_07]] 决策 1）：仅当该 id 是本环境自注册的旧实例
            # 才允许 remove 换新。若以"全局已存在"为判定，一旦 loader 将来
            # 传入父限定 id，这里会 1:1 重演 #5908 误删父实例；非白名单 id
            # 走 add 的重复注册 Err 路径（下方 is_err 防护接住）。
            if tool_id and tool_id in self._self_registered_tool_ids:
                try:
                    Runner.resource_mgr.remove_tool(tool_id)
                except Exception as exc:
                    logger.debug(
                        "[SkillTurboEnvironment] remove stale send_file tool ignored id=%s: %s",
                        tool_id,
                        exc,
                    )
            try:
                add_result = Runner.resource_mgr.add_tool(tool)
            except Exception as exc:
                logger.warning(
                    "[SkillTurboEnvironment] register send_file tool failed: %s",
                    exc,
                    exc_info=True,
                )
                continue
            # add_tool/remove_tool 是 Result 风格（不抛异常）：重复 id 等失败
            # 静默返回 Err。此时不得记账/绑定——否则 release 会试图回收一个
            # 并未注册的 id，executor 按本环境绑定解析实例也会得到 None。
            if add_result.is_err():
                logger.warning(
                    "[SkillTurboEnvironment] register send_file tool failed: %s",
                    getattr(add_result, "error_message", add_result),
                )
                continue
            if tool_id:
                self._self_registered_tool_ids.add(tool_id)
            self.register_tool(card)

        if tools or unbound:
            logger.info(
                "[SkillTurboEnvironment] send_file refresh unbound=%s registered=%d",
                unbound,
                len(tools),
            )

    def release_registered_tools(self) -> None:
        """回收本环境注册进进程级 resource_mgr 的工具实例。

        SkillTurbo 每次 invocation（含 HITL resume）都会新建环境并为
        send_file_to_user 注册一个 uuid id 的新实例；该实例挂在进程级
        注册表上，不随环境对象销毁而回收，长期运行持续累积（issue #5908）。
        在调用方 finally 中调用本方法统一移除；重复调用安全。
        """
        if not self._self_registered_tool_ids:
            return
        for tool_id in list(self._self_registered_tool_ids):
            try:
                Runner.resource_mgr.remove_tool(tool_id)
            except Exception as exc:
                logger.debug(
                    "[SkillTurboEnvironment] release tool ignored id=%s: %s",
                    tool_id,
                    exc,
                )
        self._self_registered_tool_ids.clear()

    # ────────────────────── 私有加载逻辑 ──────────────────────

    def _load(self, config: dict[str, Any]) -> None:
        """从配置加载 soul / tools / model / skills / skill_codes。"""
        self._model_client = config.get("model_client")
        for card in config.get("tool_cards", []) or []:
            name = getattr(card, "name", "")
            if name:
                self._tools[name] = card

        # 扫描 skills_dir 注册所有 skill（内置 + 自定义）。
        self._scan_skills_dir()

        # 外部 turbo code发现注册；同名时外部覆盖内置。
        # 必须在 _load 编排层独立调用，不能嵌在 _scan_skills_dir 内部
        self._scan_external_turbo_skills()

    def _scan_skills_dir(self) -> None:
        """扫描 ``skill_codes_dir`` 目录注册自定义 skill。

        约定（设计文档）：
            {skill_codes_dir}/{name}/{*}_root.py  -> 入口文件

        扫描逻辑：
            1. 遍历 skill_codes_dir 下的每个子目录作为技能名；
            2. 查找入口文件（优先级：{name}_gen_root.py -> *_gen_root.py -> {name}_root.py -> *_root.py）；
            3. 自动注册技能到环境中。

        缓存策略：
            扫描结果按 skill_codes_dir 绝对路径缓存到类级 ``_scan_cache``，
            缓存 key 包含目录内所有 .py 的最大 mtime。后续请求若 mtime 未变，
            直接复用缓存的 Skill 实例，跳过磁盘 IO 和 AST 校验。
        """
        # 空串（config 缺失或显式禁用）：跳过内置扫描（外部 turbo-only 形态）。
        # 生产每请求都会走到这里，debug 级避免日志噪音。
        if not self._skill_codes_dir:
            logger.debug(
                "[SkillTurboEnvironment] _scan_skills_dir skipped: disabled by empty config"
            )
            return

        # 配置了路径但无效：告警并跳过（内置默认目录已随迁移删除，不再回退）
        base = Path(self._skill_codes_dir)
        if not base.is_dir():
            logger.warning(
                "[SkillTurboEnvironment] _scan_skills_dir config path not found: %s",
                self._skill_codes_dir,
            )
            return

        # mtime 缓存：未变则复用上次扫描结果，跳过扫盘 + AST 校验
        cache_key = str(base.resolve())
        current_mtime = self._compute_skill_codes_mtime(base)
        cached = self._scan_cache.get(cache_key)
        if cached is not None and cached[0] == current_mtime and current_mtime > 0.0:
            for skill in cached[1]:
                self.register_skill(skill)
            logger.debug(
                "[SkillTurboEnvironment] _scan_skills_dir cache hit: dir=%s skills=%d",
                cache_key,
                len(cached[1]),
            )
            return

        scanned_skills: list[Skill] = []
        for skill_dir in base.iterdir():
            if not skill_dir.is_dir():
                continue
            
            skill_name = skill_dir.name
            if skill_name.startswith("_") or skill_name.startswith("."):
                continue

            try:
                # 查找入口文件
                root_file = self._find_skill_root_file(skill_dir)
                if root_file is None:
                    logger.debug(
                        "[SkillTurboEnvironment] _scan_skills_dir skip skill=%s: no root file found",
                        skill_name,
                    )
                    continue
                
                # 校验 skill_code 目录内所有 Python 代码是否符合安全规则
                if not self._validate_skill_code_dir(skill_name, skill_dir):
                    continue

                # 构建 plan_code
                plan_code = self._build_plan_code(skill_name, root_file)

                # 路由元数据：meta.json > 默认（目录名作 description/keyword）
                meta = load_skill_meta(skill_name, skill_dir)
                skill = Skill(
                    name=skill_name,
                    description=str(meta.get("description") or f"{skill_name} 任务流"),
                    skill_md="",
                    plan_code=plan_code,
                    match_keywords=list(meta.get("match_keywords") or [skill_name]),
                    external_name=str(meta.get("external_name") or "").strip(),
                )
                # 注册技能（使用技能名作为默认描述和匹配关键词）
                self.register_skill(skill)
                scanned_skills.append(skill)
                logger.info(
                    "[SkillTurboEnvironment] _scan_skills_dir registered skill=%s root_file=%s",
                    skill_name,
                    root_file.name,
                )
            except Exception as e:
                logger.warning(
                    "[SkillTurboEnvironment] _scan_skills_dir failed to register skill=%s: %s",
                    skill_name,
                    e,
                )

        # 写入缓存（仅当成功计算到 mtime 时）
        if current_mtime > 0.0:
            self._scan_cache[cache_key] = (current_mtime, scanned_skills)

    def _scan_external_turbo_skills(self) -> None:
        """扫描已注册技能目录下各技能的 turbo/turbo_codes，注册外部 skill。

        约定即协议：{skill_root}/{external_name}/turbo/turbo_codes/{skill_name}/
        存在入口文件即视为加速面（无技能清单硬编码）。外部 skill 同名时
        覆盖内置注册（外部优先）。

        缓存按有序roots与元数据/源码stat快照失效，查询边界深拷贝声明。
        """
        from jiuwenswarm.server.runtime.skill_turbo.turbo_package_loader import (
            discover_external_turbo_skills,
            ensure_turbo_package,
            external_metadata_snapshot,
        )

        self.external_scan_ok = True
        try:
            from jiuwenswarm.common.utils import resolve_agent_registered_skill_dirs

            roots = [Path(p) for p in resolve_agent_registered_skill_dirs()]
        except Exception as exc:
            self.external_scan_ok = False
            logger.debug(
                "[SkillTurboEnvironment] external scan: resolve dirs failed: %s", exc
            )
            return
        if not roots:
            return

        cache_key = tuple(str(p.resolve()) for p in roots)
        if not cache_key:
            return

        try:
            mtime_snapshot = external_metadata_snapshot(roots)
        except Exception as exc:
            self.external_scan_ok = False
            self._external_scan_cache.pop(cache_key, None)
            logger.warning(
                "[SkillTurboEnvironment] external scan failed: %s", exc, exc_info=True
            )
            return

        cached = self._external_scan_cache.get(cache_key)
        if cached is not None and cached[0] == mtime_snapshot and time.monotonic() - cached[2] < 60:
            for skill in copy.deepcopy(cached[1]):
                if ensure_turbo_package(skill.name, skill.turbo_codes_dir):
                    self.register_skill(skill)
            return

        self._external_scan_cache.pop(cache_key, None)
        try:
            discovered = discover_external_turbo_skills(skill_roots=roots)
        except OSError as exc:
            self.external_scan_ok = False
            logger.warning("外部技能读取失败，拒绝使用旧注册快照: %s", exc)
            return

        if not discovered:
            logger.warning(
                "[SkillTurboEnvironment] external turbo scan: skill dirs configured "
                "but no turbo skills discovered; acceleration will degrade to "
                "standard flow. roots=%s",
                [str(p) for p in roots],
            )

        scanned: list[Skill] = []
        for item in discovered:
            skill_dir = Path(item.turbo_codes_dir) / item.skill_name
            if not self.validate_external_skill_code(item.skill_name, skill_dir):
                self.external_scan_ok = False
                continue
            package_name = ensure_turbo_package(item.skill_name, item.turbo_codes_dir)
            if not package_name:
                logger.warning(
                    "[SkillTurboEnvironment] external turbo skill=%s rejected: "
                    "package name collision",
                    item.skill_name,
                )
                continue
            skill = Skill(
                name=item.skill_name,
                description=str(
                    item.meta.get("description") or f"{item.skill_name} 任务流"
                ),
                skill_md="",
                plan_code=None,  # 外部 skill 由 planner 按入口文件动态组装
                match_keywords=list(
                    item.meta.get("match_keywords") or [item.skill_name]
                ),
                external_name=item.external_name,
                package_name=package_name,
                turbo_codes_dir=item.turbo_codes_dir,
                accelerators=copy.deepcopy(item.accelerators),
                manifest_fingerprint=item.manifest_fingerprint,
                manifest_source=item.manifest_source,
                manifest_valid=item.manifest_valid,
                manifest_errors=item.manifest_errors,
            )
            self.register_skill(skill)
            scanned.append(skill)
            logger.info(
                "[SkillTurboEnvironment] external turbo registered skill=%s "
                "external=%s package=%s",
                item.skill_name,
                item.external_name,
                package_name,
            )
        if self.external_scan_ok:
            self._external_scan_cache[cache_key] = (mtime_snapshot, copy.deepcopy(scanned), time.monotonic())

    @staticmethod
    def _compute_skill_codes_mtime(base: Path) -> float:
        """计算 skill_codes 目录内所有 .py 文件的最大 mtime。

        失败时返回 0.0（表示禁用缓存，触发重新扫描）。
        """
        try:
            mtimes = [
                p.stat().st_mtime
                for p in base.rglob("*.py")
                if not any(part in {"__pycache__", ".git"} for part in p.parts)
            ]
        except OSError as e:
            logger.debug(
                "[SkillTurboEnvironment] _compute_skill_codes_mtime failed dir=%s error=%s",
                base,
                e,
            )
            return 0.0
        return max(mtimes, default=0.0)

    def validate_external_skill_code(self, skill_name: str, skill_dir: Path) -> bool:
        """扫描和执行前复核共用同一外部技能安全校验。"""
        return self._validate_skill_code_dir(
            skill_name, skill_dir, validator=self._validator_for_external_skill(skill_name),
        )

    def _validator_for_external_skill(self, skill_name: str) -> PlanCodeValidator:
        """外部 turbo skill 专用 validator：内置前缀 + 该技能自身动态包前缀"""
        from jiuwenswarm.server.runtime.skill_turbo.turbo_package_loader import (
            dynamic_package_prefix,
            is_dynamic_package_prefix,
        )

        pkg_prefix = dynamic_package_prefix(skill_name)
        prefixes = [
            p
            for p in self.skill_code_import_prefixes
            if not is_dynamic_package_prefix(p)
        ]
        prefixes.append(pkg_prefix)
        return PlanCodeValidator.for_skill_code(
            allowed_import_prefixes=prefixes
        )

    def _validate_skill_code_dir(
        self,
        skill_name: str,
        skill_dir: Path,
        *,
        validator: PlanCodeValidator | None = None,
    ) -> bool:
        """加载 skill 时校验目录内所有 Python 代码。

        ``validator`` 缺省用 ``_skill_code_validator``（内置扫描路径）；
        外部 turbo 扫描路径传入经 ``_validator_for_external_skill``
        构造的专用 validator（含该技能自身动态包前缀）。
        """
        if not skill_dir.is_dir():
            logger.warning(
                "[SkillTurboEnvironment] skill_code validation failed: skill=%s dir not found: %s",
                skill_name,
                skill_dir,
            )
            return False

        success = True
        for code_file in sorted(skill_dir.rglob("*.py")):
            if any(part in {"__pycache__", ".git"} for part in code_file.parts):
                continue
            try:
                code = code_file.read_text(encoding="utf-8")
            except OSError as e:
                logger.warning(
                    "[SkillTurboEnvironment] skill_code read failed: skill=%s file=%s error=%s",
                    skill_name,
                    code_file,
                    e,
                )
                success = False
                continue

            errors = (validator or self._skill_code_validator).validate(code)
            if errors:
                logger.warning(
                    "[SkillTurboEnvironment] skill_code validation failed: skill=%s file=%s errors=%s",
                    skill_name,
                    code_file,
                    errors,
                )
                success = False

        if not success:
            message = f"skill_code validation failed: {skill_name}"
            logger.warning(
                "[SkillTurboEnvironment] skip skill registration due to validation errors: %s",
                skill_name,
            )
            if self._strict_builtin_skill_validation:
                raise ValueError(message)
        return success

    @staticmethod
    def _find_skill_root_file(skill_dir: Path) -> Path | None:
        """查找技能入口文件（委托模块级 find_skill_root_file，单一实现）。"""
        return find_skill_root_file(skill_dir)

    def _build_plan_code(self, skill_name: str, root_file: Path) -> str:
        """构建技能的 plan_code。"""
        module = f"{self._skill_code_import_package}.{skill_name}.{root_file.stem}"
        return f"from {module} import root"
