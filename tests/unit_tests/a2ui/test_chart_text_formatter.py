# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression coverage for bounded Chart text summaries on fallback paths."""

from __future__ import annotations

import json

import pytest


LITERAL_CHART_MESSAGES = [
    {"beginRendering": {"surfaceId": "sales", "root": "root"}},
    {
        "surfaceUpdate": {
            "surfaceId": "sales",
            "components": [
                {
                    "id": "root",
                    "component": {
                        "Chart": {
                            "type": "line",
                            "title": {"literalString": "Weekly sales trend"},
                            "categories": {
                                "literalArray": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
                            },
                            "series": {
                                "literalArray": [
                                    {"name": "2025", "data": [1, 2, 3, 4, 5, 6, 7]},
                                    {"name": "2026", "data": [7, 6, 5, 4, 3, 2, 1]},
                                ]
                            },
                            "height": 320,
                        }
                    },
                }
            ],
        }
    },
]

BOUND_CHART_MESSAGES = [
    {"beginRendering": {"surfaceId": "bound", "root": "root"}},
    {
        "surfaceUpdate": {
            "surfaceId": "bound",
            "components": [
                {
                    "id": "root",
                    "component": {
                        "Chart": {
                            "type": "column",
                            "categories": {"path": "/chart/categories"},
                            "series": {"path": "/chart/series"},
                        }
                    },
                }
            ],
        }
    },
    {
        "dataModelUpdate": {
            "surfaceId": "bound",
            "path": "/",
            "contents": [
                {
                    "key": "chart",
                    "valueMap": [
                        {
                            "key": "categories",
                            "valueMap": [{"key": "0", "valueString": "A"}],
                        },
                        {
                            "key": "series",
                            "valueMap": [
                                {
                                    "key": "0",
                                    "valueMap": [
                                        {"key": "name", "valueString": "S"},
                                        {
                                            "key": "data",
                                            "valueMap": [
                                                {"key": "0", "valueNumber": 1}
                                            ],
                                        },
                                    ],
                                }
                            ],
                        },
                    ],
                }
            ],
        }
    },
]


def _tagged(messages: list[dict]) -> str:
    return "<a2ui-json>\n" + json.dumps(messages, ensure_ascii=False, indent=2) + "\n</a2ui-json>"


def test_chart_summary_for_non_web_channel():
    from jiuwenswarm.server.runtime.a2ui.protocol import format_content_for_channel

    content = "intro text\n" + _tagged(LITERAL_CHART_MESSAGES) + "\noutro text"
    result = format_content_for_channel(content, "lark")

    assert "<a2ui-json>" not in result
    assert "intro text" in result
    assert "outro text" in result
    assert "Chart (line): Weekly sales trend" in result
    assert "categories (7): Mon, Tue, Wed, Thu, Fri, Sat, Sun" in result
    assert "series (2): 2025 [1, 2, 3, 4, 5, 6, 7], 2026 [7, 6, 5, 4, 3, 2, 1]" in result
    assert "total points: 14" in result


def test_chart_summary_web_channel_passthrough():
    from jiuwenswarm.server.runtime.a2ui.protocol import format_content_for_channel

    content = _tagged(LITERAL_CHART_MESSAGES)
    assert format_content_for_channel(content, "web") == content


def test_summary_tolerates_malformed_message_payloads():
    from jiuwenswarm.server.runtime.a2ui.protocol import format_content_for_channel

    # Raw payloads bypass schema validation, so the summarizer must guard the
    # nested shapes instead of leaking AttributeError into publication paths.
    malformed_payloads = [
        '{"surfaceUpdate": null}',
        '{"beginRendering": null}',
        '{"dataModelUpdate": null}',
        '{"deleteSurface": null}',
        '{"surfaceUpdate": "oops"}',
    ]
    for payload in malformed_payloads:
        result = format_content_for_channel(payload, "group")
        assert isinstance(result, str)

    assert format_content_for_channel('{"surfaceUpdate": null}', "group") == ""
    assert (
        format_content_for_channel('{"deleteSurface": null}', "group")
        == "A2UI surface deleted: default"
    )


