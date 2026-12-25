# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Expose the skill gate's scope resolution to the permission rail."""

import logging

import portalocker

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.skills.skill_authorization_rail import (
    SkillAuthorizationRail as CoreSkillAuthorizationRail,
)
from openjiuwen.harness.security.permission_checks import fail_closed_permission_callback

logger = logging.getLogger(__name__)


class SkillAuthorizationRail(CoreSkillAuthorizationRail):
    """Skill gate with a public scope resolver for host integration."""

    # Children receive their own delegated gate bound to the parent session.
    inherit_to_subagents = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # per-(sessions_root, session_id) 的 feature-state sync「上次成功值」缓存。
        # sync_feature_state 内部幂等（feature_enabled 未变即 no-op），但每次调用
        # 仍要加锁+读盘；缓存 enabled 值、值未变即跳过，把「每工具调用一次读盘」
        # 降到「每次 enabled 翻转 / 会话根变更一次」。键必须带 root：sync 记的是
        # 「root + session_id」决定的那份会话文件，同一 session_id 在不同 root 下
        # 是不同 state.json，只按 session_id 缓存会让兜底 root 下的首次 sync 挡住
        # 真实租户 root 的退休/对齐。失败不写缓存 → 下次调用自动重试（锁释放 /
        # 权限恢复后自愈）。缓存的是「上次成功 sync 的 enabled」而非「上次
        # _feature_enabled() 结果」：配置读取失败（fail-closed 返回 False）时
        # 与缓存值不一致，恰好触发一次重新对齐，属预期。
        self._feature_synced: dict[tuple[str, str], bool] = {}
        # 本 rail 因「退休方向 sync 失败」标记过 degraded 的键。只解除自己标记的
        # 降级，避免把 B_02 记账路径的 degraded 护栏一并清掉。
        self._feature_retire_degraded: set[tuple[str, str]] = set()

    @staticmethod
    def _sync_cache_key(sessions_root, session_id: str) -> tuple[str, str]:
        # sessions_root 可能是 Path 或 str（装配层两种都传），统一按字符串做键，
        # 同一路径的两种形态共享一份缓存。
        return (str(sessions_root), session_id)

    def resolve_scope(self, ctx: AgentCallbackContext) -> tuple[str, str] | None:
        """Reuse the gate's scope resolution without changing authorization rules."""
        return self._resolve_scope(ctx)

    def set_sessions_root(self, sessions_root) -> None:
        """Carry trusted tenant identity across supervisor/checkpoint tasks."""
        # sessions_root 是构造期快照、逐请求刷新（S_05）：root 一变，新根下的
        # state.json 从未被本实例对齐过，旧根的「已同步」记账与降级归属必须作废，
        # 否则同一 session_id 命中旧根缓存、新根的 Grant 退休 / feature 标志对齐
        # 被永久跳过（旧代码每次调用都 sync，具备换根自愈能力）。root 未变时保留
        # 缓存，避免每请求重读一次盘。
        if str(getattr(self, "_sessions_root", None)) != str(sessions_root):
            self._feature_synced.clear()
            self._feature_retire_degraded.clear()
        self._sessions_root = sessions_root

    def _bind_session_files(self, ctx) -> None:
        from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
            bind_session_file_context,
        )
        from jiuwenswarm.agents.harness.common.rails.skill_active_state import (
            clear_skill_state_degraded,
            mark_skill_state_degraded,
        )

        scope = self.resolve_scope(ctx)
        root = getattr(self, "_sessions_root", None)
        if scope is None or root is None:
            return
        session_id = scope[0]
        # 身份绑定是授权关键前置：每次工具调用都必须做（仅设 ContextVar，无 I/O），
        # 使 core 骨架的 Manifest / Grant / active_skill 落到正确的会话文件。
        bind_session_file_context(session_id, root)

        sync = getattr(self.store, "sync_feature_state", None)
        if not callable(sync):
            return
        enabled = self._feature_enabled()
        key = self._sync_cache_key(root, session_id)
        # 值变化才 sync：enabled 状态在会话内基本不变，命中缓存即零 I/O。盘上
        # feature_enabled 一旦对齐，重复 sync 是纯 no-op（operate 只在变化时
        # 落盘），缓存只是把这层 no-op 提前在 rail 短路，不改变「策略中途被关闭
        # 时退休持久化 Grant」的语义——enabled 翻转、或会话根变更必然跳过缓存
        # 重新 sync。
        if self._feature_synced.get(key) == enabled:
            return
        try:
            sync(session_id, enabled=enabled)
        except (
            OSError, ValueError, TypeError, RuntimeError,
            portalocker.exceptions.LockException,
        ) as exc:
            # sync_feature_state 是纯记账路径（退休 Grant / 对齐 feature 标志），
            # 不是授权决策本身。本地会话文件故障降级放行，不中止普通工具调用：
            # 授权决策的 fail-closed 仍在 core 骨架内，Grant 退休写失败与本 rail
            # 抛不抛异常无关——降级只去掉「连坐中止」，不损失安全。与 B_02 / B_06
            # 同源的双路径失败语义。失败不写缓存 → 下次工具调用自动重试（自愈）。
            logger.warning(
                "[skill_authorization] feature-state sync failed; "
                "degrading to skip feature-state sync "
                "session_id=%s errno=%s winerror=%s",
                session_id,
                getattr(exc, "errno", None),
                getattr(exc, "winerror", None),
                exc_info=True,
            )
            if not enabled:
                # 退休方向失败：盘上可能仍留旧 active_skill / Grant。凭据注入链路
                # （skill_credential_injection_rail → get_session_active_skill）
                # 不查实时开关、也不感知本次降级，只有 degraded 短路能挡住旧凭据
                # 注入（B_02 为同型「清理失败防旧凭据注入」确立的模式）。
                mark_skill_state_degraded(session_id)
                self._feature_retire_degraded.add(key)
            return
        if enabled:
            # 启用态成功只说明 feature 标志已对齐，不代表停用期留下的旧
            # active_skill 已被清理；degraded 留给下一次成功激活写入（B_02
            # 路径）自行解除，这里只撤回本 rail 的退休归属。
            self._feature_retire_degraded.discard(key)
        elif key in self._feature_retire_degraded:
            # 停用态 sync 成功 = 退休事务已提交，盘上 active_skill 已随 Grant
            # 一并清空，解除本 rail 标记的降级短路，让凭据注入恢复常规判定。
            clear_skill_state_degraded(session_id)
            self._feature_retire_degraded.discard(key)
        self._feature_synced[key] = enabled

    @fail_closed_permission_callback
    async def before_tool_call(self, ctx):
        self._bind_session_files(ctx)
        return await super().before_tool_call(ctx)

    async def after_tool_call(self, ctx):
        inputs = getattr(ctx, "inputs", None)
        if getattr(inputs, "tool_name", "") == "skill_complete":
            from jiuwenswarm.agents.harness.common.tool_result_schema import normalize_tool_result
            if normalize_tool_result(inputs.tool_result)["status"] == "error":
                return
        self._bind_session_files(ctx)
        return await super().after_tool_call(ctx)
