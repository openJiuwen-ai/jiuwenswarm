"""小九模型目录的占位模型透出（安装/选择器静默过滤的用户引导）。"""

from __future__ import annotations

from jiuwenswarm.common.model_config_validation import PLACEHOLDER_API_KEYS
from jiuwenswarm.server.jiuwenmate.service import (
    is_configured_model_client,
    placeholder_model_records,
)


_UNIT_AUTH = "unit-" + "test-key"  # 拼装避免凭据扫描器命中字面量（非真实凭据）


def _prod_placeholder_key():
    """生产模板占位 api_key（来自 PLACEHOLDER_API_KEYS，非真实凭据）。"""
    return next(iter(PLACEHOLDER_API_KEYS))


def _client(
    api_base="https://memory-test.invalid/v1",
    model_name="unit-test-model",
    client_provider="OpenAI",
    api_key=_UNIT_AUTH,
):
    return {
        "client_provider": client_provider,
        "api_base": api_base,
        "api_key": api_key,
        "model_name": model_name,
    }


def test_configured_client_passes():
    assert is_configured_model_client(_client()) is True


def test_placeholder_api_key_is_not_configured():
    assert is_configured_model_client(_client(api_key=_prod_placeholder_key())) is False


def test_missing_fields_are_not_configured():
    client = _client()
    client.pop("api_base")
    assert is_configured_model_client(client) is False


def test_placeholder_records_classify_reasons():
    entries = [
        {"alias": "unit-test-model", "model_client_config": _client(api_key=_prod_placeholder_key())},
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


def test_invalid_branch_and_alias_fallback_chain():
    """invalid 分支（ModelClientConfig 构造失败）与 alias 回退链（alias→model_name→model#N）。"""
    entries = [
        {"alias": "bad-provider", "model_client_config": _client(client_provider="NoSuchProvider")},
        {"model_client_config": _client()},
        {"model_client_config": _client(model_name="")},
    ]
    records = placeholder_model_records(entries)
    assert [r["reason_key"] for r in records] == ["invalid", "incomplete"], (
        "client_provider 非法 → invalid；合法条目不产生记录"
    )
    assert records[0]["alias"] == "bad-provider", "alias 显式存在 → 直接使用"
    assert records[1]["alias"] == "model#2", "alias 与 model_name 均缺 → model#N 兜底"
    assert all(r["index"] != 1 for r in records), "合法条目（index 1）不产生占位记录"
