"""Plugin-owned configuration persistence for the full-duplex application."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from jiuwenswarm.common.utils import get_env_file
from jiuwenswarm.dotenv_early import get_parsed_dotenv


SETTING_ENV_KEYS = {
    "realtime_model_id": "VIDEO_REALTIME_MODEL_ID",
    "qwen_omni_realtime_url": "QWEN_OMNI_REALTIME_URL",
    "qwen_omni_api_key": "QWEN_OMNI_API_KEY",
    "qwen_omni_model": "QWEN_OMNI_MODEL_NAME",
    "qwen_omni_voice": "QWEN_OMNI_VOICE",
    "doubao_realtime_url": "DOUBAO_REALTIME_URL",
    "doubao_model": "DOUBAO_REALTIME_MODEL",
    "doubao_voice": "DOUBAO_REALTIME_VOICE",
    "doubao_api_key": "DOUBAO_REALTIME_API_KEY",
    "reply_language": "VIDEO_DUPLEX_REPLY_LANGUAGE",
}
FIELD_DEFAULTS = {
    "qwen_omni_realtime_url": "wss://dashscope.aliyuncs.com/api-ws/v1/realtime",
    "qwen_omni_model": "qwen3.5-omni-flash-realtime",
    "qwen_omni_voice": "Tina",
    "doubao_realtime_url": "wss://openspeech.bytedance.com/api/v3/realtime",
    "doubao_model": "1.3.0.0",  # NOSONAR: Seed model version identifier, not an IP address.
    "doubao_voice": "zh_female_vv_jupiter_bigtts",
}
SECRET_SETTINGS = {"qwen_omni_api_key", "doubao_api_key"}
ALLOWED_REPLY_LANGUAGES = frozenset({"match", "zh-CN", "en"})
DEFAULTS = {
    "realtime_model_id": "",
    "qwen_omni_realtime_url": "",
    "qwen_omni_api_key": "",
    "qwen_omni_model": "",
    "qwen_omni_voice": "",
    "doubao_realtime_url": "",
    "doubao_model": "",
    "doubao_voice": "",
    "doubao_api_key": "",
    "reply_language": "match",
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
    _apply_selected_model()
    selected = (os.getenv("VIDEO_REALTIME_PROVIDER") or "").strip().casefold()
    return "doubao" if selected == "doubao" else "qwen_omni"


def _provider() -> str:
    return realtime_provider()


def settings_payload(*, enabled: bool) -> dict[str, Any]:
    from jiuwenswarm.common.multimodal_models import MultimodalError

    values = dict(DEFAULTS)
    try:
        values["video_live_provider"] = _provider()
    except (ValueError, KeyError, MultimodalError):
        values["video_live_provider"] = os.getenv("VIDEO_REALTIME_PROVIDER", "qwen_omni")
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

    provider = normalized.get("video_live_provider", os.getenv("VIDEO_REALTIME_PROVIDER", "qwen_omni"))
    if provider not in {"qwen_omni", "doubao"}:
        raise ValueError("video_live_provider must be qwen_omni or doubao")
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
    model_id = normalized.get("realtime_model_id")
    if model_id:
        _selected_model(model_id)
    provider = normalized.pop("video_live_provider", os.getenv("VIDEO_REALTIME_PROVIDER", "qwen_omni"))
    updates = {
        "VIDEO_REALTIME_PROVIDER": provider,
    }
    for key, value in normalized.items():
        if key in SECRET_SETTINGS and not value and not clear_secrets:
            continue
        updates[SETTING_ENV_KEYS[key]] = value
    os.environ.update(updates)
    _persist_env_updates(updates)


def _selected_model(model_id: str) -> dict:
    from jiuwenswarm.common.multimodal_store import MultimodalStore

    model = MultimodalStore().read(model_id)["model"]
    if model.get("purpose") != "realtime":
        raise ValueError("Selected model does not support realtime sessions")
    return model


def _apply_selected_model() -> None:
    model_id = os.getenv("VIDEO_REALTIME_MODEL_ID", "").strip()
    if not model_id:
        return
    connection = _selected_model(model_id)["connection"]
    provider = connection["provider"]
    prefix = "DOUBAO_REALTIME" if provider == "doubao" else "QWEN_OMNI"
    os.environ.update({
        "VIDEO_REALTIME_PROVIDER": provider,
        ("DOUBAO_REALTIME_URL" if provider == "doubao" else "QWEN_OMNI_REALTIME_URL"): connection["api_base"],
        prefix + "_API_KEY": connection["api_key"],
        ("DOUBAO_REALTIME_MODEL" if provider == "doubao" else "QWEN_OMNI_MODEL_NAME"): connection["model_name"],
        prefix + "_VOICE": connection.get("voice", ""),
    })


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


def image_input_enabled() -> bool:
    model_id = os.getenv("VIDEO_REALTIME_MODEL_ID", "").strip()
    if not model_id:
        return True
    capabilities = _selected_model(model_id).get("capabilities", [])
    return not capabilities or "realtime_vision" in capabilities
