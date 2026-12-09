# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""UserProfileFetcher — 按需拉取云端用户画像概览，原子写本地缓存。

部署形态分流（OFFICE_ACE_DEPLOYMENT）：
* cloud：``GET {endpoint}/v1/core/internal/spaces/{space_id}/memory-user-profile/{actor_id}``
  （api-memory-access-internal.yaml），Bearer 凭据，actor_id=user_id，path 携带 space_id。
* pc：``GET {endpoint}/v1/appapi/memory/user-profile``
  （chat-service-app-api-memory.yaml），Bearer 凭据，用户身份经 ``X-Chat-User-Id`` 请求头传递。

两端响应体一致（``{revision, content, updated_at}``），无 ETag——每次返回最新画像或 404。

降级契约（对齐设计文档"任何失败均不阻断对话"）：
* 200 空正文 / 404 → 按正常同步周期复查；保留旧缓存，无缓存则不注入
* 400/401/403 等异常响应 → 失败冷却 30 秒；保留旧缓存或跳过
* 网络异常 → 指数退避、最多 3 次尝试；失败或超时后冷却 30 秒并降级
* 内容 >256KB → 拒绝写，失败冷却 30 秒，用旧缓存或跳过

模型调用前的等待：有旧缓存时直接用，刷新在后台完成；没有缓存时最多等 1 秒，
等不到就本次不注入，拉取继续在后台进行，之后的调用使用结果。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Literal, Optional
from weakref import WeakValueDictionary

import httpx

from jiuwenswarm.agents.harness.common.memory.external_memory_config import is_cloud_deployment

logger = logging.getLogger(__name__)

# 设计文档约束：画像大小硬上限 256KB
_MAX_CONTENT_BYTES = 256 * 1024
_FAILURE_RETRY_SECONDS = 30.0
# 没有本地缓存时，模型调用前最多等待一次拉取的时间
_COLD_WAIT_SECONDS = 1.0


@dataclass(frozen=True)
class _FetchOutcome:
    """单次检查的局部结果，避免公开 fetch_once 并发调用污染冷却分类。"""

    kind: Literal["ok", "empty", "not_found", "error"]
    content: str | None = None


@dataclass
class _ProfileRefreshState:
    """同一事件循环、画像身份的在途拉取与冷却；随最后一个 fetcher 释放。"""

    task: asyncio.Task | None = None
    wait_until: float = 0.0
    # 上次拉取超过等待上限且未成功：恢复前只在后台重试，不再让模型调用等待
    slow: bool = False
    next_fetch_at: float = 0.0
    content: str | None = None
    # 上次拉取结束时缓存文件的 mtime，用来识别其他同步方之后的更新
    cache_mtime_ns: int | None = None


_refresh_states: WeakValueDictionary[tuple, _ProfileRefreshState] = WeakValueDictionary()


@dataclass
class UserProfileConfig:
    """``memory.office_ace_user_profile`` 配置切片。"""

    enabled: bool
    endpoint: str
    api_key: str
    user_id: str
    fetch_interval_minutes: int = 10
    max_chars: int = 8000
    timeout_seconds: float = 15.0
    space_id: str = ""


def _default_cache_dir(user_id: str) -> Path:
    """``~/.office-claw/users/<userId>/``（与 relay-claw resolveUserConfigDir 对齐）。

    global root 取 ``OFFICE_CLAW_GLOBAL_CONFIG_ROOT``，否则 ``Path.home()``。
    userId 段经 ``urllib.parse.quote`` 编码（对齐 relay-claw encodeUserIdPathSegment）。
    无 userId 时回落到 ``~/.office-claw/`` 全局目录。
    """
    from urllib.parse import quote

    global_root = (os.getenv("OFFICE_CLAW_GLOBAL_CONFIG_ROOT") or "").strip()
    base = Path(global_root) if global_root else Path.home()
    office_claw_dir = base / ".office-claw"
    normalized_uid = (user_id or "").strip()
    if not normalized_uid:
        return office_claw_dir
    return office_claw_dir / "users" / quote(normalized_uid, safe="")


