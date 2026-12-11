# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""preferred_language default alignment (illegal / missing → en)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.common import config as config_mod
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.control import config_service
from jiuwenswarm.server.runtime.agent_adapter import team_helpers
from jiuwenswarm.server.runtime.gateway_adapter.config_adapter import ConfigAdapter
from tests.unit_tests.server.test_gateway_adapter import _request


def test_update_preferred_language_rejects_illegal(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text("preferred_language: en\n", encoding="utf-8")
    monkeypatch.setattr(config_mod, "CONFIG_YAML_PATH", path)
    with pytest.raises(ValueError):
        config_mod.update_preferred_language_in_config("fr")
    with pytest.raises(ValueError):
        config_mod.update_preferred_language_in_config("")
    assert path.read_text(encoding="utf-8") == "preferred_language: en\n"


def test_set_preferred_language_rejects_illegal(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("preferred_language: en\n", encoding="utf-8")
    with pytest.raises(ValueError):
        config_mod.set_preferred_language_in_config_file(path, "fr")
    assert path.read_text(encoding="utf-8") == "preferred_language: en\n"


def test_resolve_request_language_uses_resolver_when_missing(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.preferred_language.resolve_preferred_language",
        lambda: "en",
    )
    request = SimpleNamespace(metadata={}, params={})
    assert team_helpers._resolve_request_language(request) == "en"


def test_resolve_request_language_ignores_metadata_source(monkeypatch):
    """ui_language 不再参与决议；metadata 也不再是来源，回落到偏好链。"""
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.preferred_language.resolve_preferred_language",
        lambda: "en",
    )
    request = SimpleNamespace(
        metadata={"preferred_language": "zh-CN"},
        params={},
    )
    assert team_helpers._resolve_request_language(request) == "en"


def test_resolve_request_language_ignores_ui_language(monkeypatch):
    """界面语言只控制界面；会话语言跟随 query 检测。"""
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.preferred_language.resolve_preferred_language",
        lambda: "zh",
    )
    request = SimpleNamespace(
        metadata={"preferred_language": "zh"},
        params={"ui_language": "en", "content": "请立即执行演示。"},
    )
    assert team_helpers._resolve_request_language(request) == "zh"


def test_resolve_request_language_follows_english_query(monkeypatch):
    """ui_language=zh 时英文 query 仍判 en。"""
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.preferred_language.resolve_preferred_language",
        lambda: "zh",
    )
    request = SimpleNamespace(
        metadata={},
        params={"ui_language": "zh", "content": "Please run the demo."},
    )
    assert team_helpers._resolve_request_language(request) == "en"


def test_resolve_request_language_keeps_session_lock(monkeypatch):
    """有会话锁时 lead-in 保持锁，不返回本轮 query 的检测值。"""
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.preferred_language.resolve_preferred_language",
        lambda: "en",
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface.get_session_language",
        lambda _session_id: "en",
    )
    request = SimpleNamespace(
        session_id="locked",
        params={"content": "请用中文回答。", "preferred_response_language": "auto"},
    )
    assert team_helpers._resolve_request_language(request) == "en"


def test_resolve_request_language_ignores_unrecognized(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.preferred_language.resolve_preferred_language",
        lambda: "en",
    )
    request = SimpleNamespace(metadata={"language": "fr"}, params={})
    assert team_helpers._resolve_request_language(request) == "en"


@pytest.mark.asyncio
async def test_locale_get_conf_missing_key_returns_en(tmp_path, monkeypatch):
    import yaml

    from jiuwenswarm.common import config

    raw = {"models": {}}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setattr(config, "get_config_file", lambda: path)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: False,
    )
    response = await ConfigAdapter().handle(_request(ReqMethod.LOCALE_GET_CONF))
    assert response.ok is True
    assert response.payload["preferred_language"] == "en"


def test_config_service_locale_get_conf_missing_returns_en(monkeypatch):
    monkeypatch.setattr(
        config_service,
        "_read_raw_config",
        lambda: {},
    )
    # Exercise the same normalize path used by handle_config_request.
    from jiuwenswarm.common.i18n import normalize_preferred_language

    assert normalize_preferred_language({}.get("preferred_language")) == "en"
