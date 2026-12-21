# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for JiuWenSwarmDeepAdapter._resolve_model_by_name zen free-model resolution.

背景：Gateway 与 AgentServer 是独立进程、各持一份互不共享的 Zen 免费模型内存
缓存。创建端（Gateway）缓存就绪放行、执行端（AgentServer）缓存为空时，
``_resolve_model_by_name`` 直接查内存缓存，查不到就回退默认模型；对显式请求
的模型全部未命中时打 warning（含 requested 与 fallback 模型名）再回退，
不再静默——cron 无人值守执行时用错模型能及时从日志发现。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.server.runtime import opencode_zen
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)


@pytest.fixture(autouse=True)
def _restore_zen_cache():
    """直接操作模块级缓存的单测结束后恢复为空（与进程初始态一致）。"""
    yield
    with opencode_zen._zen_free_lock:
        opencode_zen._zen_free_entries = []


def _make_adapter(default_model_name: str = "my-default-model") -> JiuWenSwarmDeepAdapter:
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._model_cache: dict[str, Any] = {}
    adapter._model_name_to_keys: dict[str, list[str]] = {}
    adapter._model = SimpleNamespace(
        model_config=SimpleNamespace(model_name=default_model_name)
    )
    return adapter


def test_resolve_model_total_miss_falls_back_with_warning(monkeypatch):
    """全部未命中时回退默认模型，且打 warning（不再静默）。"""
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_module

    adapter = _make_adapter(default_model_name="my-default-model")
    monkeypatch.setattr(opencode_zen, "_zen_free_models_enabled", lambda: True)
    with opencode_zen._zen_free_lock:
        opencode_zen._zen_free_entries = []

    # 项目日志配置可能关闭 propagate，caplog 不稳；直接 patch logger.warning 收集
    warning_msgs: list[str] = []

    def _capture_warning(msg: str, *args: Any) -> None:
        warning_msgs.append(msg % args if args else msg)

    monkeypatch.setattr(interface_module.logger, "warning", _capture_warning)

    model = adapter._resolve_model_by_name("no-such-model")

    assert model is adapter._model
    assert warning_msgs, "total miss must log a warning instead of silent fallback"
    assert "no-such-model" in warning_msgs[0]
    assert "my-default-model" in warning_msgs[0]


def test_agentos_resolve_global_index_over_per_name_collision(monkeypatch):
    """The compatibility alias must use develop's global map, not name#counter."""
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    adapter = _make_adapter()
    default, backup, collision = object(), object(), object()
    adapter._model_cache = {"shared#0": default, "shared#1": backup, "shared#2": collision,
                            "backup-alias": backup}
    adapter._global_index_to_cache_key = {1: "shared#0", 2: "shared#1", 3: "shared#2"}
    assert adapter._resolve_model_by_name("shared#2") is backup
    assert adapter._resolve_model_by_name("backup-alias") is backup
    assert adapter._resolve_model_by_name("other#2") is adapter._model
    assert adapter._resolve_model_by_name("shared#99") is adapter._model
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE")
    # Personal edition retains develop's existing indexed selection semantics.
    assert adapter._resolve_model_by_name("other#2") is backup


def test_agentos_injection_key_resolves_to_its_model(monkeypatch):
    """会话存的是 ``name#idx``（agentos 注入键）时不能静默回落到默认模型。

    切换模型后会话 metadata 记的是 ``dsv41#1``；目录里只有裸名，用键原样匹配
    会全部落空，解析器于是挑默认模型——用户会看到「切了模型但实际跑的还是默认」。
    """
    import jiuwenswarm.common.model_catalog as catalog_module

    class _FakeCatalog:
        snapshot = {
            "groups": [
                {"is_default": True, "enabled": True},
            ]
        }

        def list_public_models(self):
            return [
                {"model_name": "default-model", "alias": "", "model_id": "mdl_default"},
                {"model_name": "dsv41", "alias": "", "model_id": "mdl_dsv"},
            ]

    monkeypatch.setattr(catalog_module, "ModelCatalog", _FakeCatalog)
    monkeypatch.setattr(
        JiuWenSwarmDeepAdapter,
        "_session_stored_model_name",
        staticmethod(lambda session_id: "dsv41#1"),
    )

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._session_instance_mode = "agent"
    adapter._session_instance_agent_definition = None
    adapter._session_instance_config = None
    adapter._is_cron_execution_session = lambda session_id: False

    request = SimpleNamespace(params={}, session_id="sess")

    assert adapter._requested_model_name(request) == "model:mdl_dsv"


