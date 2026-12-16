# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import pytest

from jiuwenswarm.common.voice.config import TtsConfig
from jiuwenswarm.common.voice_matching import load_tts_voice_catalog


@pytest.mark.parametrize(
    ("provider", "url", "endpoint"),
    [
        ("cosyvoice", "https://tts.example.test/v1/", "https://tts.example.test/v1/audio/speech"),
        ("cosyvoice", "https://tts.example.test/v1/audio/speech/", "https://tts.example.test/v1/audio/speech"),
        ("qwen_omni", "wss://tts.example.test/realtime?model=omni", "wss://tts.example.test/realtime?model=omni"),
    ],
)
def test_tts_config_preserves_expected_provider_endpoint(provider: str, url: str, endpoint: str) -> None:
    catalog = load_tts_voice_catalog(provider)

    assert TtsConfig(url, "test-key", catalog.default_model, catalog.default_voice, provider).endpoint == endpoint


@pytest.mark.parametrize(
    ("provider", "url", "error"),
    [
        ("cosyvoice", "https://tts.example.test/v1/audio/transcriptions", "ASR endpoint"),
        ("cosyvoice", "https://user:pass@tts.example.test/v1", "valid"),
        ("cosyvoice", "https://tts.example.test/v1#fragment", "valid"),
        ("qwen_omni", "https://tts.example.test/realtime", "valid WebSocket"),
    ],
)
def test_tts_config_rejects_unusable_endpoint(provider: str, url: str, error: str) -> None:
    catalog = load_tts_voice_catalog(provider)
    config = TtsConfig(url, "test-key", catalog.default_model, catalog.default_voice, provider)

    with pytest.raises(ValueError, match=error):
        config.validate()


def test_tts_config_rejects_incompatible_voice() -> None:
    catalog = load_tts_voice_catalog("cosyvoice")
    config = TtsConfig("https://tts.example.test/v1", "test-key", catalog.default_model, "unlisted-voice")

    with pytest.raises(ValueError, match="compatible"):
        config.validate()
