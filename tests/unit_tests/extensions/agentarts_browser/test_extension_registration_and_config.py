# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for AgentArts Browser extension registration & strict config."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from openjiuwen.core.foundation.runtime_resource import (
    SessionRuntimeResourceRegistry,
)
from openjiuwen.core.runner.callback.framework import AsyncCallbackFramework
from pydantic import ValidationError

from jiuwenswarm.agents.harness.common.browser_env import (
    resolve_browser_resource_provider_config,
)
from jiuwenswarm.extensions.agentarts_browser.config import (
    PROVIDER_NAME,
    AgentArtsBrowserConfig,
    resolve_agentarts_config,
)
from jiuwenswarm.extensions.loader import ExtensionLoader
from jiuwenswarm.extensions.registry import ExtensionRegistry

_EXT_ROOT = (
    Path(__file__).resolve().parents[4]
    / "jiuwenswarm"
    / "extensions"
    / "agentarts_browser"
)


@pytest.fixture(autouse=True)
def _clean_registry_and_env(monkeypatch: pytest.MonkeyPatch):
    for key in (
        "AGENTARTS_BROWSER_ENDPOINT",
        "AGENTARTS_BROWSER_NAME",
        "AGENTARTS_BROWSER_API_KEY",
        "AGENTARTS_BROWSER_PREWARM_COUNT",
        "AGENTARTS_BROWSER_MAX_SESSIONS",
        "AGENTARTS_BROWSER_VERIFY_SSL",
        "AGENTARTS_BROWSER_SSL_CERT",
        "AGENTARTS_BROWSER_AUTH_HEADER_PREFIX",
    ):
        monkeypatch.delenv(key, raising=False)
    SessionRuntimeResourceRegistry.clear()
    yield
    SessionRuntimeResourceRegistry.clear()


async def test_extension_loader_registers_lazily_without_side_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ExtensionLoader loads agentarts_browser with zero network and zero temp dir."""
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMP", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))

    registry = ExtensionRegistry(
        AsyncCallbackFramework(),
        {},
        logging.getLogger("test.extension_loader"),
    )
    loader = ExtensionLoader(registry)
    instance = await loader.load_extension(_EXT_ROOT)

    assert instance is not None
    assert instance.metadata.id == "agentarts_browser"
    assert PROVIDER_NAME in SessionRuntimeResourceRegistry.list_names()
    provider = SessionRuntimeResourceRegistry.get(PROVIDER_NAME)
    assert provider is instance.manager
    assert provider.temp_manager.process_dir is None
    assert not (tmp_path / "jiuwenswarm-agentarts-browser").exists()

    # All internal plugin modules must use relative imports only (no self abs import).
    for py_file in _EXT_ROOT.glob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        assert "jiuwenswarm.extensions.agentarts_browser" not in text

    await instance.shutdown()


def test_config_precedence_env_over_browser_over_extensions_over_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """AGENTARTS_BROWSER_* > browser.agentarts.* > extensions.agentarts.* > default."""
    cert_ext = tmp_path / "ext_ca.pem"
    cert_browser = tmp_path / "browser_ca.pem"
    cert_env = tmp_path / "env_ca.pem"
    for p in (cert_ext, cert_browser, cert_env):
        p.write_text("dummy-pem", encoding="utf-8")

    raw_yaml = {
        "extensions": {
            "agentarts": {
                "endpoint": "ext.example.com",
                "browser_name": "ext-browser",
                "api_key": "ext-secret",
                "prewarm_count": 1,
                "max_sessions": 5,
                "verify_ssl": False,
                "ssl_cert": str(cert_ext),
            }
        },
        "browser": {
            "agentarts": {
                "endpoint": "https://browser.example.com/",
                "browser_name": "browser-name",
                "prewarm_count": 2,
                "verify_ssl": True,
                "ssl_cert": str(cert_browser),
            }
        },
    }

    opaque = resolve_browser_resource_provider_config("agentarts", raw_yaml)
    cfg_no_env = resolve_agentarts_config(opaque)
    assert cfg_no_env.endpoint == "browser.example.com"
    assert cfg_no_env.browser_name == "browser-name"
    assert cfg_no_env.api_key.get_secret_value() == "ext-secret"
    assert cfg_no_env.prewarm_count == 2
    assert cfg_no_env.max_sessions == 5
    assert cfg_no_env.verify_ssl is True
    assert cfg_no_env.ssl_cert == str(cert_browser)

    monkeypatch.setenv("AGENTARTS_BROWSER_ENDPOINT", "  https://env.example.com:8443/ ")
    monkeypatch.setenv("AGENTARTS_BROWSER_API_KEY", "env-secret-token")
    monkeypatch.setenv("AGENTARTS_BROWSER_PREWARM_COUNT", "3")
    monkeypatch.setenv("AGENTARTS_BROWSER_MAX_SESSIONS", "8")
    monkeypatch.setenv("AGENTARTS_BROWSER_VERIFY_SSL", "false")
    monkeypatch.setenv("AGENTARTS_BROWSER_SSL_CERT", str(cert_env))

    cfg_env = resolve_agentarts_config(opaque)
    assert cfg_env.endpoint == "env.example.com:8443"
    assert cfg_env.browser_name == "browser-name"
    assert cfg_env.api_key.get_secret_value() == "env-secret-token"
    assert cfg_env.prewarm_count == 3
    assert cfg_env.max_sessions == 8
    assert cfg_env.verify_ssl is False
    assert cfg_env.ssl_cert == str(cert_env)


def test_config_defaults_and_auth_header_prefix_safety_valve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default optional settings and explicit empty auth_header_prefix."""
    monkeypatch.setenv("AGENTARTS_BROWSER_ENDPOINT", "api.agentarts.test")
    monkeypatch.setenv("AGENTARTS_BROWSER_NAME", "demo_browser")
    monkeypatch.setenv("AGENTARTS_BROWSER_API_KEY", "ak-123456")

    cfg = resolve_agentarts_config()
    assert cfg.prewarm_count == 0
    assert cfg.max_sessions == -1
    assert cfg.verify_ssl is True
    assert cfg.ssl_cert == ""
    assert cfg.build_auth_header_value() == "Bearer ak-123456"

    monkeypatch.setenv("AGENTARTS_BROWSER_AUTH_HEADER_PREFIX", "")
    cfg_raw = resolve_agentarts_config()
    assert cfg_raw.build_auth_header_value() == "ak-123456"


