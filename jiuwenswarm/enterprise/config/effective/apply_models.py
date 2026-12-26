"""将 ``EffectiveEnterpriseConfig`` 中的模型模板写入 config 快照（覆盖 ``config.yaml`` 对应槽位）。"""

from __future__ import annotations

import copy
import logging
from typing import Any

from .schemas import (
    EffectiveEnterpriseConfig,
    TemplateRefSlot,
)

logger = logging.getLogger(__name__)

EXEC_PREFIX = "exec:"

SLOT_TO_CONFIG_KEY: dict[TemplateRefSlot, str] = {
    TemplateRefSlot.DEFAULT_MODEL: "default",
    TemplateRefSlot.VISION_MODEL: "vision",
    TemplateRefSlot.AUDIO_MODEL: "audio",
    TemplateRefSlot.VIDEO_MODEL: "video",
    TemplateRefSlot.IMAGE_GEN_MODEL: "image_gen",
}
_ENTERPRISE_MULTIMODAL_SLOTS = ("vision", "audio", "video", "image_gen")


def model_headers_from_data(data: Any) -> dict[str, str] | None:
    """读取 ``model_template.data.headers``，供 ``model_client_config.custom_headers`` 使用。"""
    if not isinstance(data, dict):
        return None
    raw = data.get("headers")
    if not isinstance(raw, dict) or not raw:
        return None
    headers: dict[str, str] = {}
    for raw_name, raw_value in raw.items():
        name = str(raw_name).strip()
        if not name or not isinstance(raw_value, str):
            continue
        headers[name] = raw_value
    return headers or None


def model_entity_to_config_entry(entity: dict[str, Any]) -> dict[str, Any]:
    """将 ``model_template`` 行转为 ``get_default_models`` 兼容的条目。

    ``retry_count`` 只写入 ``model_client_config.max_retries`` 作为兼容字段
    （SDK 仍固定 0，不由此驱动）。执行护栏的 ``transient_max_retries`` 与开关
    由执行护栏模板持有，模型套用不再改 ``execution_guard``。
    """
    parameters = entity.get("parameters")
    if not isinstance(parameters, dict):
        parameters = {}

    mcc: dict[str, Any] = {
        "api_base": str(entity.get("api_base") or "").strip(),
        "api_key": str(entity.get("api_key") or "").strip(),
        "model_name": str(entity.get("model_id") or "").strip(),
        "client_provider": str(entity.get("model_provider") or "").strip(),
        "timeout": entity.get("timeout", 1800),
        "verify_ssl": bool(entity.get("verify_ssl", False)),
    }
    # Template api_key is a database plaintext field, not a config.yaml
    # declaration surface: an "exec:" string here is undefined input that
    # resolve_env_vars would otherwise treat as a command to run. Reject it
    # and fall back to an empty key rather than executing DB-sourced text.
    if mcc["api_key"].startswith(EXEC_PREFIX):
        logger.warning(
            "[enterprise] model template %s api_key looks like an exec: reference; "
            "references only support config.yaml — treating it as empty",
            str(entity.get("template_name") or entity.get("template_id") or "?"),
        )
        mcc["api_key"] = ""
    headers = model_headers_from_data(entity.get("data"))
    if headers:
        # Same trust boundary as api_key above: template headers come from the
        # database, and the registry routes custom_headers.* values through
        # resolve_env_vars — an "exec:" string there would be executed. Drop
        # offending headers with a warning instead.
        offending = [name for name, value in headers.items() if str(value).startswith(EXEC_PREFIX)]
        for name in offending:
            logger.warning(
                "[enterprise] model template %s header %s looks like an exec: reference; "
                "references only support config.yaml — dropping the header",
                str(entity.get("template_name") or entity.get("template_id") or "?"),
                name,
            )
            headers.pop(name)
        if headers:
            mcc["custom_headers"] = headers
    retry_count = entity.get("retry_count")
    if retry_count is not None:
        mcc["max_retries"] = retry_count

    template_id = str(entity.get("template_id") or "").strip()
    template_name = str(entity.get("template_name") or "").strip()
    return {
        "template_name": template_name,
        "template_id": template_id,
        # 与 Gateway models.list 对齐：用 template_id 作为可切换的稳定业务 id。
        "model_id": template_id,
        "alias": template_name,
        "model_client_config": mcc,
        "model_config_obj": parameters,
    }


def embedding_entity_to_config_section(entity: dict[str, Any]) -> dict[str, str]:
    """将 ``embedding_template`` 行转为 ``config.yaml`` 的 ``embed`` 配置段。"""
    return {
        "embed_api_key": str(entity.get("api_key") or "").strip(),
        "embed_base_url": str(entity.get("api_base") or "").strip(),
        "embed_model": str(entity.get("model_id") or "").strip(),
    }


