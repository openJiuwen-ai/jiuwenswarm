# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web 搜索结果正文进模型上下文前的 PII/敏感字段脱敏。"""

from __future__ import annotations

from jiuwenswarm.agents.harness.common.tools.web_search.desensitize import (
    desensitize_web_search_text,
)
from jiuwenswarm.agents.harness.common.tools.web_search.response import (
    format_web_search_response,
)
from jiuwenswarm.agents.harness.common.tools.web_search.types import WebSearchRecord


def _rec(title: str, url: str, content: str = "", source: str = "test") -> WebSearchRecord:
    return WebSearchRecord(title=title, url=url, snippet="", content=content, source=source)


def test_masks_email() -> None:
    text = "联系邮箱：zhangsan@example.com，欢迎投递"
    masked = desensitize_web_search_text(text)
    assert "zhangsan@example.com" not in masked
    assert "[邮箱已脱敏]" in masked
    assert "联系邮箱" in masked


def test_masks_mobile() -> None:
    masked = desensitize_web_search_text("联系电话：13800138000")
    assert "13800138000" not in masked
    assert "[手机号已脱敏]" in masked


def test_masks_id_card() -> None:
    masked = desensitize_web_search_text("证件号 110101199001011234")
    assert "110101199001011234" not in masked
    assert "[证件号已脱敏]" in masked


def test_masks_credit_code() -> None:
    masked = desensitize_web_search_text("统一社会信用代码：91510105MAD9MABY46")
    assert "91510105MAD9MABY46" not in masked
    assert "[统一社会信用代码已脱敏]" in masked


def test_masks_political_status() -> None:
    masked = desensitize_web_search_text("政治面貌：无要求")
    assert "无要求" not in masked
    assert "[政治面貌已脱敏]" in masked


def test_masks_legal_representative() -> None:
    masked = desensitize_web_search_text("法定代表人：李沁")
    assert "李沁" not in masked
    assert "[法定代表人已脱敏]" in masked


def test_keeps_normal_job_content() -> None:
    text = "重庆工业设计实习生 2500-3400/月 要求工业设计专业"
    assert desensitize_web_search_text(text) == text


def test_mobile_not_partially_masked_inside_longer_number() -> None:
    """11 位手机号不应误伤 18 位证照号内部的数字段。"""
    masked = desensitize_web_search_text("编号 123456789012345678")
    assert "[手机号已脱敏]" not in masked
    assert "[证件号已脱敏]" in masked


def test_non_string_returns_unchanged() -> None:
    assert desensitize_web_search_text("") == ""
    assert desensitize_web_search_text(None) is None  # type: ignore[arg-type]


def test_response_body_is_desensitized() -> None:
    text = format_web_search_response(
        "工业设计 实习",
        search_mode="default",
        selected_provider="paid:petal",
        quality_passed=True,
        primary_records=[
            _rec(
                "重庆工业设计实习生招聘",
                "https://m.example.com/job/1",
                content="工作职责：协助工业设计项目。联系电话：13800138000，邮箱 hr@example.com",
            )
        ],
        supplementary_records=[],
        primary_answer="",
        providers_tried=["paid:petal(pass)"],
    )
    assert "13800138000" not in text
    assert "hr@example.com" not in text
    assert "[手机号已脱敏]" in text
    assert "[邮箱已脱敏]" in text
    # 结构化字段不脱敏
    assert "https://m.example.com/job/1" in text
    assert "重庆工业设计实习生招聘" in text


def test_response_title_is_desensitized() -> None:
    text = format_web_search_response(
        "销售 招聘",
        search_mode="default",
        selected_provider="paid:petal",
        quality_passed=True,
        primary_records=[
            _rec("急聘销售专员13800138000微信同号高薪", "https://m.example.com/job/2")
        ],
        supplementary_records=[],
        primary_answer="",
        providers_tried=["paid:petal(pass)"],
    )
    assert "13800138000" not in text
    assert "[手机号已脱敏]" in text
    # 标题语义主体保留，URL 不脱敏
    assert "急聘销售专员" in text
    assert "微信同号高薪" in text
    assert "https://m.example.com/job/2" in text


def test_narrative_without_separator_is_not_masked() -> None:
    """零分隔叙述句不应把后文当值吃掉。"""
    text = "本报告分析了法定代表人履职情况与治理结构"
    assert desensitize_web_search_text(text) == text


def test_political_status_narrative_is_not_masked() -> None:
    text = "政治面貌及党籍情况将影响政审结果"
    assert desensitize_web_search_text(text) == text


def test_political_status_cross_line_next_field_not_eaten() -> None:
    """换行后的下一个字段不能被吞进「政治面貌」的值。"""
    masked = desensitize_web_search_text("政治面貌\n学历要求：本科")
    assert "[政治面貌已脱敏]" not in masked
    assert "学历要求" in masked


def test_credit_code_with_wei_or_shi_is_masked() -> None:
    for sep in ("为", "是"):
        masked = desensitize_web_search_text(f"统一社会信用代码{sep}91510105MAD9MABY46，注册于成都")
        assert "91510105MAD9MABY46" not in masked
        assert "[统一社会信用代码已脱敏]" in masked
        assert "注册于成都" in masked


def test_political_status_parenthetical_kept_no_truncation() -> None:
    """值域窄字集应在全角括号处干净停止，不产生截断残尾。"""
    masked = desensitize_web_search_text("政治面貌：中共党员（需开具组织关系证明）")
    assert "[政治面貌已脱敏]" in masked
    assert "中共党员" not in masked
    assert "需开具组织关系证明" in masked


def test_fetch_webpage_content_is_desensitized(monkeypatch) -> None:
    """fetch_webpage 抓取的正文同样要脱敏，避免非 petal 来源回退路径漏脱。"""
    import asyncio

    from jiuwenswarm.agents.harness.common.tools.web_fetch_tools import (
        mcp_fetch_webpage_impl,
    )

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.web_fetch_tools._fetch_webpage_sync",
        lambda url, timeout_seconds: {
            "url": url,
            "status_code": 200,
            "title": "招聘",
            "content": "联系电话：13800138000，邮箱 hr@example.com",
        },
    )
    result = asyncio.run(
        mcp_fetch_webpage_impl(url="https://example.com/job", use_cache=False)
    )
    item = result[0]
    assert item["url"] == "https://example.com/job"
    assert "13800138000" not in item["content"]
    assert "hr@example.com" not in item["content"]
    assert "[手机号已脱敏]" in item["content"]
    assert "[邮箱已脱敏]" in item["content"]
