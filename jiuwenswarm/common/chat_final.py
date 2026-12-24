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

# OpenClaw 出站回复信封：模型在「必须给 final 可见回复、却又无可呈现实质内容」的收尾轮
# 可能只输出协议信封本身（[[reply_to_current]] … [[end]]）。这只在信封位于正文两端时
# 剥离，正文中间出现同样标记（例如用户询问其含义）不误伤。
_OUTBOUND_REPLY_LEADING_MARKER = re.compile(r"^\s*\[\[\s*reply_to_current\s*\]\]\s*", re.IGNORECASE)
_OUTBOUND_REPLY_TRAILING_MARKER = re.compile(r"\s*\[\[\s*end\s*\]\]\s*$", re.IGNORECASE)
_MAX_OUTBOUND_ENVELOPE_TOKENS = 4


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


def turn_stalled_fallback_text(lang: str = "zh") -> str:
    """Fixed user-visible error when the turn made no progress for too long."""
    normalized = str(lang or "").strip().lower()
    if normalized.startswith("en"):
        return (
            "This turn made no progress for too long and was stopped automatically. "
            "Files already generated remain available."
        )
    return "本轮长时间无进展，已自动停止。已生成的文件可正常使用。"


def strip_outbound_reply_envelope(content: str) -> str:
    """剥离 OpenClaw 出站回复信封（[[reply_to_current]] … [[end]]）。

    只剥离开头/结尾的协议标记；仅含信封时返回空串。正文中间的标记不误伤。
    """
    if not content or "[[" not in content:
        return content
    stripped = content
    for _ in range(_MAX_OUTBOUND_ENVELOPE_TOKENS):
        nxt = _OUTBOUND_REPLY_LEADING_MARKER.sub("", stripped)
        if nxt == stripped:
            break
        stripped = nxt
    for _ in range(_MAX_OUTBOUND_ENVELOPE_TOKENS):
        nxt = _OUTBOUND_REPLY_TRAILING_MARKER.sub("", stripped)
        if nxt == stripped:
            break
        stripped = nxt
    return "" if not stripped.strip() else stripped


def has_visible_chat_final_text(content: Any) -> bool:
    """final 正文剥离出站协议信封后，是否仍有用户可见文本。"""
    return bool(strip_outbound_reply_envelope(str(content or "")).strip())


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
    # 仅含出站信封的 final 与空串等价：都不含可见正文。有实质正文时原文返回；
    # 否则不得把协议信封当作正文返回或留给 final 上屏（issue #8428）。
    visible_content = strip_outbound_reply_envelope(str(content or ""))
    if visible_content.strip():
        return content
    if has_visible_streamed_text:
        return visible_content
    if not has_reasoning:
        return visible_content
    return reasoning_only_empty_reply_fallback_text(lang)
