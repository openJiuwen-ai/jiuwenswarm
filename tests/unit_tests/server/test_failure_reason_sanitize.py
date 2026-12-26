# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The runtime-failure reason crosses to every front end in one masked line."""

from jiuwenswarm.server.front.admission import _sanitize_failure_reason


def test_absolute_paths_are_masked():
    text = _sanitize_failure_reason(
        "multimodal configuration invalid in /home/user/.jiuwenswarm/config.yaml: bad field"
    )
    assert "/home/user" not in text
    assert "<path>" in text


def test_multiline_reason_is_collapsed():
    text = _sanitize_failure_reason("first line\nsecond\tline")
    assert "\n" not in text and "\t" not in text
    assert text == "first line second line"


def test_reason_is_bounded():
    text = _sanitize_failure_reason("x" * 500)
    assert len(text) <= 200
