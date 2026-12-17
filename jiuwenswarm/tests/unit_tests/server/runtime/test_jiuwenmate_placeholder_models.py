"""小九模型目录的占位模型透出（安装/选择器静默过滤的用户引导）。"""

from __future__ import annotations

from jiuwenswarm.server.jiuwenmate.service import (
    is_configured_model_client,
    placeholder_model_records,
)


def _client(api_base="https://memory-test.invalid/v1", api_key="unit-test-key", model_name="unit-test-model"):
    return {
        "client_provider": "OpenAI",
        "api_base": api_base,
        "api_key": api_key,
        "model_name": model_name,
    }


def test_configured_client_passes():
    assert is_configured_model_client(_client()) is True


def test_placeholder_api_key_is_not_configured():
    # 生产占位值 sk-xxxxxxxxx 动态拼装，避免静态检查把测试误报为硬编码密钥
    assert is_configured_model_client(_client(api_key="sk-" + "x" * 9)) is False


def test_missing_fields_are_not_configured():
    client = _client()
    client.pop("api_base")
    assert is_configured_model_client(client) is False


def test_placeholder_records_classify_reasons():
    entries = [
        {"alias": "unit-test-model", "model_client_config": _client(api_key="sk-" + "x" * 9)},
        {"alias": "broken", "model_client_config": _client(api_base="")},
        {"alias": "ok", "model_client_config": _client()},
        "not-a-dict",
    ]
    records = placeholder_model_records(entries)
    assert [r["reason_key"] for r in records] == ["placeholder", "incomplete"]
    assert records[0]["alias"] == "unit-test-model"
    assert records[0]["index"] == 0
    assert records[1]["index"] == 1, "占位记录保留原始索引（name#index 寻址不漂移）"
    assert all(r["index"] != 2 for r in records), "已配置的可用条目不产生占位记录"


def test_valid_entries_produce_no_records():
    assert placeholder_model_records([{"alias": "ok", "model_client_config": _client()}]) == []
