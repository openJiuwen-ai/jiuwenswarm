# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Tool-text i18n: normalize + catalog + t()."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from jiuwenswarm.common.i18n import (
    normalize_preferred_language,
    t,
    try_normalize_preferred_language,
)
from jiuwenswarm.common.i18n import translate as translate_mod
from jiuwenswarm.enterprise.config import preferred_language as pref


_CATALOG_DIR = (
    Path(__file__).resolve().parents[3]
    / "jiuwenswarm"
    / "common"
    / "i18n"
    / "catalog"
)
_PLACEHOLDER_RE = re.compile(r"\{([^{}]+)\}")


@pytest.fixture(autouse=True)
def _reset_catalog_cache():
    translate_mod.reset_catalog_cache_for_tests()
    yield
    translate_mod.reset_catalog_cache_for_tests()


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, "en"),
        ("", "en"),
        ("  ", "en"),
        ("fr", "en"),
        ("invalid", "en"),
        ("zh", "zh"),
        ("ZH", "zh"),
        ("cn", "zh"),
        ("zh-CN", "zh"),
        ("zh_cn", "zh"),
        ("en", "en"),
        ("EN", "en"),
        ("en-US", "en"),
        ("en_us", "en"),
    ],
)
def test_normalize_preferred_language(raw, expected):
    assert normalize_preferred_language(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, None),
        ("", None),
        ("fr", None),
        ("zh", "zh"),
        ("cn", "zh"),
        ("zh-CN", "zh"),
        ("en-US", "en"),
    ],
)
def test_try_normalize_preferred_language(raw, expected):
    assert try_normalize_preferred_language(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [None, "", "fr", "zh", "cn", "zh-CN", "en", "en-US"],
)
def test_preferred_language_normalize_matches_shared(raw):
    assert pref._normalize(raw) == try_normalize_preferred_language(raw)


def test_catalog_keys_and_placeholders_match():
    en = yaml.safe_load((_CATALOG_DIR / "en.yaml").read_text(encoding="utf-8"))
    zh = yaml.safe_load((_CATALOG_DIR / "zh.yaml").read_text(encoding="utf-8"))
    assert set(en) == set(zh)
    for key in en:
        en_params = set(_PLACEHOLDER_RE.findall(en[key]))
        zh_params = set(_PLACEHOLDER_RE.findall(zh[key]))
        assert en_params == zh_params, key


def test_t_literal_ids_exist_in_both_catalogs():
    en = yaml.safe_load((_CATALOG_DIR / "en.yaml").read_text(encoding="utf-8"))
    zh = yaml.safe_load((_CATALOG_DIR / "zh.yaml").read_text(encoding="utf-8"))
    for message_id in (
        "tools.send_file.none",
        "tools.send_file.sent",
        "tools.memory.group_write_forbidden",
        "tools.multi_session.empty",
        "tools.cron.proactive_cannot_delete",
    ):
        assert message_id in en
        assert message_id in zh
        assert t(message_id, language="en") == en[message_id]
        assert t(message_id, language="zh") == zh[message_id]


def test_t_missing_param_keeps_placeholder():
    text = t("tools.send_file.submit_failed", language="en")
    assert "{error}" in text


def test_t_param_braces_are_literal():
    text = t(
        "tools.send_file.submit_failed",
        language="en",
        error="boom {nested}",
    )
    assert "boom {nested}" in text
    assert "{error}" not in text


def test_t_param_value_does_not_expand_other_placeholders(monkeypatch):
    catalogs = {
        "en": {"demo.two": "{first} / {second}"},
        "zh": {},
    }
    monkeypatch.setattr(translate_mod, "_CATALOGS", catalogs)
    assert (
        t("demo.two", language="en", first="{second}", second="B")
        == "{second} / B"
    )
    assert (
        t("demo.two", language="en", first="A", second="{first}")
        == "A / {first}"
    )


def test_t_missing_zh_falls_back_to_en(monkeypatch):
    catalogs = {
        "en": {"tools.send_file.none": "No files to send"},
        "zh": {},
    }
    monkeypatch.setattr(translate_mod, "_CATALOGS", catalogs)
    assert t("tools.send_file.none", language="zh") == "No files to send"


