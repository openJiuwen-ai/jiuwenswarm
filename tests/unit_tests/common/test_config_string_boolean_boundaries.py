"""Regression tests for string booleans entering through config boundaries.

``bool("false")`` is ``True``, so a value arriving as a JSON/RPC string, a
quoted YAML scalar, an HTTP query parameter or an environment variable used to
invert the switch it was meant to turn off.  Every reader below must route the
raw value through ``coerce_config_bool`` (issue #8061).
"""

from __future__ import annotations

import asyncio

import pytest

from jiuwenswarm.common import config as config_module
from jiuwenswarm.common.hooks_config import load_hooks_config

_FALSE_STRINGS = ["false", "0", "no", "off", ""]
_TRUE_STRINGS = ["true", "1", "yes", "on"]


@pytest.mark.parametrize("value", _FALSE_STRINGS)
def test_is_subagent_runtime_enabled_parses_false_strings(value):
    config = {"react": {"subagent_runtime": {"enabled": value}}}
    assert config_module.is_subagent_runtime_enabled(config) is False


@pytest.mark.parametrize("value", _TRUE_STRINGS)
def test_is_subagent_runtime_enabled_parses_true_strings(value):
    config = {"react": {"subagent_runtime": {"enabled": value}}}
    assert config_module.is_subagent_runtime_enabled(config) is True


def test_is_subagent_runtime_enabled_keeps_default_when_missing():
    assert config_module.is_subagent_runtime_enabled({"other": True}) is False
    assert config_module.is_subagent_runtime_enabled(
        {"react": {"subagent_runtime": {}}}
    ) is False


def _flat_model_entry(**overrides):
    return {
        "model_name": "demo",
        "api_base": "https://internal.example.com",
        "api_key": "k",
        "client_provider": "OpenAI",
        **overrides,
    }


@pytest.mark.parametrize("value", _FALSE_STRINGS)
def test_normalize_model_entry_verify_ssl_parses_false_strings(value):
    saved = config_module._normalize_model_entry(_flat_model_entry(verify_ssl=value))
    assert saved["model_client_config"]["verify_ssl"] is False


@pytest.mark.parametrize("value", _TRUE_STRINGS)
def test_normalize_model_entry_verify_ssl_parses_true_strings(value):
    saved = config_module._normalize_model_entry(_flat_model_entry(verify_ssl=value))
    assert saved["model_client_config"]["verify_ssl"] is True


@pytest.mark.parametrize(("value", "expected"), [("false", False), ("true", True)])
def test_get_sandbox_token_config_parses_use_random_token(
    monkeypatch, value, expected,
):
    monkeypatch.setattr(
        config_module,
        "get_config",
        lambda: {"sandbox": {"use_random_token": value}},
    )
    assert config_module.get_sandbox_token_config() == ("", expected)


@pytest.mark.parametrize("value", _FALSE_STRINGS)
def test_load_hooks_config_parses_disable_all_false_strings(value):
    config = load_hooks_config({"hooks": {"disable_all_hooks": value}})
    assert config.disable_all_hooks is False


@pytest.mark.parametrize("value", _TRUE_STRINGS)
def test_load_hooks_config_parses_disable_all_true_strings(value):
    config = load_hooks_config({"hooks": {"disable_all_hooks": value}})
    assert config.disable_all_hooks is True


def _dreaming_config(monkeypatch, enabled, *, env_value=None):
    from jiuwenswarm.agents.harness.common.memory.dreaming import sweeper

    monkeypatch.delenv("DREAMING_CODE_ENABLED", raising=False)
    monkeypatch.setattr(
        config_module,
        "get_config",
        lambda: {"memory": {"dreaming": {"code": {"enabled": enabled}}}},
    )
    if env_value is not None:
        monkeypatch.setenv("DREAMING_CODE_ENABLED", env_value)
    return sweeper.DreamingConfig.load("code")


@pytest.mark.parametrize("value", _FALSE_STRINGS)
def test_dreaming_config_parses_false_strings(monkeypatch, value):
    assert _dreaming_config(monkeypatch, value).enabled is False


@pytest.mark.parametrize("value", _TRUE_STRINGS)
def test_dreaming_config_parses_true_strings(monkeypatch, value):
    assert _dreaming_config(monkeypatch, value).enabled is True


@pytest.mark.parametrize(("env_value", "expected"), [("off", False), ("on", True)])
def test_dreaming_config_env_uses_same_boolean_vocabulary(
    monkeypatch, env_value, expected,
):
    assert _dreaming_config(monkeypatch, False, env_value=env_value).enabled is expected


class _RecordingChannel:
    def __init__(self):
        self.responses = []

    async def send_response(self, ws, req_id, *, ok, error=None, code=None, payload=None):
        self.responses.append({"ok": ok, "error": error, "code": code})


@pytest.mark.parametrize(
    "module_name",
    [
        "jiuwenswarm.common.config_panel.models_handlers",
        "jiuwenswarm.common.config_panel.tui_models_handlers",
    ],
)
def test_validate_model_parses_verify_ssl_string(monkeypatch, module_name):
    import importlib

    module = importlib.import_module(module_name)
    captured = {}

    def _build_probe(provider, api_key, api_base, **kwargs):
        captured.update(kwargs)
        return {}

    class _Model:
        def __init__(self, **_kwargs):
            pass

    class _ProbeResult:
        content = "ok"

    async def _probe(*_args, **_kwargs):
        return _ProbeResult()

    monkeypatch.setattr(module, "resolve_persisted_mcc_for_validate", lambda _model: {})
    monkeypatch.setattr(
        module, "resolve_model_config_obj_for_validate",
        lambda _model, _params: {}, raising=False,
    )
    monkeypatch.setattr(module, "build_probe_model_client_config", _build_probe)
    monkeypatch.setattr(module, "Model", _Model)
    monkeypatch.setattr(module, "probe_model_connection", _probe)

    channel = _RecordingChannel()
    params = {
        "api_base": "https://internal.example.com",
        "api_key": "k",
        "model": "demo",
        "model_provider": "OpenAI",
        "verify_ssl": "false",
    }
    asyncio.run(module.config_validate_model_handler(channel, None, "req-1", params))

    assert captured["verify_ssl"] is False
    assert channel.responses[-1]["ok"] is True
