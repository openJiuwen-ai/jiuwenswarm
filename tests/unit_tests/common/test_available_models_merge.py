# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import pytest

from jiuwenswarm.common import config as config_mod
from jiuwenswarm.common.auth.model_catalog import LOGIN_MODEL_SOURCE
from jiuwenswarm.common.config import get_available_models


def _configured(model_name: str, api_key: str = "user-key") -> dict:
    return {
        "model_client_config": {
            "model_name": model_name,
            "api_base": "https://user.example.com/v1",
            "api_key": api_key,
            "client_provider": "OpenAI",
        },
        "model_config_obj": {"temperature": 0.7},
    }


def _login(model_name: str) -> dict:
    return {
        "model_client_config": {
            "model_name": model_name,
            "api_base": "https://api.modelarts-maas.com/v2",
            "api_key": "huawei-maas-session",
            "client_provider": "OpenAI",
            "custom_headers": {"Authorization": "Basic x"},
        },
        "model_config_obj": {"temperature": 0.95},
        "source": LOGIN_MODEL_SOURCE,
        "read_only": True,
    }


@pytest.fixture
def patched(monkeypatch):
    def _apply(configured: list[dict], login: list[dict]):
        monkeypatch.setattr(config_mod, "get_default_models", lambda _c=None: list(configured))
        monkeypatch.setattr(
            "jiuwenswarm.common.auth.model_catalog.list_login_model_entries_bounded",
            lambda _s=None: list(login),
        )

    return _apply


def test_without_a_session_there_are_no_login_models(patched):
    patched([_configured("my-gpt")], [_login("glm-5")])
    assert [e["model_client_config"]["model_name"] for e in get_available_models(None)] == ["my-gpt"]


def test_login_models_are_appended(patched):
    patched([_configured("my-gpt")], [_login("glm-5")])
    names = [e["model_client_config"]["model_name"] for e in get_available_models(None, "sess-1")]
    assert names == ["my-gpt", "glm-5"]


def test_same_named_login_model_is_listed_under_its_own_selection_name(patched):
    login = _login("glm-5")
    patched([_configured("glm-5")], [login, _login("kimi-k2.6")])
    configured, qualified, other = get_available_models(None, "sess-1")

    assert configured["model_client_config"]["model_name"] == "glm-5"
    assert configured["model_client_config"]["api_key"] == "user-key"
    assert qualified["model_client_config"]["model_name"] == "glm-5#login"
    assert qualified["model_client_config"]["api_key"] == "huawei-maas-session"
    assert qualified["alias"] == "glm-5"
    assert qualified["source"] == LOGIN_MODEL_SOURCE
    assert other["model_client_config"]["model_name"] == "kimi-k2.6"
    # The entry belongs to the shared login catalog and must stay as it was.
    assert login == _login("glm-5")


def test_login_model_named_like_a_configured_alias_is_qualified(patched):
    patched([{**_configured("z-ai/glm-5"), "alias": "glm-5"}], [{**_login("glm-5"), "alias": "GLM 5"}])
    configured, qualified = get_available_models(None, "sess-1")

    assert configured["model_client_config"]["model_name"] == "z-ai/glm-5"
    assert qualified["model_client_config"]["model_name"] == "glm-5#login"
    assert qualified["alias"] == "GLM 5"


def test_malformed_configured_entries_do_not_hide_login_models(patched):
    patched(["not-a-model", _configured("glm-5")], [_login("glm-5")])
    models = get_available_models(None, "sess-1")
    assert models[0] == "not-a-model"
    assert [e["model_client_config"]["model_name"] for e in models[1:]] == ["glm-5", "glm-5#login"]


def test_no_login_models_is_identical_to_configured(patched):
    patched([_configured("a"), _configured("b")], [])
    assert [e["model_client_config"]["model_name"] for e in get_available_models(None, "sess-1")] == ["a", "b"]


