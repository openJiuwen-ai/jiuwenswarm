# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for the log masking engine and its rule helpers.

These tests pin the masking contract. They do not call a database or a network
service. Each test uses the local rule list or monkeypatches the enterprise
switch, so the suite stays fast and repeatable.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from jiuwenswarm.infrastructure import config as config_mod
from jiuwenswarm.infrastructure.log_masking import engine as engine_mod
from jiuwenswarm.infrastructure.log_masking.engine import (
    DEFAULT_REPLACEMENT,
    CompiledMaskingRule,
    LogMaskingEngine,
    normalize_replacement,
    normalize_rule_id,
    normalize_source,
    validate_pattern,
    validate_pattern_structure,
)
from jiuwenswarm.infrastructure.utils import fingerprint, masked_with_fp


@pytest.fixture(autouse=True)
def _reset_singleton(monkeypatch: pytest.MonkeyPatch):
    """Keep the process-wide singleton from leaking across tests."""
    monkeypatch.setattr(config_mod.settings, "log_masking_enabled", True)
    LogMaskingEngine.reset_for_tests()
    yield
    LogMaskingEngine.reset_for_tests()


@pytest.fixture
def engine() -> LogMaskingEngine:
    return LogMaskingEngine()


def _builtin_rule_ids() -> list[str]:
    return [rule.rule_id for rule in LogMaskingEngine.compiled_default_rules()]


def test_sanitize_keeps_empty_and_plain_text(engine: LogMaskingEngine) -> None:
    assert engine.sanitize("") == ""
    assert engine.sanitize("no sensitive data") == "no sensitive data"


def test_masks_data_uri_image(engine: LogMaskingEngine) -> None:
    masked = engine.sanitize("img data:image/png;base64,iVBORw0KGgo=")

    assert masked == "img data:image/*;base64,******"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("contact: user@example.com", "user@example.com"),
        ("phone: 13800138000", "13800138000"),
        ("id 110101199003078431", "110101199003078431"),
    ],
)
def test_masks_pii(engine: LogMaskingEngine, text: str, secret: str) -> None:
    masked = engine.sanitize(text)

    assert secret not in masked
    assert DEFAULT_REPLACEMENT in masked


def test_masks_sensitive_kv_with_fingerprint(engine: LogMaskingEngine) -> None:
    masked = engine.sanitize("password=mySecret")

    assert masked == f"password={DEFAULT_REPLACEMENT}(fp:{fingerprint('mySecret')})"


def test_sensitive_kv_keeps_json_structure_value(engine: LogMaskingEngine) -> None:
    """A JSON opening brace must not be treated as the credential value."""
    assert engine.sanitize("credentials: {") == "credentials: {"


def test_already_masked_value_is_not_masked_again(engine: LogMaskingEngine) -> None:
    already = f"{DEFAULT_REPLACEMENT}(fp:deadbeef)"

    assert engine.sanitize(f"password={already}") == f"password={already}"


def test_sensitive_kv_fast_path_keeps_token_like_field_names(
    engine: LogMaskingEngine,
) -> None:
    """``tokens_used`` must not trigger the sensitive KV rule."""
    assert engine.sanitize("tokens_used=5") == "tokens_used=5"


def test_truncates_oversized_text_before_masking(engine: LogMaskingEngine) -> None:
    oversized = "x" * (engine_mod._MAX_SANITIZE_TEXT_LEN + 1024)

    masked = LogMaskingEngine(rules=[]).sanitize(oversized)

    assert len(masked) == engine_mod._MAX_SANITIZE_TEXT_LEN


def test_global_switch_disables_masking(
    engine: LogMaskingEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config_mod.settings, "log_masking_enabled", False)

    assert engine.sanitize("password=secret") == "password=secret"


def test_custom_static_replacement_rule() -> None:
    rule = CompiledMaskingRule(
        rule_id="custom_static",
        pattern=re.compile("secret"),
        replacement="[redacted]",
    )
    engine = LogMaskingEngine(rules=[rule])

    assert engine.sanitize("a secret b") == "a [redacted] b"