@pytest.mark.parametrize(
    "raw_endpoint,expected",
    [
        ("  api.cloud.test  ", "api.cloud.test"),
        ("https://api.cloud.test/", "api.cloud.test"),
        ("https://api.cloud.test:443///", "api.cloud.test:443"),
        ("10.20.30.40:8443", "10.20.30.40:8443"),
    ],
)
def test_endpoint_normalization_valid(raw_endpoint: str, expected: str) -> None:
    cfg = AgentArtsBrowserConfig(
        endpoint=raw_endpoint,
        browser_name="br-1",
        api_key="secret",
    )
    assert cfg.endpoint == expected


@pytest.mark.parametrize(
    "bad_endpoint",
    [
        "",
        "   ",
        "http://insecure.example.com",
        "wss://ws.example.com",
        "api.example.com/v1/browsers",
        "api.example.com?foo=1",
        "api.example.com#frag",
        "bad host name",
        "api.example.com:99999",
        "api.example.com:0",
    ],
)
def test_endpoint_validation_rejects_invalid(bad_endpoint: str) -> None:
    with pytest.raises(ValidationError):
        AgentArtsBrowserConfig(
            endpoint=bad_endpoint,
            browser_name="br-1",
            api_key="secret",
        )


def test_required_fields_and_cross_field_validation(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        resolve_agentarts_config({})

    with pytest.raises(ValidationError):
        AgentArtsBrowserConfig(endpoint="a.test", browser_name="", api_key="k")

    with pytest.raises(ValidationError):
        AgentArtsBrowserConfig(endpoint="a.test", browser_name="br", api_key="   ")

    with pytest.raises(ValidationError):
        AgentArtsBrowserConfig(
            endpoint="a.test",
            browser_name="br",
            api_key="k",
            prewarm_count=3,
            max_sessions=2,
        )

    with pytest.raises(ValidationError):
        AgentArtsBrowserConfig(
            endpoint="a.test",
            browser_name="br",
            api_key="k",
            max_sessions=0,
        )

    # ssl_cert missing path -> error
    with pytest.raises(ValidationError):
        AgentArtsBrowserConfig(
            endpoint="a.test",
            browser_name="br",
            api_key="k",
            ssl_cert=str(tmp_path / "missing.pem"),
        )

    # ssl_cert pointing to directory -> error
    with pytest.raises(ValidationError):
        AgentArtsBrowserConfig(
            endpoint="a.test",
            browser_name="br",
            api_key="k",
            ssl_cert=str(tmp_path),
        )


def test_config_ssl_cert_unreadable_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cert_file = tmp_path / "locked.pem"
    cert_file.write_text("pem", encoding="utf-8")

    orig_open = Path.open

    def _deny_open(self: Path, *args, **kwargs):
        if self == cert_file:
            raise PermissionError("denied")
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _deny_open)
    with pytest.raises(ValidationError):
        AgentArtsBrowserConfig(
            endpoint="a.test",
            browser_name="br",
            api_key="k",
            ssl_cert=str(cert_file),
        )


def test_config_repr_str_and_logs_redact_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "super-secret-api-key-987654321"
    cfg = AgentArtsBrowserConfig(
        endpoint="api.test.internal",
        browser_name="br-01",
        api_key=secret,
    )
    rendered_repr = repr(cfg)
    rendered_str = str(cfg)
    assert secret not in rendered_repr
    assert secret not in rendered_str
    assert "Authorization" not in rendered_repr
    assert "***" in rendered_repr

    with caplog.at_level(logging.DEBUG):
        logging.getLogger("test.redaction").info("loaded %s", cfg)
    assert secret not in caplog.text