def test_login_module_failure_is_non_fatal(monkeypatch):
    monkeypatch.setattr(config_mod, "get_default_models", lambda _c=None: [_configured("a")])

    def _boom(_session_id=None):
        raise RuntimeError("catalog exploded")

    monkeypatch.setattr(
        "jiuwenswarm.common.auth.model_catalog.list_login_model_entries_bounded", _boom
    )
    assert [e["model_client_config"]["model_name"] for e in get_available_models(None, "sess-1")] == ["a"]


def test_login_entries_carry_marker(patched):
    patched([], [_login("glm-5")])
    entry = get_available_models(None, "sess-1")[0]
    assert entry["source"] == LOGIN_MODEL_SOURCE
    assert entry["read_only"] is True


def test_case_differing_names_are_kept_as_separate_models(patched):
    patched([_configured("GLM-5.2")], [_login("glm-5.2")])
    names = [e["model_client_config"]["model_name"] for e in get_available_models(None, "sess-1")]
    assert names == ["GLM-5.2", "glm-5.2"]


def test_login_models_always_come_after_configured_ones(patched):
    patched([_configured("my-gpt"), _configured("my-qwen")], [_login("kimi-k2.6"), _login("glm-5.2")])
    names = [e["model_client_config"]["model_name"] for e in get_available_models(None, "sess-1")]
    assert names == ["my-gpt", "my-qwen", "kimi-k2.6", "glm-5.2"]


def test_env_fallback_carries_vendor_key(monkeypatch):
    monkeypatch.setenv("VENDOR_KEY", "opencode-go")

    entry = config_mod.get_default_models({"models": {}})[0]

    assert entry["model_client_config"]["vendor_key"] == "opencode-go"


def test_env_fallback_vendor_key_is_empty_when_unset(monkeypatch):
    monkeypatch.delenv("VENDOR_KEY", raising=False)

    entry = config_mod.get_default_models({"models": {}})[0]

    assert entry["model_client_config"]["vendor_key"] == ""


def test_stalled_login_service_does_not_delay_configured_models(monkeypatch, tmp_path):
    """A hanging token refresh used to time out the whole models.list response."""
    import threading
    import time

    from agent_gateway.auth import model_catalog, remote_config
    from agent_gateway.auth import session_store as store_mod
    from agent_gateway.auth.account_kit import Credential, LoginOutcome
    from agent_gateway.auth.service import AuthService

    release = threading.Event()
    refreshing = threading.Event()

    def stalled_refresh(_credential):
        refreshing.set()
        release.wait(10)
        return None

    monkeypatch.setattr(store_mod, "auth_dir", lambda: tmp_path)
    store = store_mod.AuthSessionStore()
    service = AuthService(flow=type("Flow", (), {"refresh": staticmethod(stalled_refresh)})(), store=store)
    session = store.create(
        LoginOutcome(credential=Credential("id", "rt", time.time() + 60), user_id="u", user_name="u")
    )
    monkeypatch.setattr(model_catalog, "get_auth_service", lambda: service)
    monkeypatch.setattr(model_catalog, "_syncing", {})
    monkeypatch.setattr(model_catalog, "_updated_listeners", [])
    monkeypatch.setattr(model_catalog, "_load_cached", lambda _user_id: ([model_catalog.LoginModel("glm-5", "glm-5")], True))
    monkeypatch.setattr(model_catalog, "login_model_settings", lambda config=None: {})
    monkeypatch.setattr(remote_config, "config_url", lambda: "https://config.example.com")
    remote_config.set_config_for_test(
        remote_config.parse_config({"is_effective": True, "gateway": {"base_url": "https://apig.example.com"}})
    )
    monkeypatch.setattr(config_mod, "get_default_models", lambda _c=None: [_configured("my-gpt")])
    try:
        names = [e["model_client_config"]["model_name"] for e in get_available_models(None, session.session_id)]
        assert names == ["my-gpt", "glm-5"]
        assert refreshing.wait(5), "the refresh must still happen in the background"
        assert not release.is_set()
    finally:
        release.set()
        for thread in threading.enumerate():
            if thread.name == "auth-catalog-sync":
                thread.join(5)
        remote_config.set_config_for_test(None)