def test_custom_fingerprint_rule_keeps_capture_prefix() -> None:
    rule = CompiledMaskingRule(
        rule_id="custom_fp",
        pattern=re.compile(r"(secret=)(\w+)"),
        replacement="",
        with_fingerprint=True,
    )
    engine = LogMaskingEngine(rules=[rule])

    masked = engine.sanitize("secret=abc")

    assert masked == f"secret={DEFAULT_REPLACEMENT}(fp:{fingerprint('abc')})"


def test_rules_apply_in_list_order() -> None:
    first = CompiledMaskingRule("first", re.compile("x"), "1")
    second = CompiledMaskingRule("second", re.compile("1"), "2")
    engine = LogMaskingEngine(rules=[first, second])

    assert engine.sanitize("x") == "2"


def test_get_instance_returns_singleton_until_reset() -> None:
    first = LogMaskingEngine.get_instance()
    second = LogMaskingEngine.get_instance()

    assert first is second

    LogMaskingEngine.reset_for_tests()

    assert LogMaskingEngine.get_instance() is not first


def test_rules_property_returns_independent_copy() -> None:
    rule = CompiledMaskingRule("only", re.compile("x"), "y")
    engine = LogMaskingEngine(rules=[rule])

    snapshot = engine.rules
    snapshot.clear()

    assert [item.rule_id for item in engine.rules] == ["only"]


def test_compile_masking_rows_orders_by_priority_and_skips_invalid_rows() -> None:
    rows = [
        {
            "rule_id": "r-low",
            "pattern": "low",
            "replacement": "L",
            "priority": 20,
            "enabled": True,
        },
        {
            "rule_id": "r-high",
            "pattern": "high",
            "replacement": "H",
            "priority": 5,
            "enabled": True,
        },
        {
            "rule_id": "r-disabled",
            "pattern": "off",
            "replacement": "O",
            "priority": 1,
            "enabled": False,
        },
        {"rule_id": "r-redos", "pattern": "(.*)*", "priority": 2, "enabled": True},
        {"rule_id": "", "pattern": "x", "priority": 3, "enabled": True},
    ]

    compiled = LogMaskingEngine.compile_masking_rows(rows)

    assert [rule.rule_id for rule in compiled] == ["r-high", "r-low"]
    assert [rule.replacement for rule in compiled] == ["H", "L"]


def test_compile_masking_rows_prefers_recent_rule_on_same_priority() -> None:
    rows = [
        {
            "rule_id": "old",
            "pattern": "a",
            "priority": 10,
            "updated_at": "2024-01-01T00:00:00Z",
            "enabled": True,
        },
        {
            "rule_id": "new",
            "pattern": "b",
            "priority": 10,
            "updated_at": "2025-01-01T00:00:00Z",
            "enabled": True,
        },
    ]

    compiled = LogMaskingEngine.compile_masking_rows(rows)

    assert [rule.rule_id for rule in compiled] == ["new", "old"]


@pytest.mark.parametrize("rows", [None, []])
def test_compile_masking_rows_returns_empty_for_no_rows(rows) -> None:
    assert LogMaskingEngine.compile_masking_rows(rows) == []


def test_reload_from_rows_community_falls_back_to_builtin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_mod, "is_enterprise", lambda: False)

    LogMaskingEngine.reload_from_rows([])

    assert [rule.rule_id for rule in LogMaskingEngine.get_instance().rules] == (
        _builtin_rule_ids()
    )


def test_reload_from_rows_community_uses_valid_custom_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_mod, "is_enterprise", lambda: False)
    rows = [
        {
            "rule_id": "custom",
            "pattern": "ZZZ",
            "replacement": "X",
            "priority": 1,
            "enabled": True,
        }
    ]

    LogMaskingEngine.reload_from_rows(rows)

    assert [rule.rule_id for rule in LogMaskingEngine.get_instance().rules] == [
        "custom"
    ]


def test_reload_from_rows_community_falls_back_when_all_rows_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_mod, "is_enterprise", lambda: False)

    LogMaskingEngine.reload_from_rows([{"rule_id": "bad", "pattern": "("}])

    assert [rule.rule_id for rule in LogMaskingEngine.get_instance().rules] == (
        _builtin_rule_ids()
    )


