"""Plugin-owned configuration persistence for the full-duplex application."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from jiuwenswarm.server.runtime.session.core_receipts import tool_language

from jiuwenswarm.common.utils import get_env_file
from jiuwenswarm.common.realtime_model_defaults import REALTIME_FIELD_DEFAULTS as FIELD_DEFAULTS
from jiuwenswarm.dotenv_early import get_parsed_dotenv


SETTING_ENV_KEYS = {
    "vllm_omni_realtime_url": "VLLM_OMNI_REALTIME_URL",
    "vllm_omni_model": "VLLM_OMNI_MODEL_NAME",
    "vllm_omni_api_key": "VLLM_OMNI_API_KEY",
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

SECRET_SETTINGS = {"qwen_omni_api_key", "doubao_api_key", "vllm_omni_api_key"}
ALLOWED_REPLY_LANGUAGES = frozenset({"match", "zh-CN", "en"})
DEFAULTS = {
    "vllm_omni_realtime_url": "",
    "vllm_omni_model": "",
    "vllm_omni_api_key": "",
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
    return selected if selected in {"doubao", "vllm_omni_ws"} else "qwen_omni"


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

    model_id = normalized.get("realtime_model_id")
    if model_id:
        normalized["video_live_provider"] = _selected_model(model_id)["connection"]["provider"]
    provider = normalized.get("video_live_provider", os.getenv("VIDEO_REALTIME_PROVIDER", "qwen_omni"))
    if provider not in {"qwen_omni", "doubao", "vllm_omni_ws"}:
        raise ValueError("video_live_provider must be qwen_omni, doubao or vllm_omni_ws")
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
    if provider == "vllm_omni_ws":
        os.environ.update({
            "VIDEO_REALTIME_PROVIDER": provider,
            "VLLM_OMNI_REALTIME_URL": connection["api_base"],
            "VLLM_OMNI_MODEL_NAME": connection["model_name"],
            "VLLM_OMNI_API_KEY": connection.get("api_key", ""),
        })
        return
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
