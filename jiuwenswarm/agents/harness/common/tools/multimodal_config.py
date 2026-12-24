# coding: utf-8
"""
多模态工具配置管理模块

运行时只读取已解析的配置，不再把凭据或能力开关写入、回读进程环境变量。
`.env` 仍可作为配置来源，但只在加载 `config.yaml` 时做 `${VAR}` 插值。

凭据只从 ``models.{audio/vision/video/image_gen}`` 读取，不再回退到
``embed`` 段的向量模型配置。
"""
from typing import Any


MULTIMODAL_TOOL_GROUPS = {
    "vision tools": ("image_ocr", "visual_question_answering"),
    "audio tools": ("audio_transcription", "audio_question_answering", "audio_metadata"),
    "video tool": ("video_understanding",),
    "generate_image tool": ("generate_image",),
    "generate_video tools": ("generate_video", "check_video_status"),
    "generate_visual tool": ("generate_visual",),
}
MULTIMODAL_TOOL_NAMES = frozenset(
    name for names in MULTIMODAL_TOOL_GROUPS.values() for name in names
)


def _parse_bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    return s in ("1", "true", "yes", "on")


def _get_model_config(config_base: dict[str, Any], model_type: str) -> dict[str, Any]:
    """
    从 config.yaml 中读取指定类型的模型配置

    Args:
        config_base: 配置字典
        model_type: 模型类型，如 'audio', 'vision', 'video'

    Returns:
        模型配置字典
    """
    if not isinstance(config_base, dict):
        return {}

    raw_models = config_base.get("models")
    if isinstance(raw_models, dict):
        inner = raw_models.get(model_type)
        if isinstance(inner, dict):
            mc = inner.get("model_config") or inner.get("model_client_config")
            if isinstance(mc, dict):
                return mc
        return {}

    if not isinstance(raw_models, list):
        return {}

    for block in raw_models:
        if isinstance(block, dict) and model_type in block:
            inner = block.get(model_type)
            if isinstance(inner, dict):
                mc = inner.get("model_config") or inner.get("model_client_config")
                if isinstance(mc, dict):
                    return mc
    return {}


_MULTIMODAL_MODEL_TYPES = ("audio", "vision", "video")


def _model_provider(model_config: dict[str, Any]) -> str:
    return str(
        model_config.get("client_provider")
        or model_config.get("model_provider")
        or ""
    ).strip()


def complete_multimodal_model_configured(
    config_base: dict[str, Any] | None, model_type: str
) -> bool:
    """Whether `models.{model_type}` has key, URL, model name, and provider."""
    if model_type not in _MULTIMODAL_MODEL_TYPES:
        return False
    if not isinstance(config_base, dict):
        return False
    mc = _get_model_config(config_base, model_type)
    api_key = str(mc.get("api_key") or "").strip()
    api_base = str(mc.get("api_base") or mc.get("base_url") or "").strip()
    model_name = str(mc.get("model_name") or mc.get("model") or "").strip()
    provider = _model_provider(mc)
    return bool(api_key and api_base and model_name and provider)


def _get_model_block(config_base: dict[str, Any] | None, model_type: str) -> dict[str, Any]:
    if not isinstance(config_base, dict):
        return {}
    raw_models = config_base.get("models")
    if isinstance(raw_models, dict):
        block = raw_models.get(model_type)
        return block if isinstance(block, dict) else {}
    if not isinstance(raw_models, list):
        return {}
    for item in raw_models:
        if isinstance(item, dict) and isinstance(item.get(model_type), dict):
            return item[model_type]
    return {}


def multimodal_model_enabled(
    config_base: dict[str, Any] | None, model_type: str
) -> bool:
    """Return whether this capability is on in resolved config.

    Personal edition reads ``models.{type}.enabled`` after yaml interpolation.
    Enterprise edition ignores workspace switches and leftover yaml flags:
    the current Agent template enables the capability by configuring a
    complete model in that slot.
    """
    if model_type not in _MULTIMODAL_MODEL_TYPES:
        return False

    from jiuwenswarm.enterprise import is_enterprise

    if is_enterprise():
        return complete_multimodal_model_configured(config_base, model_type)

    model_block = _get_model_block(config_base, model_type)
    if "enabled" in model_block:
        return _parse_bool(model_block.get("enabled"))

    # Deterministic compatibility for workspaces created before explicit flags.
    return complete_multimodal_model_configured(config_base, model_type)


def get_enabled_multimodal_model_config(
    config_base: dict[str, Any], model_type: str,
) -> dict[str, Any]:
    """Return the configured model only when the tool capability is ready."""
    if not (
        multimodal_model_enabled(config_base, model_type)
        and complete_multimodal_model_configured(config_base, model_type)
    ):
        return {}
    return _get_model_config(config_base, model_type)


def resolve_multimodal_connection(
    config_base: dict[str, Any] | None,
    model_type: str,
) -> dict[str, str]:
    """Resolve one multimodal connection from already-interpolated config.

    Process environment variables are not a runtime credential source;
    ``.env`` values must already be interpolated into ``config.yaml``
    placeholders by ``get_config()``.
    """
    if not isinstance(config_base, dict):
        config_base = {}

    mc = _get_model_config(config_base, model_type)
    api_key = str(mc.get("api_key") or "").strip()
    api_base = str(mc.get("api_base") or mc.get("base_url") or "").strip()
    model_name = str(mc.get("model_name") or mc.get("model") or "").strip()
    provider = _model_provider(mc)

    return {
        "api_key": api_key,
        "api_base": api_base,
        "model_name": model_name,
        "provider": provider,
        "endpoint_profile": str(mc.get("endpoint_profile") or "").strip(),
        "verify_ssl": mc.get("verify_ssl", True),
        "ssl_cert": mc.get("ssl_cert"),
        "timeout": mc.get("timeout", 1800),
    }
