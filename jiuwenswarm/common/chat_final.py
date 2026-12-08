# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""chat.final 落地协议字段。

前端优先读 final_mode，避免用字符串 includes 启发式折叠整轮：
- patch_segment：覆写当前/匹配分段（工具打断后的默认路径）
- replace_turn：用 final 替换本轮全部助手气泡（需显式声明）
- append：追加新气泡
"""
from __future__ import annotations

import re
from typing import Any, Mapping, MutableMapping

FINAL_MODE_PATCH_SEGMENT = "patch_segment"
FINAL_MODE_REPLACE_TURN = "replace_turn"
FINAL_MODE_APPEND = "append"

# agent-core 在模型流失败 / 取消时会把占位符作为 assistant 消息写入上下文，
# 模型可能把它复述进后续回答。所有最终输出 / 落库边界都整行剥离；
# 仅引用或嵌入 marker 的正常内容不剥离。
SYNTHETIC_ABORT_MARKERS: tuple[str, ...] = (
    "[Request failed with unexpected error]",
    "[Request cancelled by user]",
    "[Request interrupted by an unexpected error]",
)

_SYNTHETIC_MARKER_LINE_RE = re.compile(
    r"^\s*(?:" + "|".join(re.escape(marker) for marker in SYNTHETIC_ABORT_MARKERS) + r")\s*$"
)


def strip_synthetic_markers(text: Any) -> str:
    """Remove whole-line synthetic abort markers from answer text.

    Stripping is line-exact: a line qualifies only when it equals (ignoring
    surrounding whitespace) one of :data:`SYNTHETIC_ABORT_MARKERS`. Genuine
    content that merely mentions a marker stays untouched. Returns the input
    unchanged (same object semantics: a plain str) when nothing matches.
    """
    raw = "" if text is None else str(text)
    if not raw:
        return raw
    lines = raw.split("\n")
    kept = [line for line in lines if not _SYNTHETIC_MARKER_LINE_RE.match(line)]
    if len(kept) == len(lines):
        return raw
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return cleaned


def marker_only_final_error_text(lang: str = "zh") -> str:
    """User-visible message for a final that carried only synthetic markers."""
    normalized = str(lang or "").strip().lower()
    if normalized.startswith("en"):
        return (
            "The previous turn failed at the model gateway; no valid reply was "
            "generated for this round. Please try again."
        )
    return "上一轮模型调用异常，本轮没有生成有效回复，请重试。"


def annotate_chat_final(
    payload: Mapping[str, Any] | None,
    *,
    final_mode: str = FINAL_MODE_PATCH_SEGMENT,
) -> dict[str, Any]:
    """确保 chat.final payload 带 final_mode；已有显式值时不覆盖。"""
    out: dict[str, Any] = dict(payload or {})
    if out.get("event_type") and str(out.get("event_type")).strip() != "chat.final":
        return out
    existing = out.get("final_mode")
    if isinstance(existing, str) and existing.strip():
        return out
    out["final_mode"] = final_mode
    out.setdefault("event_type", "chat.final")
    return out


def ensure_final_mode_inplace(
    payload: MutableMapping[str, Any],
    *,
    final_mode: str = FINAL_MODE_PATCH_SEGMENT,
) -> None:
    """就地写入 final_mode（仅当缺失时）。"""
    if str(payload.get("event_type") or "").strip() not in ("", "chat.final"):
        return
    existing = payload.get("final_mode")
    if isinstance(existing, str) and existing.strip():
        return
    payload["final_mode"] = final_mode


def reasoning_only_empty_reply_fallback_text(lang: str = "zh") -> str:
    """Fixed short user-visible reply when the model only emitted reasoning."""
    normalized = str(lang or "").strip().lower()
    if normalized.startswith("en"):
        return (
            "No visible reply was generated this turn. "
            "If there are tool results above, please rely on them."
        )
    return "本轮未生成可见回复。若上方已有工具结果，请以工具结果为准。"


def fill_reasoning_only_empty_final_content(
    *,
    content: str,
    has_visible_streamed_text: bool,
    has_reasoning: bool,
    lang: str = "zh",
) -> str:
    """Fill empty chat.final content for reasoning-only completions.

    Narrow gate used by both the deep adapter stream-end path and the outer
    facade: never promote chain-of-thought, never override a non-empty final,
    and never fill when this segment already streamed visible ``chat.delta``
    text (empty final is then only a dedup/trailer marker).
    """
    if str(content or "").strip():
        return content
    if has_visible_streamed_text:
        return content
    if not has_reasoning:
        return content
    return reasoning_only_empty_reply_fallback_text(lang)