def test_plain_model_name_still_resolves_to_its_model(monkeypatch):
    """裸名路径不受影响（回归保护）。"""
    import jiuwenswarm.common.model_catalog as catalog_module

    class _FakeCatalog:
        snapshot = {"groups": [{"is_default": True, "enabled": True}]}

        def list_public_models(self):
            return [
                {"model_name": "default-model", "alias": "", "model_id": "mdl_default"},
                {"model_name": "dsv41", "alias": "", "model_id": "mdl_dsv"},
            ]

    monkeypatch.setattr(catalog_module, "ModelCatalog", _FakeCatalog)

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._session_instance_mode = "agent"
    adapter._session_instance_agent_definition = None
    adapter._session_instance_config = None
    adapter._is_cron_execution_session = lambda session_id: False

    request = SimpleNamespace(params={"model_name": "dsv41"}, session_id="sess")

    assert adapter._requested_model_name(request) == "model:mdl_dsv"


def test_team_session_injection_key_resolves_bare_name(monkeypatch):
    """Team/cron 会话（single_agent=False）也走裸名解析，不回落默认模型。

    ``ModelExecutionContext.legacy_model_name`` 之前拿的是带 ``#idx`` 的键，
    resolver 里按名字匹配全部落空，无默认分组时挑了目录里第一个模型——Team
    会话切模型同样出现「显示已切、实际还是别的模型」。
    """
    import jiuwenswarm.common.model_catalog as catalog_module

    class _FakeCatalog:
        snapshot = {"groups": []}

        def list_public_models(self):
            return [
                {"model_name": "default-model", "alias": "", "model_id": "mdl_default", "is_default": False},
                {"model_name": "dsv41", "alias": "", "model_id": "mdl_dsv", "is_default": False},
            ]

    monkeypatch.setattr(catalog_module, "ModelCatalog", _FakeCatalog)
    monkeypatch.setattr(
        JiuWenSwarmDeepAdapter,
        "_session_stored_model_name",
        staticmethod(lambda session_id: "dsv41#1"),
    )

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._session_instance_mode = "team"
    adapter._session_instance_agent_definition = None
    adapter._session_instance_config = None
    adapter._is_cron_execution_session = lambda session_id: False

    request = SimpleNamespace(params={}, session_id="sess")

    # has_default_group=False → 走 resolver.choose 的 legacy 精确命中；裸名
    # dsv41 应命中 mdl_dsv，而不是修复前因 "#idx" 匹配落空后挑中的目录第一个
    # 模型 mdl_default。
    assert adapter._requested_model_name(request) == "model:mdl_dsv"


def test_injection_key_with_same_name_duplicates_kept_verbatim(monkeypatch):
    """同名 defaults/agentos 双条目时，带数字索引的注入键保留原样。

    ``len(matches)==2`` 不能挑任意第一条精确返回——``#idx`` 正是用于在这些
    同名条目间选择的，必须交给 ``_resolve_model_by_name`` 的索引路径。
    """
    import jiuwenswarm.common.model_catalog as catalog_module

    class _FakeCatalog:
        snapshot = {"groups": [{"is_default": True, "enabled": True}]}

        def list_public_models(self):
            return [
                {"model_name": "default-model", "alias": "", "model_id": "mdl_default"},
                {"model_name": "dsv41", "alias": "", "model_id": "mdl_dsv"},
                {"model_name": "dsv41", "alias": "", "model_id": "mdl_dsv_agentos"},
            ]

    monkeypatch.setattr(catalog_module, "ModelCatalog", _FakeCatalog)
    monkeypatch.setattr(
        JiuWenSwarmDeepAdapter,
        "_session_stored_model_name",
        staticmethod(lambda session_id: "dsv41#2"),
    )

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._session_instance_mode = "agent"
    adapter._session_instance_agent_definition = None
    adapter._session_instance_config = None
    adapter._is_cron_execution_session = lambda session_id: False

    request = SimpleNamespace(params={}, session_id="sess")

    assert adapter._requested_model_name(request) == "dsv41#2"