def test_summary_quotes_a2ui_looking_literal_text_to_stay_idempotent():
    from jiuwenswarm.server.runtime.a2ui.protocol import format_content_for_channel

    # A Text literal that itself parses as an A2UI message must not be
    # re-degraded on a second pass: the group publication path can format the
    # same content more than once and compares the results.
    messages = [
        {
            "surfaceUpdate": {
                "surfaceId": "s",
                "components": [
                    {
                        "id": "t",
                        "component": {
                            "Text": {
                                "text": {
                                    "literalString": '{"deleteSurface":{"surfaceId":"s"}}'
                                }
                            }
                        },
                    }
                ],
            }
        }
    ]
    first = format_content_for_channel(json.dumps(messages), "group")
    assert first == '"{"deleteSurface":{"surfaceId":"s"}}"'
    assert format_content_for_channel(first, "group") == first

    chart_first = format_content_for_channel(json.dumps(LITERAL_CHART_MESSAGES), "group")
    assert format_content_for_channel(chart_first, "group") == chart_first


def test_chart_summary_for_path_bound_chart():
    from jiuwenswarm.server.runtime.a2ui.protocol import format_content_for_channel

    result = format_content_for_channel(_tagged(BOUND_CHART_MESSAGES), "feishu")

    assert "Chart (column)" in result
    assert "categories bound to /chart/categories" in result
    assert "series bound to /chart/series" in result


def test_chart_summary_shows_bounded_data_samples_with_negative_and_decimal_values():
    from jiuwenswarm.server.runtime.a2ui.protocol import format_content_for_channel

    messages = [
        {"beginRendering": {"surfaceId": "samples", "root": "root"}},
        {
            "surfaceUpdate": {
                "surfaceId": "samples",
                "components": [
                    {
                        "id": "root",
                        "component": {
                            "Chart": {
                                "type": "column",
                                "categories": {
                                    "literalArray": [f"day-{index}" for index in range(10)]
                                },
                                "series": {
                                    "literalArray": [
                                        {
                                            "name": "delta",
                                            "data": [-1.5, 0, 2.75, -400, 5, 6.125, 7, 8, 9, 10],
                                        }
                                    ]
                                },
                            }
                        },
                    }
                ],
            }
        },
    ]
    result = format_content_for_channel(
        json.dumps(messages, ensure_ascii=False), "lark"
    )

    # Category sample keeps the count and truncates the labels with an ellipsis.
    assert "categories (10): day-0, day-1, day-2, day-3, day-4, day-5, day-6, day-7, ..." in result
    # Data sample keeps negative and decimal values, truncated after 8 values.
    assert "delta [-1.5, 0, 2.75, -400, 5, 6.125, 7, 8, ...]" in result
    # Point counts are computed across all literal series, not just the sample.
    assert "total points: 10" in result


def test_chart_summary_counts_points_across_all_series_beyond_sample():
    from jiuwenswarm.server.runtime.a2ui.protocol import format_content_for_channel

    messages = [
        {"beginRendering": {"surfaceId": "many", "root": "root"}},
        {
            "surfaceUpdate": {
                "surfaceId": "many",
                "components": [
                    {
                        "id": "root",
                        "component": {
                            "Chart": {
                                "type": "line",
                                "categories": {"literalArray": ["a", "b"]},
                                "series": {
                                    "literalArray": [
                                        {"name": f"S{index}", "data": [1, 2]}
                                        for index in range(12)
                                    ]
                                },
                            }
                        },
                    }
                ],
            }
        },
    ]
    result = format_content_for_channel(
        json.dumps(messages, ensure_ascii=False), "lark"
    )

    assert "series (12)" in result
    assert "S11" not in result
    assert "..." in result
    assert "total points: 24" in result


def test_chart_summary_is_bounded_for_unvalidated_content():
    from jiuwenswarm.server.runtime.a2ui.protocol import format_content_for_channel

    oversized = [
        {"beginRendering": {"surfaceId": "big", "root": "root"}},
        {
            "surfaceUpdate": {
                "surfaceId": "big",
                "components": [
                    {
                        "id": "root",
                        "component": {
                            "Chart": {
                                "type": "bar",
                                "title": {"literalString": "T" * 500},
                                "categories": {"literalArray": ["a", "b"]},
                                "series": {
                                    "literalArray": [
                                        {"name": f"series-{index}-{'n' * 200}", "data": [1, 2]}
                                        for index in range(12)
                                    ]
                                },
                            }
                        },
                    }
                ],
            }
        },
    ]
    # Untagged raw JSON skips response validation, so the formatter itself must
    # stay bounded even for content that would fail chart validation.
    result = format_content_for_channel(
        json.dumps(oversized, ensure_ascii=False), "lark"
    )

    assert "T" * 300 not in result
    assert "n" * 200 not in result
    assert "series (12)" in result
    assert "..." in result
    assert "total points: 24" in result
    for line in result.splitlines():
        assert len(line) <= 243


