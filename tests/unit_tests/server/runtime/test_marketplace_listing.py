# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the shared connector/plugin list query layer."""

from __future__ import annotations

import locale

import pytest

from jiuwenswarm.server.runtime.marketplace.listing import (
    build_category_facets,
    filter_cards,
    normalize_timestamp,
    paginate,
    resolve_category,
    sort_cards,
)


def _card(name: str, **extra):
    return {"package_name": name, "id": name, "display_name": name, **extra}


def test_normalize_timestamp_rejects_non_finite_floats() -> None:
    # json.load accepts NaN/Infinity; one bad manifest must not fail the catalogue.
    assert normalize_timestamp(float("nan")) == 0
    assert normalize_timestamp(float("inf")) == 0
    assert normalize_timestamp(float("-inf")) == 0
    assert normalize_timestamp(1.7e18) == 1_700_000_000_000


def test_normalize_timestamp_parses_numeric_and_iso_strings() -> None:
    # Numeric strings use the numeric magnitude rules, not the mtime fallback.
    assert normalize_timestamp("1734000000") == 1_734_000_000_000
    assert normalize_timestamp("1734000000000") == 1_734_000_000_000
    assert normalize_timestamp("1734000000000000000") == 1_734_000_000_000
    assert normalize_timestamp("2024-01-01T00:00:00Z") == 1_704_067_200_000
    assert normalize_timestamp("2024-01-01T08:00:00+08:00") == 1_704_067_200_000
    assert normalize_timestamp("not-a-time") == 0


def test_paginate_returns_page_metadata_and_caps_page_size() -> None:
    cards = [_card(f"mcp-{index}") for index in range(5)]

    first = paginate(cards, 1, 2)
    assert [item["package_name"] for item in first.items] == ["mcp-0", "mcp-1"]
    assert first.total == 5
    assert first.has_more is True

    last = paginate(cards, 3, 2)
    assert [item["package_name"] for item in last.items] == ["mcp-4"]
    assert last.has_more is False

    # Missing page keeps the legacy full-list behaviour.
    assert len(paginate(cards, None, 2).items) == 5
    # Invalid page size is clamped, not trusted.
    assert paginate(cards, 1, 1000).page_size == 100


def test_sort_cards_orders_by_update_time_and_name() -> None:
    cards = [
        _card("b", display_name="Beta", update_time=100),
        _card("a", display_name="Alpha", update_time=300),
        _card("c", display_name="Gamma", update_time=0),
    ]

    newest = sort_cards(cards, "update_time", "desc")
    assert [item["package_name"] for item in newest] == ["a", "b", "c"]

    oldest = sort_cards(cards, "update_time", "asc")
    assert [item["package_name"] for item in oldest] == ["c", "b", "a"]

    by_name = sort_cards(cards, "name", "asc")
    assert [item["package_name"] for item in by_name] == ["a", "b", "c"]

    # Unknown sort keeps the incoming order untouched.
    assert [item["package_name"] for item in sort_cards(cards, "", "desc")] == ["b", "a", "c"]


def test_sort_cards_orders_by_popularity_metrics() -> None:
    cards = [
        _card("alpha", hot_score=1.5, install_count=9),
        _card("beta", hot_score=8.0, install_count=2),
        _card("gamma"),
    ]

    by_hot = sort_cards(cards, "hot_score", "desc")
    assert [item["package_name"] for item in by_hot] == ["beta", "alpha", "gamma"]

    by_install = sort_cards(cards, "install_count", "desc")
    assert [item["package_name"] for item in by_install] == ["alpha", "beta", "gamma"]


def test_sort_cards_uses_pinyin_order_for_chinese_names() -> None:
    collation = locale.setlocale(locale.LC_COLLATE, None).lower()
    if "zh" not in collation and "chinese" not in collation:
        pytest.skip("zh collation is not available on this host")
    cards = [
        _card("zhineng", display_name="智能助手"),
        _card("jiangkang", display_name="健康生活管家"),
        _card("bangong", display_name="办公套件"),
        _card("feishu", display_name="飞书助手"),
    ]

    by_name = sort_cards(cards, "name", "asc")

    assert [item["display_name"] for item in by_name] == [
        "办公套件",
        "飞书助手",
        "健康生活管家",
        "智能助手",
    ]


def test_filter_cards_supports_sources_query_and_other_bucket() -> None:
    cards = [
        _card("alpha", source="builtin", category="Software Development", tags=["sql"]),
        _card("beta", source="hub", category="Data Science & Research", tags=["spark"]),
        _card("gamma", source="local", category=""),
    ]

    assert [c["package_name"] for c in filter_cards(cards, sources=["hub"])] == ["beta"]
    assert [c["package_name"] for c in filter_cards(cards, query="spark")] == ["beta"]
    assert [c["package_name"] for c in filter_cards(cards, query="SQL")] == ["alpha"]
    assert [
        c["package_name"]
        for c in filter_cards(cards, category=resolve_category("other"))
    ] == ["gamma"]


def test_filter_cards_filters_installed_state() -> None:
    cards = [
        _card("installed", installed=True),
        _card("available", installed=False),
        _card("legacy"),
    ]

    assert [c["package_name"] for c in filter_cards(cards, installed=True)] == ["installed"]
    assert [c["package_name"] for c in filter_cards(cards, installed=False)] == [
        "available",
        "legacy",
    ]
    assert len(filter_cards(cards)) == 3


def test_build_category_facets_counts_empty_label_as_other() -> None:
    cards = [
        _card("a", category="Software Development"),
        _card("b", category="Software Development"),
        _card("c", category=""),
    ]
    assert build_category_facets(cards) == [
        {"category": "Software Development", "count": 2},
        {"category": "", "count": 1},
    ]
