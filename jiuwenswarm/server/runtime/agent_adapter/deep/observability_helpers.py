"""轨迹可观测性：mode 归一、会话血缘与 iteration 解析。

职责：
- ``_resolve_observability_mode``：把请求 params 写成轨迹 span 用的规范 mode
- ``_resolve_parent_session_id``：解析 chat.send 上报的父会话 id（缺省返回空串 = 未上报）
- ``_run_span_parent_session_kwargs``：parent_session_id 传参的引擎签名兼容降级
- ``_extract_iteration_from_*``：从 chunk / payload 尽力解析 iteration

供 LLM IO trace patch 与 stream 路径共用；无 adapter 状态。
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

from jiuwenswarm.common.mode_matrix import (
    canonicalize_mode_text,
    compose_web_mode,
    deprecate_mode,
    normalize_work_mode,
)

logger = logging.getLogger(__name__)


def _resolve_observability_mode(params: dict[str, Any]) -> str:
    """Return the canonical mode written into trajectory span attributes."""
    raw_mode = params.get("mode", "agent")
    normalized_mode = canonicalize_mode_text(raw_mode)
    work_mode = normalize_work_mode(params.get("work_mode"))
    if work_mode is not None:
        composed_mode = compose_web_mode(normalized_mode, work_mode)
        if composed_mode is not None:
            return str(deprecate_mode(composed_mode[2]))
    return str(deprecate_mode(raw_mode))


def _resolve_parent_session_id(params: dict[str, Any]) -> str:
    """Return the host session id this run was spawned from, if reported.

    OfficeClaw handoff 派发的团队会话会在 params 里带上主会话 id；缺失/非字符串
    一律返回空串（“未上报”），与轨迹侧“属性缺失 = 未上报”的语义一致。
    """
    if not isinstance(params, dict):
        return ""
    raw = params.get("parent_session_id")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return ""


# openjiuwen 的 parent_session_id 参数随配套 agent-core 变更落地；uv.lock 锁定的旧
# rev（以及已发布的 0.1.21）尚无该参数。检测结果按进程缓存，避免每条消息反射签名。
_RUN_SPAN_PARENT_SESSION_SUPPORTED: bool | None = None
_PARENT_SESSION_UNSUPPORTED_WARNED = False


def _open_agent_run_span_supports_parent_session() -> bool:
    """Whether the installed openjiuwen open_agent_run_span accepts parent_session_id."""
    global _RUN_SPAN_PARENT_SESSION_SUPPORTED
    if _RUN_SPAN_PARENT_SESSION_SUPPORTED is not None:
        return _RUN_SPAN_PARENT_SESSION_SUPPORTED
    supported = False
    try:
        from openjiuwen.harness.observability import open_agent_run_span

        supported = "parent_session_id" in inspect.signature(open_agent_run_span).parameters
    except Exception:
        supported = False
    _RUN_SPAN_PARENT_SESSION_SUPPORTED = supported
    return supported


def _run_span_parent_session_kwargs(parent_session_id: str) -> dict[str, str]:
    """Build the parent_session_id kwargs with legacy-engine degradation.

    引擎签名不支持该参数时丢掉它并按进程告警一次，而不是让 chat 主链路抛
    TypeError；降级后“属性缺失 = 未上报”的轨迹语义保持不变，openjiuwen
    升级（配套 MR 合入并刷新依赖）后自动恢复上报。
    """
    global _PARENT_SESSION_UNSUPPORTED_WARNED
    normalized = (parent_session_id or "").strip()
    if not normalized:
        return {}
    if _open_agent_run_span_supports_parent_session():
        return {"parent_session_id": normalized}
    if not _PARENT_SESSION_UNSUPPORTED_WARNED:
        _PARENT_SESSION_UNSUPPORTED_WARNED = True
        logger.warning(
            "openjiuwen open_agent_run_span has no parent_session_id parameter; "
            "run root spans report no session lineage until openjiuwen is upgraded"
        )
    return {}


def _extract_iteration_from_obj(value: Any) -> int | None:
    """Best-effort parse iteration from chunk/payload/dict."""
    if value is None:
        return None
    if isinstance(value, dict):
        for key in ("iteration", "iter", "step", "round"):
            if key in value:
                parsed = _extract_iteration_from_obj(value.get(key))
                if parsed is not None:
                    return parsed
        for key in ("metadata", "meta", "extra", "context"):
            nested = value.get(key)
            if isinstance(nested, dict):
                parsed = _extract_iteration_from_obj(nested)
                if parsed is not None:
                    return parsed
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        raw = value.strip()
        if raw.isdigit():
            return int(raw)
        return None
    return None


def _extract_iteration_from_chunk(chunk: Any) -> int | None:
    """Extract iteration from stream chunk object."""
    for attr in ("iteration", "iter", "step"):
        if hasattr(chunk, attr):
            parsed = _extract_iteration_from_obj(getattr(chunk, attr, None))
            if parsed is not None:
                return parsed
    payload = getattr(chunk, "payload", None)
    return _extract_iteration_from_obj(payload)