def _valid_model_entries(entities: list[Any]) -> list[dict[str, Any]]:
    """过滤并转换有效模型实体；跳过缺少 model_name 的条目。"""
    entries: list[dict[str, Any]] = []
    for entity in entities:
        if not isinstance(entity, dict):
            continue
        candidate = model_entity_to_config_entry(entity)
        mcc = candidate.get("model_client_config") or {}
        if not str(mcc.get("model_name") or "").strip():
            continue
        entries.append(candidate)
    return entries


def apply_enterprise_llm_models_to_config(
    config_base: dict[str, Any],
    enterprise: EffectiveEnterpriseConfig,
) -> tuple[dict[str, Any], bool]:
    """深拷贝 ``config_base`` 并写入企业大模型槽位；返回 ``(merged, applied_any)``。

    * ``default_model``：展开槽位内**全部**有效模板到 ``models.defaults``，供用户面切换；
      ``models.default`` / ``react`` 仍取列表**首项**作为启动默认。
    * 其余模型槽位：仍只取首项写入 ``SLOT_TO_CONFIG_KEY`` 对应键。
    * 视觉 / 音频 / 视频 / 生图：先清掉工作区残留槽位，模板配了才写回。
    """
    merged = copy.deepcopy(config_base)
    models_section = merged.get("models")
    if not isinstance(models_section, dict):
        models_section = {}
        merged["models"] = models_section
    for slot_name in _ENTERPRISE_MULTIMODAL_SLOTS:
        models_section.pop(slot_name, None)

    if not enterprise.models:
        return merged, False

    applied = False
    default_entries: list[dict[str, Any]] = []

    for slot, entities in enterprise.models.items():
        if not isinstance(entities, list):
            entities = [entities] if isinstance(entities, dict) else []
        try:
            slot_key = TemplateRefSlot(slot)
        except ValueError:
            continue
        config_key = SLOT_TO_CONFIG_KEY.get(slot_key)
        if not config_key:
            continue

        entries = _valid_model_entries(entities)
        if not entries:
            continue

        # 各槽位 config 键仍写首项；default 额外保留全量，供后面写入 models.defaults。
        if config_key == "default":
            default_entries = entries
        first = entries[0]
        mcc = first.get("model_client_config") or {}
        slot_config = {
            "model_client_config": dict(mcc),
            "model_config_obj": dict(first.get("model_config_obj") or {}),
        }
        if config_key in _ENTERPRISE_MULTIMODAL_SLOTS:
            slot_config["enabled"] = True
        models_section[config_key] = slot_config
        applied = True

    if default_entries:
        # Template slots replace the same config.yaml sections wholesale; an
        # exec: reference stored there would be dropped silently while the
        # user assumes it still applies. Surface the loss before overwriting.
        for section in ("defaults", "default"):
            existing = models_section.get(section)
            legacy_entries = (
                existing if isinstance(existing, list)
                else ([existing] if isinstance(existing, dict) else [])
            )
            for item in legacy_entries:
                if not isinstance(item, dict):
                    continue
                mcc = item.get("model_client_config") or {}
                api_key = str(mcc.get("api_key") or "")
                if api_key.startswith(EXEC_PREFIX):
                    logger.warning(
                        "[enterprise] config.yaml models.%s api_key uses an exec: reference; "
                        "the enterprise template for the default model slot replaces this section "
                        "and the reference will not take effect",
                        section,
                    )
        models_section["defaults"] = default_entries
        models_section["default"] = default_entries[0]
        react = merged.get("react")
        if isinstance(react, dict):
            mcc = default_entries[0].get("model_client_config") or {}
            if mcc.get("model_name"):
                react["model_name"] = mcc["model_name"]
            if mcc:
                react["model_client_config"] = dict(mcc)
            mco = default_entries[0].get("model_config_obj")
            if isinstance(mco, dict) and mco:
                react["model_config_obj"] = dict(mco)

    return merged, applied


def apply_enterprise_embedding_to_config(
    config_base: dict[str, Any],
    enterprise: EffectiveEnterpriseConfig,
) -> tuple[dict[str, Any], bool]:
    """深拷贝 ``config_base`` 并写入企业向量模型槽位；返回 ``(merged, applied_any)``。"""
    merged = copy.deepcopy(config_base)
    embedding_entities = getattr(enterprise, "embedding", None)
    if isinstance(embedding_entities, dict):
        embedding_entities = [embedding_entities]
    if not isinstance(embedding_entities, list):
        return merged, False

    for entity in embedding_entities:
        if not isinstance(entity, dict):
            continue
        embed_section = embedding_entity_to_config_section(entity)
        if not all(embed_section.values()):
            continue
        merged["embed"] = embed_section
        return merged, True

    return merged, False


def apply_enterprise_models_to_config(
    config_base: dict[str, Any],
    enterprise: EffectiveEnterpriseConfig,
) -> tuple[dict[str, Any], bool]:
    """深拷贝 ``config_base`` 并依次写入企业大模型与向量模型槽位。"""
    merged, llm_applied = apply_enterprise_llm_models_to_config(config_base, enterprise)
    merged, embedding_applied = apply_enterprise_embedding_to_config(merged, enterprise)
    return merged, llm_applied or embedding_applied