def test_t_missing_both_returns_id(monkeypatch):
    monkeypatch.setattr(translate_mod, "_CATALOGS", {"en": {}, "zh": {}})
    assert t("tools.unknown.id", language="en") == "tools.unknown.id"


def test_t_without_language_defaults_to_en():
    text = t("tools.send_file.none")
    assert text == "No files to send"
    assert not any("\u4e00" <= ch <= "\u9fff" for ch in text)


def test_resolved_ui_language_falls_back_to_yaml_then_en(monkeypatch):
    from jiuwenswarm.common.i18n import resolved_ui_language

    monkeypatch.setattr(translate_mod, "_ui_language_provider", None)
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {"preferred_language": "zh"},
    )
    assert resolved_ui_language() == "zh"

    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {},
    )
    assert resolved_ui_language() == "en"


def test_t_with_resolved_preferred_language_follows_memo(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: True,
    )
    monkeypatch.setattr(pref, "_yaml_or_en", lambda: "en")
    with pref.bind_preferred_language_memo(user_id="alice", language="zh"):
        text = t(
            "tools.send_file.none",
            language=pref.resolve_preferred_language(),
        )
    assert "没有可发送的文件" in text


def test_send_file_en_has_no_chinese():
    text = t("tools.send_file.all_missing", language="en")
    assert not any("\u4e00" <= ch <= "\u9fff" for ch in text)
    assert "none of the files exist" in text.lower()


def test_send_file_zh_matches_design_template():
    assert t("tools.send_file.duplicate_skipped", language="zh") == (
        "文件已在本次会话发送过，跳过重复投递："
    )


# ---------------------------------------------------------------------------
# detect_query_language：会话语言跟随 query 的检测
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Please immediately use Swarmflow to perform a demo.", "en"),
        ("请立即使用 Swarmflow 执行一次端到端演示。", "zh"),
        ("mixed: 这是一段以中文为主、夹带 Swarmflow/run_id 的 query", "zh"),
        ("mostly english with 一个两个词 sprinkled in", "en"),
        ("911", None),
        ("...!!!", None),
        ("", None),
        (None, None),
        (123, None),
    ],
)
def test_detect_query_language(text, expected):
    from jiuwenswarm.common.i18n import detect_query_language

    assert detect_query_language(text) == expected


def test_detect_query_language_technical_identifiers_stay_english():
    """英文 query 里夹带中文产品名等少量 CJK 不翻转判定（阈值 25%）。"""
    from jiuwenswarm.common.i18n import detect_query_language

    # 必须真的含少量 CJK，否则测不到阈值逻辑（旧样本不含任何 CJK，属假绿）。
    text = "Please run the 客户分析流程 workflow and report the result."
    assert any("\u4e00" <= ch <= "\u9fff" for ch in text)
    assert detect_query_language(text) == "en"


# 56 letters: long enough, and at least five times a 4-character CJK instruction.
_LONG_LATIN = "Please summarize the attached weather report in full detail today"
_EN_INSTRUCTION_ZH_MATERIAL = "analysis this text" + ("雨" * 116)


def test_instruction_span_ignores_pasted_material():
    """长中文材料整段仍判 zh；切出的英文指令才判 en。"""
    from jiuwenswarm.common.i18n import detect_query_language, instruction_span_for_detection

    assert detect_query_language(_EN_INSTRUCTION_ZH_MATERIAL) == "zh"
    assert instruction_span_for_detection(_EN_INSTRUCTION_ZH_MATERIAL) == "analysis this text"
    assert detect_query_language("analysis this text") == "en"


@pytest.mark.parametrize(
    ("text", "span"),
    [
        ("分析一下 " + _LONG_LATIN, "分析一下"),
        ("explain 国际化", "explain"),
        ("请立即使用 Swarmflow 执行演示", "请立即使用 Swarmflow 执行演示"),
        ("OK 好", "OK 好"),
        ("好 " + _LONG_LATIN, "好 " + _LONG_LATIN),
    ],
)
def test_instruction_span_for_detection(text, span):
    from jiuwenswarm.common.i18n import instruction_span_for_detection

    assert instruction_span_for_detection(text) == span