def test_invalid_json_block_with_chart_strips_to_plain_text():
    from jiuwenswarm.server.runtime.a2ui.protocol import format_content_for_channel

    content = 'before\n<a2ui-json>\n[{"beginRendering": broken\n</a2ui-json>\nafter'
    result = format_content_for_channel(content, "lark")

    assert "<a2ui-json>" not in result
    assert "before" in result
    assert "after" in result
    assert "Chart" not in result


def test_unterminated_tag_block_degrades_without_leaking_content():
    from jiuwenswarm.server.runtime.a2ui.protocol import format_content_for_channel

    content = (
        "intro\n<a2ui-json>\n" + json.dumps(LITERAL_CHART_MESSAGES, ensure_ascii=False)
    )
    # The unterminated block validates, but the tagged parser cannot recover it;
    # the formatter must degrade safely instead of leaking raw JSON.
    result = format_content_for_channel(content, "lark")

    assert result == ""


def test_split_a2ui_tag_is_treated_as_plain_text():
    from jiuwenswarm.server.runtime.a2ui.protocol import format_content_for_channel

    content = (
        "prefix <a2ui-jso n> "
        + json.dumps(LITERAL_CHART_MESSAGES, ensure_ascii=False)
        + " suffix"
    )
    result = format_content_for_channel(content, "lark")

    assert result == content


@pytest.mark.asyncio
async def test_chart_timeout_fallback_contains_bounded_summary(monkeypatch):
    from jiuwenswarm.server.runtime.a2ui.runtime import response_finalization

    monkeypatch.setattr(response_finalization, "_A2UI_FINALIZATION_TIMEOUT_SECONDS", 0.01)

    async def slow_finalizer(*args, **kwargs):
        import asyncio

        await asyncio.sleep(1)

    monkeypatch.setattr(
        response_finalization.A2UIResponseFinalizer, "finalize_result", slow_finalizer
    )

    raw_json_content = json.dumps(LITERAL_CHART_MESSAGES, ensure_ascii=False)
    result = await response_finalization.finalize_a2ui_assistant_content(
        raw_json_content,
        user_query="show the sales trend",
        request_id="req-chart-timeout",
        repair_call=None,
        a2ui_enabled=True,
    )

    assert "Chart (line): Weekly sales trend" in result
    assert "total points: 14" in result


@pytest.mark.asyncio
async def test_chart_repair_prompt_uses_same_chart_catalog():
    from types import SimpleNamespace

    from jiuwenswarm.server.runtime.a2ui.runtime.response_finalization import (
        finalize_a2ui_assistant_content,
    )

    repair_prompts: list[str] = []

    async def repair_call(prompt: str):
        repair_prompts.append(prompt)
        return SimpleNamespace(content="still invalid")

    invalid_chart_response = (
        "<a2ui-json>\n"
        + json.dumps(
            [
                {"beginRendering": {"surfaceId": "s", "root": "root"}},
                {
                    "surfaceUpdate": {
                        "surfaceId": "s",
                        "components": [
                            {
                                "id": "root",
                                "component": {
                                    "Chart": {
                                        "type": "line",
                                        "categories": {"literalArray": ["a", "b"]},
                                        "series": {
                                            "literalArray": [{"name": "S", "data": [1]}]
                                        },
                                    }
                                },
                            }
                        ],
                    }
                },
            ]
        )
        + "\n</a2ui-json>"
    )

    result = await finalize_a2ui_assistant_content(
        invalid_chart_response,
        user_query="draw a chart",
        request_id="req-chart-repair",
        repair_call=repair_call,
        a2ui_enabled=True,
    )

    assert len(repair_prompts) == 2
    for prompt in repair_prompts:
        assert '"Chart"' in prompt
        assert '"categories"' in prompt
    assert "lengths must match" in repair_prompts[0]
    assert "<a2ui-json>" not in result
