# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

from jiuwenswarm.agents.harness.common.tools.web_search.desensitize import (
    desensitize_web_search_text,
)
from jiuwenswarm.agents.harness.common.tools.web_search.types import WebSearchRecord

# 内联正文展示上限，避免超大网页正文撑爆模型上下文
_MAX_DISPLAY_BODY = 6000


def _dedupe_records(records: list[WebSearchRecord]) -> list[WebSearchRecord]:
    seen: set[str] = set()
    out: list[WebSearchRecord] = []
    for rec in records:
        key = (rec.url or "").strip().rstrip("/").lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(rec)
    return out


def _format_records_block(
    heading: str,
    records: list[WebSearchRecord],
    *,
    include_answer: str = "",
) -> list[str]:
    lines = [heading]
    if include_answer.strip():
        lines.extend(["Answer:", desensitize_web_search_text(include_answer.strip()), ""])
    deduped = _dedupe_records(records)
    if not deduped and not include_answer.strip():
        lines.append("(no structured results)")
        return lines
    # petal 已将完整正文(content)内联返回，模型通常无需再 fetch
    lines.append("Hint: 结果已内联展示正文（Content）；仅在正文缺失时才需 fetch_webpage。")
    if any(rec.images for rec in deduped):
        lines.append(
            "Hint: 结果含候选图片；需要真实配图时调用 web_image_search"
            "（Flash 模式为 web_flash 的 images 动作）下载到本地，再用 read_file "
            "或图片工具使用；是否内联为原生图片由模型能力决定。"
        )
    for idx, rec in enumerate(deduped, 1):
        lines.append(f"{idx}. {desensitize_web_search_text(rec.title)}")
        if rec.url:
            lines.append(f"   URL: {rec.url}")
        images = [url for url in (rec.images or []) if url]
        if images:
            lines.append(f"   Images: {' | '.join(images)}")
        # 优先展示完整 content；content 缺失（非 petal 源）时回退 snippet(summary)
        body = (rec.content or "").strip() or (rec.snippet or "").strip()
        if body:
            label = "Content" if (rec.content and rec.content.strip()) else "Snippet"
            # 进上下文前先脱敏，避免网页正文里的手机号/邮箱/证照号/政治面貌等
            # 被模型网关内容审核判为「敏感信息」而 403。
            body = desensitize_web_search_text(body)
            if len(body) > _MAX_DISPLAY_BODY:
                body = body[:_MAX_DISPLAY_BODY] + " ...(body truncated)"
            lines.append(f"   {label}: {body}")
        lines.append(f"   Source: {rec.source}")
    return lines


def format_web_search_response(
    query: str,
    *,
    search_mode: str,
    selected_provider: str,
    quality_passed: bool,
    primary_records: list[WebSearchRecord],
    supplementary_records: list[WebSearchRecord],
    primary_answer: str,
    providers_tried: list[str],
    warning: str | None = None,
) -> str:
    quality_tag = "pass" if quality_passed else "low"
    header = (
        f"[web_search search_mode={search_mode} "
        f"selected={selected_provider} quality={quality_tag}]"
    )
    lines = [header, "", f"Query: {query}", ""]
    if warning:
        lines.append(warning)
        lines.append("")
    lines.extend(
        _format_records_block(
            f"Results ({len(_dedupe_records(primary_records))}):",
            primary_records,
            include_answer=primary_answer,
        )
    )
    supplementary = _dedupe_records(supplementary_records)
    if supplementary:
        lines.extend(["", "---", ""])
        lines.extend(
            _format_records_block("Supplementary (earlier providers):", supplementary)
        )
    lines.extend(["", "---", f"providers_tried: {', '.join(providers_tried)}"])
    return "\n".join(lines)


def format_success_response(
    query: str,
    search_mode: str,
    *,
    provider: str,
    quality_passed: bool,
    records: list[WebSearchRecord],
    answer: str,
    supplementary_records: list[WebSearchRecord] | None = None,
    providers_tried: list[str],
    warning: str | None = None,
) -> str:
    return format_web_search_response(
        query,
        search_mode=search_mode,
        selected_provider=provider,
        quality_passed=quality_passed,
        primary_records=records,
        supplementary_records=supplementary_records or [],
        primary_answer=answer,
        providers_tried=providers_tried,
        warning=warning,
    )