class UserProfileFetcher:
    """按需拉取云端用户画像概览，原子写本地缓存。

    缓存文件（默认）：
      * ``~/.office-claw/users/<userId>/user-profile.md`` — 概览正文

    新鲜度判定读缓存文件 mtime（距上次写 < fetch_interval 即新鲜），无需 meta 边车文件。

    ``fetch_if_needed`` 合并同一画像身份的并发请求；空结果沿用同步周期，
    失败短暂冷却。无后台周期任务。写缓存仍使用 tmp→rename。
    """

    def __init__(
        self,
        config: UserProfileConfig,
        cache_dir: Optional[Path] = None,
    ) -> None:
        self.config = config
        self._cache_dir = cache_dir or _default_cache_dir(config.user_id)
        # 缓存目录生命周期内不变；只做一次字符串规范化，不逐轮解析文件系统。
        self._cache_identity = os.path.normcase(os.path.abspath(self.cache_path))
        self._refresh_state: _ProfileRefreshState | None = None

    # ------------------------------------------------------------------
    # Paths
    # ------------------------------------------------------------------

    @property
    def cache_dir(self) -> Path:
        return self._cache_dir

    @property
    def cache_path(self) -> Path:
        return self._cache_dir / "user-profile.md"

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def fetch_if_needed(self) -> Optional[str]:
        """新鲜缓存直接用；过期缓存先用旧内容并后台刷新；冷缓存限时等待。

        空响应/404 保留既有旧画像降级语义，不用空文件覆盖旧画像。
        身份、部署接口、凭据或缓存目录变化会选择新的刷新状态。
        """
        key = (
            asyncio.get_running_loop(),
            self._build_url(),
            self.config.user_id,
            self.config.space_id,
            self._cache_identity,
            hashlib.sha256(self.config.api_key.encode()).digest(),
        )
        state = _refresh_states.get(key)
        if state is None:
            state = _ProfileRefreshState()
            _refresh_states[key] = state
        self._refresh_state = state

        # 重读文件：另一个 Agent 或 relay 同步可能已经更新。
        content = self.read_cache()
        if content is not None and self.is_cache_fresh():
            return content
        content = self._latest_content(state, content)

        task = state.task
        if task is None or task.done():  # done：任务未启动就被取消
            if monotonic() < state.next_fetch_at:
                return content
            task = state.task = asyncio.create_task(self._refresh(state))
            state.wait_until = monotonic() + (0.0 if state.slow else _COLD_WAIT_SECONDS)
        if content is not None:
            return content

        # 同一次拉取的所有等待者共用一个截止时间；取消等待不取消拉取。
        remaining = state.wait_until - monotonic()
        if remaining > 0:
            await asyncio.wait({task}, timeout=remaining)
            if not task.done():
                state.slow = True
        return self._latest_content(state, self.read_cache())

    def _latest_content(self, state: _ProfileRefreshState, cached: str | None) -> str | None:
        """内存正文只在文件读不到，或拉取后文件没再变过（含写盘失败）时使用。"""
        if state.content is not None and (cached is None or self._cache_mtime_ns() == state.cache_mtime_ns):
            return state.content
        return cached

    def _cache_mtime_ns(self) -> int | None:
        try:
            return self.cache_path.stat().st_mtime_ns
        except OSError:
            return None

    async def _refresh(self, state: _ProfileRefreshState) -> None:
        """执行一次共享拉取并记录冷却。"""
        outcome = _FetchOutcome("error")
        try:
            outcome = await asyncio.wait_for(
                self._fetch_outcome(), timeout=self.config.timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.info("[UserProfileFetcher] fetch timed out (user=%s)", self.config.user_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[UserProfileFetcher] refresh failed (user=%s): %s", self.config.user_id, exc)
        finally:
            # 包含超时/取消；下一轮不能立即重复失败请求。
            failed = outcome.kind == "error"
            state.task = None
            state.content = outcome.content
            state.cache_mtime_ns = self._cache_mtime_ns()
            state.slow = state.slow and failed
            state.next_fetch_at = monotonic() + (
                _FAILURE_RETRY_SECONDS if failed else self._interval_seconds()
            )

    async def fetch_once(self) -> Optional[str]:
        """拉取一次。成功返回画像正文（字符串）；失败返回 None。

        失败含：网络错误、5xx、业务态错误、大小超限。
        任何失败都不抛异常（调用方零阻断），仅记日志。

        部署形态分流（OFFICE_ACE_DEPLOYMENT）：
          * cloud：GET /v1/core/internal/spaces/{space_id}/memory-user-profile/{actor_id}
            （api-memory-access-internal.yaml，path 带 space_id + actor_id=user_id）
          * pc：GET /v1/appapi/memory/user-profile
            （chat-service-app-api-memory.yaml，X-Chat-User-Id 头鉴权）
        """
        outcome = await self._fetch_outcome()
        return outcome.content

    async def _fetch_outcome(self) -> _FetchOutcome:
        """执行一次检查并返回结构化结果，不通过实例可变字段传递状态。"""
        if not self._is_configured():
            return _FetchOutcome("error")

        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Accept": "application/json",
        }
        # pc 端 appapi 用 X-Chat-User-Id 头传递用户身份；cloud 端 internal 用 path actor_id。
        if not is_cloud_deployment():
            headers["X-Chat-User-Id"] = self.config.user_id
            headers["Authorization"] = f"OfficeAceToken {self.config.api_key}"

        url = self._build_url()
        last_err: Optional[str] = None
        # 网络异常最多 3 次尝试，间隔 1s、2s；HTTP 状态交给响应处理器。
        backoff = 1.0
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(
                    trust_env=False,
                    verify=False,
                    timeout=self.config.timeout_seconds,
                ) as client:
                    resp = await client.get(url, headers=headers)
                return self._handle_response(resp)
            except httpx.HTTPError as exc:
                last_err = f"network: {exc}"
                logger.debug(
                    "[UserProfileFetcher] fetch attempt %d failed: %s",
                    attempt + 1,
                    exc,
                )
            except Exception as exc:  # noqa: BLE001
                last_err = f"unexpected: {exc}"
                logger.debug(
                    "[UserProfileFetcher] fetch attempt %d error: %s",
                    attempt + 1,
                    exc,
                )
            if attempt < 2:
                await asyncio.sleep(backoff)
                backoff *= 2

        logger.info(
            "[UserProfileFetcher] fetch failed after retries (user=%s): %s",
            self.config.user_id,
            last_err,
        )
        return _FetchOutcome("error")

    def read_cache(self) -> Optional[str]:
        """同步读缓存文件；空串是有效缓存，不存在/读失败才返回 None。"""
        try:
            if not self.cache_path.exists():
                return None
            content = self.cache_path.read_text(encoding="utf-8")
            return content
        except OSError as exc:
            logger.debug(
                "[UserProfileFetcher] read cache failed (user=%s): %s",
                self.config.user_id,
                exc,
            )
            return None

    def is_cache_fresh(self) -> bool:
        """本地缓存是否新鲜（距上次写入 < fetch_interval）。

        读缓存文件 mtime（``cache_path.stat().st_mtime``）+ ``fetch_interval_minutes`` 判断。
        缓存文件不存在或 mtime 已过 fetch_interval → False。无需 meta 边车文件。
        """
        try:
            mtime = self.cache_path.stat().st_mtime
        except OSError as exc:
            logger.debug(
                "[UserProfileFetcher] stat cache failed (user=%s): %s",
                self.config.user_id,
                exc,
            )
            return False
        elapsed = time.time() - mtime
        return elapsed < self._interval_seconds()

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _interval_seconds(self) -> int:
        """文件新鲜度与正常检查冷却共用同一个周期下限。"""
        return max(1, int(self.config.fetch_interval_minutes)) * 60

    def _is_configured(self) -> bool:
        # cloud 端 internal 接口还需 space_id（path 参数）
        if is_cloud_deployment():
            return bool(
                self.config.endpoint
                and self.config.api_key
                and self.config.user_id
                and self.config.space_id,
            )
        return bool(
            self.config.endpoint
            and self.config.api_key
            and self.config.user_id,
        )

    def _build_url(self) -> str:
        base = self.config.endpoint.rstrip("/")
        if is_cloud_deployment():
            # api-memory-access-internal.yaml：
            # GET /v1/core/internal/spaces/{space_id}/memory-user-profile/{actor_id}
            actor_id = self.config.user_id
            return (
                f"{base}/v1/core/internal/spaces/{self.config.space_id}"
                f"/memory-user-profile/{actor_id}"
            )
        # chat-service-app-api-memory.yaml：GET /v1/appapi/memory/user-profile
        return f"{base}/v1/appapi/memory/user-profile"

    def _handle_response(
        self,
        resp: httpx.Response,
    ) -> _FetchOutcome:
        """处理 D2 响应，明确区分正文、空结果、画像不存在与失败。"""
        # 业务态错误码：画像不存在 / 未开启画像 / 凭据无效
        # 这些是正常业务状态，不计失败，静默不注入
        #   403 = 鉴权失败/未开启画像功能
        #   404 = 画像不存在
        if resp.status_code in (400, 401, 403, 404):
            # 只有明确的“画像不存在”按正常同步周期检查；鉴权等失败短暂冷却。
            logger.info(
                "[UserProfileFetcher] business status %d (user=%s): %s",
                resp.status_code,
                self.config.user_id,
                self._safe_body_snippet(resp),
            )
            return _FetchOutcome("not_found" if resp.status_code == 404 else "error")

        if resp.status_code != 200:
            logger.info(
                "[UserProfileFetcher] unexpected status %d (user=%s)",
                resp.status_code,
                self.config.user_id,
            )
            return _FetchOutcome("error")

        # 200：解析响应体
        body = self._parse_overview_body(resp)
        if body is None:
            return _FetchOutcome("error")

        # 大小硬校验（256KB）
        body_bytes = body.encode("utf-8")
        if len(body_bytes) > _MAX_CONTENT_BYTES:
            logger.warning(
                "[UserProfileFetcher] profile too large: %d bytes > %d (user=%s)",
                len(body_bytes),
                _MAX_CONTENT_BYTES,
                self.config.user_id,
            )
            return _FetchOutcome("error")

        if not body.strip():
            # 已成功检查但暂无画像；不覆盖旧文件，保留既有降级行为。
            logger.info("[UserProfileFetcher] profile empty (user=%s)", self.config.user_id)
            return _FetchOutcome("empty")

        self._write_cache_atomic(body)
        logger.info(
            "[UserProfileFetcher] fetched ok (user=%s, %d chars)",
            self.config.user_id,
            len(body),
        )
        return _FetchOutcome("ok", body)

    def _parse_overview_body(self, resp: httpx.Response) -> Optional[str]:
        """从 D2 响应解析画像正文。

        契约（chat-service-app-api-memory.yaml AppMemoryUserProfile）：
        ``{revision?, content, updated_at?}``
        ``content`` 字段为 markdown 正文。若服务端直接返回 text/plain（非 JSON），
        则整个响应体作为正文（兼容性兜底）。
        """
        try:
            data = resp.json()
        except ValueError:
            # 非 JSON：响应体作为 markdown 正文（兼容兜底）
            text = resp.text
            return text.strip()

        if not isinstance(data, dict):
            return None
        content = data.get("content")
        if not isinstance(content, str):
            logger.info(
                "[UserProfileFetcher] invalid/missing 'content' field (user=%s)",
                self.config.user_id,
            )
            return None
        return content

    def _write_cache_atomic(self, body: str) -> None:
        """tmp→rename 原子写 md。新鲜度由文件 mtime 判定，无需 meta 边车文件。"""
        try:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            self._atomic_write_text(self.cache_path, body)
        except OSError as exc:
            logger.warning(
                "[UserProfileFetcher] write cache failed (user=%s): %s",
                self.config.user_id,
                exc,
            )

    @staticmethod
    def _atomic_write_text(path: Path, text: str) -> None:
        """tmp→rename 原子写，保证读者不会看到半截文件。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=path.name + ".",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    @staticmethod
    def _safe_body_snippet(resp: httpx.Response) -> str:
        """取响应体前 200 字符用于日志（脱敏，不含凭据）。"""
        try:
            text = resp.text[:200]
            return text.replace("\n", " ")
        except Exception:  # noqa: BLE001
            return "<unreadable>"


__all__ = ["UserProfileConfig", "UserProfileFetcher"]
