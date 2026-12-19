# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for interaction option normalisation in the CLI channel."""

from jiuwenswarm.channels.cli.chat import _interaction_options


def test_null_options_yield_no_options():
    assert _interaction_options({"question": "想做什么", "options": None}) == []


def test_missing_options_yield_no_options():
    assert _interaction_options({"question": "想做什么"}) == []


def test_non_list_options_yield_no_options():
    assert _interaction_options({"question": "想做什么", "options": {"a": 1}}) == []
    assert _interaction_options({"question": "想做什么", "options": "allow,reject"}) == []


def test_well_formed_options_are_returned_and_malformed_entries_skipped():
    payload = {
        "question": "选择处理方式",
        "options": [{"label": "允许", "value": "allow"}, "not-a-dict", {"label": "拒绝", "value": "reject"}],
    }

    assert _interaction_options(payload) == [
        {"label": "允许", "value": "allow"},
        {"label": "拒绝", "value": "reject"},
    ]


def test_primary_question_from_questions_list_is_normalized_the_same_way():
    # 调用方优先取 questions[0] 作为 primary，问题里的 options 同样可能为 null。
    primary = {"question": "继续吗", "options": None}

    assert _interaction_options(primary) == []