def test_reload_from_rows_marks_db_authoritative() -> None:
    LogMaskingEngine.reload_from_rows([], db_authoritative=True)

    assert LogMaskingEngine.get_instance().uses_external_rules is True


def test_reload_from_rows_enterprise_without_rows_keeps_builtin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_mod, "is_enterprise", lambda: True)

    LogMaskingEngine.reload_from_rows([])

    assert [rule.rule_id for rule in LogMaskingEngine.get_instance().rules] == (
        _builtin_rule_ids()
    )


def test_compile_masking_rows_orders_datetime_updated_at() -> None:
    rows = [
        {
            "rule_id": "aware",
            "pattern": "a",
            "priority": 10,
            "updated_at": datetime(2025, 1, 1, tzinfo=timezone.utc),
            "enabled": True,
        },
        {
            "rule_id": "naive_str",
            "pattern": "d",
            "priority": 10,
            "updated_at": "2024-06-01T00:00:00",
            "enabled": True,
        },
        {
            "rule_id": "naive",
            "pattern": "b",
            "priority": 10,
            "updated_at": datetime(2024, 1, 1),
            "enabled": True,
        },
        {
            "rule_id": "blank",
            "pattern": "c",
            "priority": 10,
            "updated_at": "",
            "enabled": True,
        },
        {
            "rule_id": "invalid",
            "pattern": "e",
            "priority": 10,
            "updated_at": "not-a-date",
            "enabled": True,
        },
    ]

    compiled = LogMaskingEngine.compile_masking_rows(rows)

    assert [rule.rule_id for rule in compiled] == [
        "aware",
        "naive_str",
        "naive",
        "blank",
        "invalid",
    ]


@pytest.mark.parametrize(
    "rule_id",
    ["a.b-c_1", "A" * 64],
)
def test_normalize_rule_id_accepts_valid_values(rule_id: str) -> None:
    assert normalize_rule_id(rule_id) == rule_id


@pytest.mark.parametrize("rule_id", ["", "   ", "bad!", "a" * 65])
def test_normalize_rule_id_rejects_invalid_values(rule_id: str) -> None:
    with pytest.raises(ValueError):
        normalize_rule_id(rule_id)


def test_normalize_replacement_defaults_and_trims() -> None:
    assert normalize_replacement(None) == DEFAULT_REPLACEMENT
    assert normalize_replacement("  x  ") == "x"


@pytest.mark.parametrize("value", ["a\nb", "a\rb", "a" * 65])
def test_normalize_replacement_rejects_invalid_values(value: str) -> None:
    with pytest.raises(ValueError):
        normalize_replacement(value)


def test_normalize_source_defaults_and_lowercases() -> None:
    assert normalize_source(None) == "custom"
    assert normalize_source("BUILTIN") == "builtin"


def test_normalize_source_rejects_unknown_source() -> None:
    with pytest.raises(ValueError):
        normalize_source("external")


def test_validate_pattern_accepts_safe_pattern() -> None:
    assert validate_pattern("a+") == "a+"


