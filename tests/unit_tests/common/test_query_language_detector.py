# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Query language detector: heuristic cleaning, provider selection, lingua mapping."""

import pytest

from jiuwenswarm.common.i18n import language_detection
from jiuwenswarm.common.i18n.language_detection import (
    HeuristicQueryLanguageDetector,
    LinguaQueryLanguageDetector,
    clean_query_text,
    detect_query_language,
)


@pytest.fixture(autouse=True)
def _reset_detector(monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_QUERY_LANGUAGE_DETECTOR", raising=False)
    language_detection.reset_query_language_detector_for_tests()
    yield
    language_detection.reset_query_language_detector_for_tests()


@pytest.mark.parametrize(
    "text,expected",
    [
        ("这个报错怎么解决 Traceback (most recent call last): ...", "zh"),
        ("把 process_user_request 改成 async def", "zh"),
        ("帮我看下 https://gitcode.com/foo/bar/issues/123 这个问题", "zh"),
        ("帮我 run 一下这个 workflow", "zh"),
        ("继续", "zh"),
        ("Please fix the login bug.", "en"),
        ("Why does 无法连接数据库 show up in the logs?", "en"),
        ("Rename 配置文件 to config and rerun", "en"),
        ("Why does `客户分析` fail in this flow?", "en"),
        ("Error handling is broken in this flow", "en"),
        ("Return the value to the caller", "en"),
        ("ok", None),
        ("fix it", None),
        ("help", None),
        ("1", None),
        ("...!!!", None),
        ("https://gitcode.com/foo/bar/issues/123", None),
        ("process_user_request", None),
        ("def process_user_request(data):\n    return await fetch(url)", None),
        ("Bonjour, comment corriger cette erreur ?", None),
        ("資料を検索してください", None),
    ],
)
def test_heuristic_detector(text, expected):
    detector = HeuristicQueryLanguageDetector()
    assert detector.detect(text) == expected


def test_clean_query_text_strips_code_and_keeps_chinese_next_to_url():
    text = "帮我看下 https://example.com/a/b 这个问题"
    cleaned = clean_query_text(text)
    assert "https://" not in cleaned
    assert "帮我看下" in cleaned
    assert "这个问题" in cleaned


def test_clean_query_text_strips_fenced_code():
    text = "帮我看看这段代码：\n```python\n# 这里是客户分析\nprint('hi')\n```"
    cleaned = clean_query_text(text)
    assert "print" not in cleaned
    assert "客户分析" not in cleaned
    assert "帮我看看" in cleaned


def test_detect_query_language_public_entrypoint():
    assert detect_query_language("Please fix the login bug.") == "en"
    assert detect_query_language("帮我看下这个问题") == "zh"


def test_provider_forced_heuristic(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_QUERY_LANGUAGE_DETECTOR", "heuristic")
    language_detection.reset_query_language_detector_for_tests()
    assert language_detection.query_language_detector_name() == "heuristic"


def test_runtime_failure_falls_back_to_heuristic(monkeypatch):
    class _BrokenDetector:
        name = "lingua"

        def detect(self, _text):
            raise RuntimeError("boom")

        def warmup(self):
            return None

    monkeypatch.setattr(
        language_detection, "_build_detector", lambda: _BrokenDetector()
    )
    language_detection.reset_query_language_detector_for_tests()
    assert detect_query_language("Please fix the login bug.") == "en"


def test_provider_forced_lingua_falls_back_when_unavailable(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_QUERY_LANGUAGE_DETECTOR", "lingua")
    monkeypatch.setattr(language_detection, "lingua_available", lambda: False)
    language_detection.reset_query_language_detector_for_tests()
    assert language_detection.query_language_detector_name() == "heuristic"


class _FakeLanguage:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeLinguaDetector:
    def __init__(self, language: _FakeLanguage | None) -> None:
        self._language = language

    def detect_language_of(self, _text: str):
        return self._language


@pytest.mark.parametrize(
    "language_name,text,expected",
    [
        ("CHINESE", "帮我看下这个问题", "zh"),
        ("ENGLISH", "Please fix the login bug.", "en"),
        ("ENGLISH", "hello world", None),
        ("JAPANESE", "資料を検索してください", None),
        (None, "帮我看下这个问题", None),
    ],
)
def test_lingua_detector_mapping(language_name, text, expected):
    language = _FakeLanguage(language_name) if language_name else None
    detector = LinguaQueryLanguageDetector(
        detector=_FakeLinguaDetector(language),
        min_relative_distance=0.05,
    )
    assert detector.detect(text) == expected
