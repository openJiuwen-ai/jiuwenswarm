# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""主对话与独立视觉模型的 max_tokens 模板及装配回归测试。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from jiuwenswarm.common.config import resolve_env_vars


_REPO_CONFIG = (
    Path(__file__).resolve().parents[3]
    / "jiuwenswarm"
    / "resources"
    / "config.yaml"
)


def _load_repo_config() -> dict:
    raw = yaml.safe_load(_REPO_CONFIG.read_text(encoding="utf-8")) or {}
    return resolve_env_vars(raw)


def test_repo_template_defaults_and_vision_max_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openjiuwen.core.foundation.llm import ModelRequestConfig

    from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
        build_vision_model_config,
    )

    monkeypatch.setenv("VISION_API_KEY", "vision-key")
    monkeypatch.setenv("VISION_API_BASE", "https://vision.example/v1")
    monkeypatch.setenv("VISION_MODEL_NAME", "vision-model")
    monkeypatch.delenv("MAX_TOKENS", raising=False)
    monkeypatch.delenv("VISION_MAX_TOKENS", raising=False)
    config = _load_repo_config()
    models = config["models"]

    request_config = ModelRequestConfig(**models["defaults"][0]["model_config_obj"])
    vision_config = build_vision_model_config(config)

    assert request_config.max_tokens == 64000
    assert vision_config is not None
    assert vision_config.max_tokens == 64000
    for model_type in ("video", "audio", "image_gen"):
        assert "max_tokens" not in models[model_type]["model_config_obj"]


def test_repo_template_max_tokens_env_overrides_are_independent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAX_TOKENS", "32000")
    monkeypatch.setenv("VISION_MAX_TOKENS", "16000")
    monkeypatch.setenv("VISION_API_KEY", "vision-key")
    monkeypatch.setenv("VISION_API_BASE", "https://vision.example/v1")
    monkeypatch.setenv("VISION_MODEL_NAME", "vision-model")
    config = _load_repo_config()
    assert config["models"]["defaults"][0]["model_config_obj"]["max_tokens"] == "32000"
    assert config["models"]["vision"]["model_config_obj"]["max_tokens"] == "16000"

    from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
        build_vision_model_config,
    )

    vision_config = build_vision_model_config(config)
    assert vision_config is not None
    assert vision_config.max_tokens == 16000


def test_max_tokens_values_bypass_secret_decryption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MAX_TOKENS 含 token 子串，但它是数值而不是待解密的访问令牌。"""
    calls: list[str] = []

    class SpyCrypto:
        def decrypt(self, value: str) -> str:
            calls.append(value)
            return value

    class Registry:
        @staticmethod
        def get_instance():
            return Registry()

        @staticmethod
        def get_crypto_provider():
            return SpyCrypto()

    import sys
    from types import SimpleNamespace

    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.extensions.registry",
        SimpleNamespace(ExtensionRegistry=Registry),
    )
    monkeypatch.setenv("MAX_TOKENS", "32000")
    monkeypatch.setenv("VISION_MAX_TOKENS", "16000")

    assert resolve_env_vars("${MAX_TOKENS:-64000}") == "32000"
    assert resolve_env_vars("${VISION_MAX_TOKENS:-64000}") == "16000"
    assert calls == []  # 证明从未被送进 crypto.decrypt()


def test_vision_yaml_max_tokens_overrides_stale_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
        build_vision_model_config,
    )

    monkeypatch.setenv("VISION_MAX_TOKENS", "1200")
    config = {
        "models": {
            "vision": {
                "model_client_config": {
                    "api_key": "vision-key",
                    "api_base": "https://vision.example/v1",
                    "model_name": "vision-model",
                },
                "model_config_obj": {"max_tokens": "16000"},
            }
        }
    }

    vision_config = build_vision_model_config(config)

    assert vision_config is not None
    assert vision_config.max_tokens == 16000


def test_vision_legacy_env_path_applies_and_clears_max_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
        apply_vision_model_config_from_yaml,
    )

    config = {
        "models": {
            "vision": {
                "model_client_config": {},
                "model_config_obj": {"max_tokens": "24000"},
            }
        }
    }
    apply_vision_model_config_from_yaml(config)
    assert os.environ["VISION_MAX_TOKENS"] == "24000"

    monkeypatch.delenv("VISION_MAX_TOKENS", raising=False)
    apply_vision_model_config_from_yaml({"models": {"vision": {}}})
    assert "VISION_MAX_TOKENS" not in os.environ


def test_team_vision_params_include_yaml_max_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.swarm.providers import tools

    config = {
        "models": {
            "vision": {
                "model_client_config": {
                    "api_key": "vision-key",
                    "api_base": "https://vision.example/v1",
                    "model_name": "vision-model",
                },
                "model_config_obj": {"max_tokens": "16000"},
            }
        }
    }
    for name in ("VISION_API_BASE", "VISION_MODEL_NAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VISION_BASE_URL", "https://stale.example/v1")
    monkeypatch.setenv("VISION_MODEL", "stale-model")

    params = tools.vision_model_config_params(config)

    assert params["base_url"] == "https://vision.example/v1"
    assert params["model"] == "vision-model"
    assert params["max_tokens"] == 16000
