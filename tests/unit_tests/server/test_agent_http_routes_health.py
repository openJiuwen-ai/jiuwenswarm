# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``/health`` 的 ``memory_embedding`` 明细字段（issue 5828）行为测试。

非致命明细：``resolve_embed_config`` 两级判据（与适配器 rail 构造同源）
三字段 truthy 全非空 → ``ok``；任一缺失或探测异常 → ``missing``。
``ok`` 位恒 true，不参与 liveness 判定（缺配置不得把 liveness 探针打
成不健康）。
"""

from __future__ import annotations

import pytest

_TARGET = "jiuwenswarm.agents.harness.common.memory.config.resolve_embed_config"


def test_memory_embedding_status_ok(monkeypatch):
    import jiuwenswarm.server.agent_http_routes as routes

    monkeypatch.setattr(
        _TARGET,
        lambda config_base=None: {"api_key": "k", "base_url": "u", "model": "m"},
        raising=True,
    )
    assert routes._memory_embedding_status() == "ok"


def test_memory_embedding_status_missing_when_field_absent(monkeypatch):
    import jiuwenswarm.server.agent_http_routes as routes

    monkeypatch.setattr(
        _TARGET,
        lambda config_base=None: {"api_key": "k", "base_url": None, "model": "m"},
        raising=True,
    )
    assert routes._memory_embedding_status() == "missing"


def test_memory_embedding_status_missing_when_probe_raises(monkeypatch):
    import jiuwenswarm.server.agent_http_routes as routes

    def _boom(config_base=None):
        raise RuntimeError("probe failed")

    monkeypatch.setattr(_TARGET, _boom, raising=True)
    assert routes._memory_embedding_status() == "missing"


def test_memory_embedding_status_truthy_matches_rail(monkeypatch):
    """truthy 口径与 rail 一致：空串 falsy → missing；纯空白 truthy → ok
    （rail 对纯空白同样会构造 rail，探针不得与之相反）。"""
    import jiuwenswarm.server.agent_http_routes as routes

    monkeypatch.setattr(
        _TARGET,
        lambda config_base=None: {"api_key": "", "base_url": "u", "model": "m"},
        raising=True,
    )
    assert routes._memory_embedding_status() == "missing"

    monkeypatch.setattr(
        _TARGET,
        lambda config_base=None: {"api_key": " ", "base_url": "u", "model": "m"},
        raising=True,
    )
    assert routes._memory_embedding_status() == "ok"


class TestResolveEmbedConfig:
    """两级判据共享实现（rail 构造与 /health 探针同源）。"""

    def test_level1_complete_passthrough(self, monkeypatch):
        import jiuwenswarm.agents.harness.common.memory.config as mcfg

        full = {"api_key": "k", "base_url": "u", "model": "m"}
        monkeypatch.setattr(mcfg, "get_embed_config", lambda: dict(full))
        result = mcfg.resolve_embed_config({"embed": {"embed_api_key": "x"}})
        assert result == full

    def test_level2_config_base_with_legacy_alias(self, monkeypatch):
        import jiuwenswarm.agents.harness.common.memory.config as mcfg

        monkeypatch.setattr(
            mcfg,
            "get_embed_config",
            lambda: {"api_key": "k", "base_url": None, "model": "m"},
        )
        result = mcfg.resolve_embed_config(
            {"embed": {"embed_api_base": "legacy-base", "embed_model": "m2"}}
        )
        assert result["base_url"] == "legacy-base"  # embed_api_base 旧键命中
        assert result["model"] == "m2"

    def test_level2_defaults_to_get_config(self, monkeypatch):
        import jiuwenswarm.agents.harness.common.memory.config as mcfg

        monkeypatch.setattr(
            mcfg,
            "get_embed_config",
            lambda: {"api_key": None, "base_url": None, "model": None},
        )
        monkeypatch.setattr(
            "jiuwenswarm.common.config.get_config",
            lambda: {"embed": {"embed_base_url": "merged-base"}},
            raising=True,
        )
        result = mcfg.resolve_embed_config()
        assert result == {"api_key": None, "base_url": "merged-base", "model": None}

    def test_both_levels_missing_returns_incomplete_dict(self, monkeypatch):
        import jiuwenswarm.agents.harness.common.memory.config as mcfg

        monkeypatch.setattr(
            mcfg,
            "get_embed_config",
            lambda: {"api_key": "", "base_url": "", "model": ""},
        )
        monkeypatch.setattr(
            "jiuwenswarm.common.config.get_config", lambda: {}, raising=True
        )
        result = mcfg.resolve_embed_config()
        assert result == {"api_key": None, "base_url": None, "model": None}
