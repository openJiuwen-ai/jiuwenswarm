"""Plugin-owned configuration persistence for the full-duplex application."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from jiuwenswarm.common.utils import get_env_file
from jiuwenswarm.dotenv_early import get_parsed_dotenv


SETTING_ENV_KEYS = {
    "vllm_omni_realtime_url": "VLLM_OMNI_REALTIME_URL",
    "vllm_omni_model": "VLLM_OMNI_MODEL_NAME",
    "vllm_omni_api_key": "VLLM_OMNI_API_KEY",
    "joyai_api_base": "JOYAI_API_BASE",
    "joyai_api_key": "JOYAI_API_KEY",
    "joyai_model": "JOYAI_MODEL_NAME",
    "qwen_omni_realtime_url": "QWEN_OMNI_REALTIME_URL",
    "qwen_omni_api_key": "QWEN_OMNI_API_KEY",
    "qwen_omni_model": "QWEN_OMNI_MODEL_NAME",
    "qwen_omni_voice": "QWEN_OMNI_VOICE",
    "doubao_realtime_url": "DOUBAO_REALTIME_URL",
    "doubao_model": "DOUBAO_REALTIME_MODEL",
    "doubao_voice": "DOUBAO_REALTIME_VOICE",
    "doubao_api_key": "DOUBAO_REALTIME_API_KEY",
    "reply_language": "VIDEO_DUPLEX_REPLY_LANGUAGE",
    "voice_protocol": "VOICE_PROTOCOL",
    "voice_asr_endpoint": "VOICE_ASR_ENDPOINT",
    "voice_tts_endpoint": "VOICE_TTS_ENDPOINT",
    "voice_api_key": "VOICE_API_KEY",
    "voice_asr_model": "VOICE_ASR_MODEL",
    "voice_tts_model": "VOICE_TTS_MODEL",
    "voice_tts_voice": "VOICE_TTS_VOICE",
}
FIELD_DEFAULTS = {
    "qwen_omni_realtime_url": "wss://dashscope.aliyuncs.com/api-ws/v1/realtime",
    "qwen_omni_model": "qwen3.5-omni-flash-realtime",
    "qwen_omni_voice": "Tina",
    "doubao_realtime_url": "wss://openspeech.bytedance.com/api/v3/realtime",
    "doubao_model": "1.3.0.0",  # NOSONAR: Seed model version identifier, not an IP address.
    "doubao_voice": "zh_female_vv_jupiter_bigtts",
}
SECRET_SETTINGS = {"vllm_omni_api_key", "joyai_api_key", "qwen_omni_api_key", "doubao_api_key", "voice_api_key"}
ALLOWED_REPLY_LANGUAGES = frozenset({"match", "zh-CN", "en"})
DEFAULTS = {
    "vllm_omni_realtime_url": "",
    "vllm_omni_model": "",
    "vllm_omni_api_key": "",
    "joyai_api_base": "",
    "joyai_api_key": "",
    "joyai_model": "",
    "qwen_omni_realtime_url": "",
    "qwen_omni_api_key": "",
    "qwen_omni_model": "",
    "qwen_omni_voice": "",
    "doubao_realtime_url": "",
    "doubao_model": "",
    "doubao_voice": "",
    "doubao_api_key": "",
    "reply_language": "match",
    "voice_protocol": "openai_http",
    "voice_asr_endpoint": "",
    "voice_tts_endpoint": "",
    "voice_api_key": "",
    "voice_asr_model": "",
    "voice_tts_model": "",
    "voice_tts_voice": "",
}


def _active_env_file() -> Path:
    return get_parsed_dotenv() or get_env_file()


def _persist_env_updates(updates: Mapping[str, str]) -> None:
    if not updates:
        return
    path = _active_env_file()
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True) if path.is_file() else []
    remaining = dict(updates)
    output: list[str] = []
    for line in lines:
        stripped = line.strip()
        key = next(
            (candidate for candidate in remaining if stripped.startswith(candidate + "=")),
            None,
        )
        if key is None:
            output.append(line)
            continue
        value = remaining.pop(key)
        output.append(
            f"{key}={json.dumps(value, ensure_ascii=False)}\n" if value else f"{key}=\n"
        )
    for key, value in remaining.items():
        output.append(
            f"{key}={json.dumps(value, ensure_ascii=False)}\n" if value else f"{key}=\n"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text("".join(output), encoding="utf-8")
    os.replace(temporary, path)


def realtime_provider() -> str:
    selected = (os.getenv("VIDEO_REALTIME_PROVIDER") or "").strip().casefold()
    return selected if selected in {"doubao", "vllm_omni_ws"} else "qwen_omni"


def _provider() -> str:
    mode = (os.getenv("VIDEO_LIVE_MODE") or "realtime").strip().casefold()
    return realtime_provider() if mode == "realtime" else "joyai"


def settings_payload(*, enabled: bool) -> dict[str, Any]:
    values = dict(DEFAULTS)
    values["video_live_provider"] = _provider()
    configured_secret_lengths: dict[str, int] = {}
    for key, env_key in SETTING_ENV_KEYS.items():
        raw = os.getenv(env_key)
        if raw is None or not raw.strip():
            continue
        if key in SECRET_SETTINGS:
            configured_secret_lengths[key] = len(raw.strip())
            values[key] = ""
        else:
            values[key] = raw.strip()
    if values["reply_language"] not in ALLOWED_REPLY_LANGUAGES:
        values["reply_language"] = DEFAULTS["reply_language"]
    return {
        "enabled": enabled,
        "values": values,
        "configured_secret_lengths": configured_secret_lengths,
        "defaults": dict(FIELD_DEFAULTS),
        "restart_required": False,
    }


def _validated_values(values: Mapping[str, Any]) -> dict[str, str]:
    allowed = {"video_live_provider", *SETTING_ENV_KEYS}
    unknown = set(values) - allowed
    if unknown:
        raise ValueError("unknown full-duplex settings: " + ", ".join(sorted(unknown)))

    normalized: dict[str, str] = {}
    for key, value in values.items():
        if not isinstance(value, str):
            raise ValueError(f"setting {key!r} must be a string")
        normalized[key] = value.strip()

    provider = normalized.get("video_live_provider", _provider())
    if provider not in {"joyai", "qwen_omni", "doubao", "vllm_omni_ws"}:
        raise ValueError("video_live_provider must be joyai, qwen_omni, doubao or vllm_omni_ws")
    protocol = normalized.get(
        "voice_protocol",
        (os.getenv("VOICE_PROTOCOL") or "openai_http").strip().casefold(),
    )
    if protocol not in {"native_ws", "openai_http"}:
        raise ValueError("voice_protocol must be native_ws or openai_http")
    if "reply_language" in normalized:
        if not normalized["reply_language"]:
            normalized["reply_language"] = DEFAULTS["reply_language"]
        elif normalized["reply_language"] not in ALLOWED_REPLY_LANGUAGES:
            raise ValueError("reply_language must be match, zh-CN, or en")
    for key, value in normalized.items():
        if len(value) > 4096:
            raise ValueError(f"setting {key!r} is too long")
    return normalized


def update_settings(values: Mapping[str, Any], *, clear_secrets: bool = False) -> None:
    normalized = _validated_values(values)
    provider = normalized.pop("video_live_provider", _provider())
    updates = {
        "VIDEO_LIVE_MODE": "joyai" if provider == "joyai" else "realtime",
        "VIDEO_REALTIME_PROVIDER": "" if provider == "joyai" else provider,
    }
    for key, value in normalized.items():
        if key in SECRET_SETTINGS and not value and not clear_secrets:
            continue
        updates[SETTING_ENV_KEYS[key]] = value
    os.environ.update(updates)
    _persist_env_updates(updates)


def reply_language() -> str:
    raw = (os.getenv(SETTING_ENV_KEYS["reply_language"]) or "").strip()
    return raw if raw in ALLOWED_REPLY_LANGUAGES else DEFAULTS["reply_language"]


def tool_language() -> str:
    """Resolve tool-result language from duplex setting; match uses preferred_language."""
    selected = reply_language()
    if selected in {"en", "zh-CN"}:
        return selected
    try:
        from jiuwenswarm.enterprise.config.preferred_language import (
            resolve_preferred_language,
        )

        raw = resolve_preferred_language()
    except Exception:
        raw = "zh"
    return "en" if raw == "en" else "zh-CN"


def set_enabled(enabled: bool) -> None:
    value = "true" if enabled else "false"
    os.environ["VIDEO_DUPLEX_ENABLED"] = value
    _persist_env_updates({"VIDEO_DUPLEX_ENABLED": value})
