# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""配置解析与实例键：同名多实例不被折叠。

覆盖 R1（解析归一：同名多条保留 alias 与显式 is_default）、
R4（``model_key`` 与 adapter 缓存注册同源）、``_infer_is_default`` 保守化
（同组重复的相同实例只保留首个 True，不同实例各自保留）。
"""

from __future__ import annotations

import copy

import pytest

from jiuwenswarm.common.config import (
    build_model_display_name,
    build_model_key,
    compute_model_keys,
    get_default_models,
)

_API_BASE = "http://model-gateway.example/v1"


def _mcc(
    model_name: str,
    tenant: str | None = None,
    api_key: str = "dummy",
    api_base: str = _API_BASE,
) -> dict:
    mcc: dict = {
        "api_base": api_base,
        "api_key": api_key,
        "model_name": model_name,
        "client_provider": "OpenAI",
        "timeout": 360,
        "verify_ssl": False,
    }
    if tenant is not None:
        mcc["custom_headers"] = {"X-Tenant": tenant}
    return mcc


def _entry(
    model_name: str,
    *,
    alias: str | None = None,
    is_default: bool | None = None,
    tenant: str | None = None,
    temperature: float = 0.6,
) -> dict:
    """构造一条 models.defaults 条目（alias/is_default 位于条目顶层）。"""
    entry: dict = {
        "model_client_config": _mcc(model_name, tenant),
        "model_config_obj": {"temperature": temperature, "max_tokens": 32768},
        "modalities": "text",
    }
    if alias is not None:
        entry["alias"] = alias
    if is_default is not None:
        entry["is_default"] = is_default
    return entry


def _config(entries: list[dict]) -> dict:
    return {"models": {"defaults": entries}}


def _same_name_instances() -> list[dict]:
    return [
        _entry(
            "deepseek",
            alias="deepseek-v4-flash(384超节点-512k)",
            is_default=True,
            tenant="a",
        ),
        _entry(
            "deepseek",
            alias="deepseek-v4-flash(标准-128k)",
            is_default=False,
            tenant="b",
        ),
        _entry("MiniMax-M4", alias="MiniMax-M4", is_default=True),
    ]


class TestGetDefaultModelsNormalization:
    """R1：同 model_name 多条不被解析层折叠，alias 与 is_default 均可用。"""

    def test_same_name_instances_keep_alias_and_default_flag(self):
        models = get_default_models(_config(_same_name_instances()))

        assert len(models) == 3
        assert [m["model_client_config"]["model_name"] for m in models] == [
            "deepseek",
            "deepseek",
            "MiniMax-M4",
        ]
        assert [m["alias"] for m in models] == [
            "deepseek-v4-flash(384超节点-512k)",
            "deepseek-v4-flash(标准-128k)",
            "MiniMax-M4",
        ]
        # 组内显式 is_default 各自保留，不再被折叠成只有首条 True
        assert [m["is_default"] for m in models] == [True, False, True]
        assert [m["model_client_config"]["custom_headers"]["X-Tenant"] for m in models[:2]] == [
            "a",
            "b",
        ]

    def test_explicit_defaults_in_same_group_are_not_collapsed(self):
        entries = [
            _entry("deepseek", alias="a", is_default=True, tenant="a"),
            _entry("deepseek", alias="b", is_default=True, tenant="b"),
        ]

        models = get_default_models(_config(entries))

        assert [m["is_default"] for m in models] == [True, True]

    def test_duplicate_identical_instances_keep_only_first_true(self):
        # 历史模板重复行：同 model_name + 同 alias + 同凭证 → 只保留首个 True
        entries = [
            _entry("deepseek", alias="deepseek-v4-flash", is_default=True, tenant="a"),
            _entry("deepseek", alias="deepseek-v4-flash", is_default=True, tenant="a"),
        ]

        models = get_default_models(_config(entries))

        assert [m["is_default"] for m in models] == [True, False]

    @pytest.mark.parametrize(
        "first,second",
        [
            (
                _entry("deepseek", alias="a", is_default=True, tenant="a"),
                _entry("deepseek", alias="b", is_default=True, tenant="a"),
            ),  # 同凭证不同 alias → 不同实例
            (
                _entry("deepseek", alias="a", is_default=True, tenant="a"),
                _entry("deepseek", alias="a", is_default=True, tenant="b"),
            ),  # 同 alias 不同凭证 → 不同实例
        ],
    )
    def test_distinct_instances_both_keep_true(self, first, second):
        models = get_default_models(_config([first, second]))

        assert [m["is_default"] for m in models] == [True, True]

    def test_group_without_explicit_default_marks_first_only(self):
        entries = [
            _entry("deepseek", alias="a", tenant="a"),
            _entry("deepseek", alias="b", tenant="b"),
        ]

        models = get_default_models(_config(entries))

        assert len(models) == 2
        assert [m["is_default"] for m in models] == [True, False]

    def test_input_config_is_not_mutated(self):
        entries = _same_name_instances()
        config = _config(entries)
        snapshot = copy.deepcopy(config)

        get_default_models(config)

        assert config == snapshot


class TestComputeModelKeys:
    """R4：``model_key`` 与 adapter ``{model_name}#{idx}`` 去重计数规则一致。"""

    def test_same_name_instances_get_sequential_keys(self):
        models = get_default_models(_config(_same_name_instances()))

        assert compute_model_keys(models) == ["deepseek#0", "deepseek#1", "MiniMax-M4#0"]

    def test_equivalent_credentials_share_key_without_phantom_index(self):
        # 同 model_name + 同凭证的两条（历史模板重复行）复用同一序号
        entries = [
            _entry("deepseek", alias="deepseek-v4-flash", is_default=True, tenant="a"),
            _entry("deepseek", alias="deepseek-v4-flash", is_default=False, tenant="a"),
            _entry("MiniMax-M4", alias="MiniMax-M4", is_default=True),
        ]

        keys = compute_model_keys(entries)

        assert keys == ["deepseek#0", "deepseek#0", "MiniMax-M4#0"]
        assert "deepseek#1" not in keys

    def test_entry_without_model_name_has_empty_key(self):
        entries = [_entry("deepseek", alias="a", tenant="a"), {"model_client_config": {}}]

        assert compute_model_keys(entries) == ["deepseek#0", ""]

    def test_compute_does_not_mutate_entries(self):
        entries = _same_name_instances()
        snapshot = copy.deepcopy(entries)

        compute_model_keys(entries)

        assert entries == snapshot

    def test_build_model_key_and_shape(self):
        assert build_model_key("deepseek", 1) == "deepseek#1"
        assert build_model_key("MiniMax-M4", 0) == "MiniMax-M4#0"


class TestBuildModelDisplayName:
    def test_alias_preferred(self):
        assert build_model_display_name("deepseek", "my-alias", 1) == "my-alias"

    def test_fallback_uses_group_ordinal(self):
        assert build_model_display_name("deepseek", "", 1) == "deepseek #1"
        assert build_model_display_name("deepseek", None, 0) == "deepseek #0"

    def test_missing_model_name_returns_empty(self):
        assert build_model_display_name("", "", 0) == ""
