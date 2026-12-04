# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""OfficeAceUserProfileRail -- jiuwenswarm product-side rail.

``before_model_call`` 从本地缓存读取云端用户画像概览，注入
``office_ace_user_profile`` prompt 段。

拉取方式（``UserProfileConfig.background_refresh``）：

* True（默认）：缓存失效时在后台拉取，模型调用前只读缓存，不等网络。
  本地完全没有画像时，第一次模型调用最多等 ``first_wait_seconds``，
  拿不到就本次 invoke 不注入。画像内容在一次 invoke 内保持不变，避免 prompt 前缀中途变化。
* False：旧行为，缓存失效时同步拉取（带超时）。

无论哪种方式，业务态无内容（画像未生成等）在一个 fetch_interval 内不再拉取；
拉取失败按指数退避，离线时不会每轮等到超时（见 ``UserProfileFetcher.refresh_due``）。

本 rail 住在 jiuwenswarm（非 agent-core），与 ProjectMemoryRail 同构。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.rails.office_ace_user_profile.fetcher import (
    UserProfileConfig,
    UserProfileFetcher,
)
from jiuwenswarm.agents.harness.common.rails.office_ace_user_profile.section import (
    SECTION_NAME,
    build_office_ace_user_profile_section,
)
from jiuwenswarm.common.utils import logger

if TYPE_CHECKING:
    from openjiuwen.harness.deep_agent import DeepAgent

# 本次 invoke 还没有确定画像内容
_UNRESOLVED = object()


class OfficeAceUserProfileRail(DeepAgentRail):
    """Inject the cloud-side user profile (memory overview) into the system prompt.

    Loaded source: ``~/.office-claw/users/<userId>/user-profile.md``, written
    by :class:`UserProfileFetcher`.

    Priority 130 — higher than ProjectMemoryRail (120), lower than runtime prompt
    rails, so the user profile sits close to the agent's runtime identity.
    """

    SECTION_PRIORITY = 130

    def __init__(
        self,
        config: UserProfileConfig,
        *,
        cache_dir: Optional[Path] = None,
    ) -> None:
        super().__init__()
        self._fetcher = UserProfileFetcher(config, cache_dir=cache_dir)
        self._system_prompt_builder: Optional[object] = None
        self._refresh_task: Optional[asyncio.Task] = None
        self._invoke_content: object = _UNRESOLVED

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def init(self, agent: "DeepAgent") -> None:
        """绑定 system_prompt_builder。"""
        self._system_prompt_builder = getattr(agent, "system_prompt_builder", None)
        if self._system_prompt_builder is None:
            logger.warning(
                "[OfficeAceUserProfileRail] agent has no system_prompt_builder; "
                "prompt injection disabled",
            )

    def uninit(self, agent: "DeepAgent") -> None:
        """清段，取消未完成的后台拉取。"""
        task = self._refresh_task
        self._refresh_task = None
        if task is not None and not task.done():
            task.cancel()
        if self._system_prompt_builder is not None:
            try:
                self._system_prompt_builder.remove_section(SECTION_NAME)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------
    # Hooks
    # ------------------------------------------------------------------

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        self._invoke_content = _UNRESOLVED
        if self._background_enabled() and self._fetcher.refresh_due():
            self._ensure_refresh_task()

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        self._invoke_content = _UNRESOLVED

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        """Refresh the ``office_ace_user_profile`` section from cache."""
        if self._system_prompt_builder is None:
            return

        if self._background_enabled():
            if self._invoke_content is _UNRESOLVED:
                self._invoke_content = await self._resolve_content_background()
            content = self._invoke_content
        else:
            content = await self._resolve_content_sync()

        self._apply_section(content if isinstance(content, str) else None)

    def _background_enabled(self) -> bool:
        return bool(getattr(self._fetcher.config, "background_refresh", True))

    async def _resolve_content_background(self) -> Optional[str]:
        content = self._fetcher.read_cache()
        if not self._fetcher.refresh_due():
            return content
        task = self._ensure_refresh_task()
        if content is not None:
            return content
        wait_seconds = max(float(getattr(self._fetcher.config, "first_wait_seconds", 0.0)), 0.0)
        if wait_seconds > 0:
            await asyncio.wait({task}, timeout=wait_seconds)
        if task.done() and not task.cancelled():
            return self._fetcher.read_cache()
        return None

    def _ensure_refresh_task(self) -> asyncio.Task:
        task = self._refresh_task
        if task is None or task.done():
            task = asyncio.create_task(self._refresh_in_background())
            self._refresh_task = task
        return task

    async def _refresh_in_background(self) -> None:
        try:
            await asyncio.wait_for(
                self._fetcher.fetch_once(),
                timeout=self._fetcher.config.timeout_seconds,
            )
        except asyncio.TimeoutError:
            self._fetcher.note_failure()
            logger.info(
                "[OfficeAceUserProfileRail] background fetch timed out (user=%s)",
                self._fetcher.config.user_id,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._fetcher.note_failure()
            logger.debug(
                "[OfficeAceUserProfileRail] background fetch failed (user=%s): %s",
                self._fetcher.config.user_id,
                exc,
            )

    async def _resolve_content_sync(self) -> Optional[str]:
        content = self._fetcher.read_cache()
        if not self._fetcher.refresh_due():
            return content
        stale = content
        try:
            content = await asyncio.wait_for(
                self._fetcher.fetch_once(),
                timeout=self._fetcher.config.timeout_seconds,
            )
        except asyncio.TimeoutError:
            self._fetcher.note_failure()
            logger.info(
                "[OfficeAceUserProfileRail] sync fetch timed out (user=%s); "
                "falling back to stale cache",
                self._fetcher.config.user_id,
            )
            content = stale
        except Exception as exc:  # noqa: BLE001
            self._fetcher.note_failure()
            logger.debug(
                "[OfficeAceUserProfileRail] sync fetch failed (user=%s): %s; "
                "falling back to stale cache",
                self._fetcher.config.user_id,
                exc,
            )
            content = stale
        else:
            if content is None and stale is not None:
                # fetch 返回 None（业务态 403/404 等）→ 降级用过期缓存
                content = stale
        return content

    def _apply_section(self, content: Optional[str]) -> None:
        # 总是先移除旧段，让当前状态生效
        try:
            self._system_prompt_builder.remove_section(SECTION_NAME)
        except Exception:  # noqa: BLE001
            pass

        if not content or not content.strip():
            # 无内容 → 零残留（不注入段）
            return

        # 截断到 max_chars
        max_chars = self._fetcher.config.max_chars
        if len(content) > max_chars:
            content = content[:max_chars] + "\n\n[...已截断...]"

        section = build_office_ace_user_profile_section(
            content,
            priority=self.SECTION_PRIORITY,
        )
        if section is not None:
            try:
                self._system_prompt_builder.add_section(section)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[OfficeAceUserProfileRail] add_section failed: %s",
                    exc,
                )


__all__ = ["OfficeAceUserProfileRail"]