@pytest.mark.parametrize(
    ("pattern", "message"),
    [
        ("(.*)*", "unsafe nested wildcard"),
        ("(.+)+", "unsafe nested wildcard"),
        ("(", "invalid regex"),
        ("", "pattern is required"),
        ("a" * 513, "at most 512"),
    ],
)
def test_validate_pattern_rejects_unsafe_values(pattern: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_pattern(pattern)


def test_validate_pattern_structure_can_be_called_directly() -> None:
    with pytest.raises(ValueError):
        validate_pattern_structure("(.*)+")

    validate_pattern_structure("safe")


def test_fingerprint_rule_masks_whole_match_without_groups() -> None:
    rule = CompiledMaskingRule(
        rule_id="custom_whole",
        pattern=re.compile("secret-token"),
        replacement="",
        with_fingerprint=True,
    )
    engine = LogMaskingEngine(rules=[rule])

    assert engine.sanitize("a secret-token b") == f"a {masked_with_fp('secret-token')} b"


def test_a_broken_rule_does_not_block_later_rules() -> None:
    class _BrokenRule:
        rule_id = "broken"
        with_fingerprint = False
        pattern = SimpleNamespace(
            sub=lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom"))
        )

    engine = LogMaskingEngine()
    engine.set_rules([_BrokenRule(), *LogMaskingEngine.compiled_default_rules()])

    masked = engine.sanitize("contact: user@example.com")

    assert "user@example.com" not in masked
    assert DEFAULT_REPLACEMENT in masked


def test_get_instance_is_thread_safe() -> None:
    LogMaskingEngine.reset_for_tests()

    with ThreadPoolExecutor(max_workers=16) as pool:
        instances = list(
            pool.map(lambda _index: LogMaskingEngine.get_instance(), range(128))
        )

    assert len({id(instance) for instance in instances}) == 1


def test_masking_rule_row_to_dict_normalizes_mapping_values() -> None:
    row = LogMaskingEngine._masking_rule_row_to_dict(
        {
            "id": 7,
            "rule_id": "r",
            "pattern": "x",
            "enabled": 0,
            "with_fingerprint": 1,
            "created_at": None,
            "updated_at": 123,
        }
    )

    assert row["enabled"] is False
    assert row["with_fingerprint"] is True
    assert row["created_at"] is None
    assert row["updated_at"] == "123"


def test_masking_rule_row_to_dict_supports_attribute_objects() -> None:
    source = SimpleNamespace(
        id=1,
        rule_id="r",
        rule_name="Rule",
        description=None,
        pattern="x",
        replacement="X",
        priority=3,
        with_fingerprint=False,
        source="custom",
        enabled=False,
        data=None,
        created_at=None,
        updated_at=None,
    )

    row = LogMaskingEngine._masking_rule_row_to_dict(source)

    assert row["rule_id"] == "r"
    assert row["rule_name"] == "Rule"
    assert row["priority"] == 3
    assert row["enabled"] is False


@pytest.mark.asyncio
async def test_reload_log_masking_rule_community_uses_builtin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_mod, "is_enterprise", lambda: False)

    await LogMaskingEngine.reload_log_masking_rule()

    assert [rule.rule_id for rule in LogMaskingEngine.get_instance().rules] == (
        _builtin_rule_ids()
    )


@pytest.mark.asyncio
async def test_reload_log_masking_rule_enterprise_uses_db_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_mod, "is_enterprise", lambda: True)

    async def _rows() -> list[dict]:
        return [
            {
                "rule_id": "from_db",
                "pattern": "ZZZ",
                "replacement": "X",
                "priority": 1,
                "enabled": True,
            }
        ]

    monkeypatch.setattr(
        LogMaskingEngine,
        "list_enabled_log_masking_rule_rows",
        staticmethod(_rows),
    )

    await LogMaskingEngine.reload_log_masking_rule()

    engine = LogMaskingEngine.get_instance()
    assert [rule.rule_id for rule in engine.rules] == ["from_db"]
    assert engine.uses_external_rules is True


@pytest.mark.asyncio
async def test_reload_log_masking_rule_db_failure_falls_back_to_builtin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_mod, "is_enterprise", lambda: True)

    async def _rows() -> list[dict]:
        raise RuntimeError("db is down")

    monkeypatch.setattr(
        LogMaskingEngine,
        "list_enabled_log_masking_rule_rows",
        staticmethod(_rows),
    )

    await LogMaskingEngine.reload_log_masking_rule()

    assert [rule.rule_id for rule in LogMaskingEngine.get_instance().rules] == (
        _builtin_rule_ids()
    )


@pytest.mark.asyncio
async def test_list_enabled_rows_filters_disabled_and_sorts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.enterprise.config import effective

    async def _list_records(table_name, *, filters, order_by):
        assert table_name == "log_masking_rule"
        assert filters == {"enabled": True}
        assert order_by == "priority ASC"
        return [
            {"rule_id": "b", "enabled": 1, "priority": 20},
            {"rule_id": "a", "enabled": 1, "priority": 10},
            {"rule_id": "off", "enabled": 0, "priority": 1},
        ]

    monkeypatch.setattr(effective.db_queries, "list_records", _list_records)

    rows = await LogMaskingEngine.list_enabled_log_masking_rule_rows()

    assert [row["rule_id"] for row in rows] == ["a", "b"]