def test_non_numeric_hash_suffix_is_not_injection_key(monkeypatch):
    """带 ``#`` 但后缀非数字的名字不是注入键，不保留原样。"""
    import jiuwenswarm.common.model_catalog as catalog_module

    class _FakeCatalog:
        snapshot = {"groups": []}

        def list_public_models(self):
            return [
                {"model_name": "default-model", "alias": "", "model_id": "mdl_default"},
                {"model_name": "dsv41", "alias": "", "model_id": "mdl_dsv"},
                {"model_name": "dsv41", "alias": "", "model_id": "mdl_dsv_agentos"},
            ]

    monkeypatch.setattr(catalog_module, "ModelCatalog", _FakeCatalog)
    monkeypatch.setattr(
        JiuWenSwarmDeepAdapter,
        "_session_stored_model_name",
        staticmethod(lambda session_id: "dsv41#beta"),
    )

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._session_instance_mode = "agent"
    adapter._session_instance_agent_definition = None
    adapter._session_instance_config = None
    adapter._is_cron_execution_session = lambda session_id: False

    request = SimpleNamespace(params={}, session_id="sess")

    # 非注入键不走索引保留路径；两条同名无默认分组歧义判定 → ModelSelectionError
    from jiuwenswarm.common.model_errors import ModelSelectionError

    with pytest.raises(ModelSelectionError):
        adapter._requested_model_name(request)


def test_literal_hash_name_matching_catalog_is_not_split(monkeypatch):
    """目录里存在完整含 ``#`` 的名称时，必须精确命中，不能截成裸名。

    配置的模型名/别名本身可能带 ``#``（如 ``org/model#beta``）。截断成
    ``org/model`` 会解析到另一个模型，或者在同名时抛出假的歧义错误。
    """
    import jiuwenswarm.common.model_catalog as catalog_module

    class _FakeCatalog:
        snapshot = {"groups": []}

        def list_public_models(self):
            return [
                {"model_name": "default-model", "alias": "", "model_id": "mdl_default"},
                {"model_name": "org/model", "alias": "org-canary", "model_id": "mdl_base"},
                {"model_name": "org/model#beta", "alias": "", "model_id": "mdl_beta"},
            ]

    monkeypatch.setattr(catalog_module, "ModelCatalog", _FakeCatalog)
    monkeypatch.setattr(
        JiuWenSwarmDeepAdapter,
        "_session_stored_model_name",
        staticmethod(lambda session_id: "org/model#beta"),
    )

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._session_instance_mode = "agent"
    adapter._session_instance_agent_definition = None
    adapter._session_instance_config = None
    adapter._is_cron_execution_session = lambda session_id: False

    request = SimpleNamespace(params={}, session_id="sess")

    # 完整名精确命中 mdl_beta，而不是截成 org/model 后命中 mdl_base。
    assert adapter._requested_model_name(request) == "model:mdl_beta"


def test_literal_hash_alias_matching_catalog_is_not_split(monkeypatch):
    """别名本身含 ``#`` 且能精确命中时同样不截断。"""
    import jiuwenswarm.common.model_catalog as catalog_module

    class _FakeCatalog:
        snapshot = {"groups": []}

        def list_public_models(self):
            return [
                {"model_name": "default-model", "alias": "", "model_id": "mdl_default"},
                {"model_name": "dsv41", "alias": "", "model_id": "mdl_dsv"},
                {"model_name": "other", "alias": "dsv41#preview", "model_id": "mdl_preview"},
            ]

    monkeypatch.setattr(catalog_module, "ModelCatalog", _FakeCatalog)
    monkeypatch.setattr(
        JiuWenSwarmDeepAdapter,
        "_session_stored_model_name",
        staticmethod(lambda session_id: "dsv41#preview"),
    )

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._session_instance_mode = "agent"
    adapter._session_instance_agent_definition = None
    adapter._session_instance_config = None
    adapter._is_cron_execution_session = lambda session_id: False

    request = SimpleNamespace(params={}, session_id="sess")

    assert adapter._requested_model_name(request) == "model:mdl_preview"
