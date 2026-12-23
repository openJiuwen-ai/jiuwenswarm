# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Localized public errors; internal diagnostics never become display text."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping

_LOGGER = logging.getLogger(__name__)
_ORGANIZATION_MESSAGES = {
    "PCS_ORGANIZATION_TIMEOUT": (
        "整理请求超时，此错误不会触发降级。",
        "The organization request timed out. This error does not trigger a downgrade.",
    ),
    "PCS_ORGANIZATION_REQUEST_FAILED": (
        "整理模型请求失败，不会因此降低整理档位。请确认所选模型可用后重试。",
        (
            "The organization model request failed. This error does not trigger a profile downgrade. "
            "Check model availability and retry."
        ),
    ),
    "PCS_ORGANIZATION_NO_BODY_CHANGE": (
        "整理结果没有新增或实质修改正文。",
        "The organization result did not add or materially edit a knowledge page.",
    ),
    "PCS_ORGANIZATION_EMPTY_BODY": ("整理后的正文为空。", "The organized knowledge page is empty."),
    "PCS_ORGANIZATION_BODY_HEADING": ("整理后的正文一级标题不符合要求。", "The organized page has an invalid top-level heading count."),
    "PCS_ORGANIZATION_INVALID_REFERENCE": (
        "整理结果有无效引用，本轮没有发布。",
        "The organized result contains an invalid reference and was not published.",
    ),
    "PCS_ORGANIZATION_INVALID_SOURCE_REFERENCE": (
        "正文引用无效，请修正或移除该引用后重新采集。",
        "The source text contains an invalid reference. Correct or remove it and collect again.",
    ),
    "PCS_ORGANIZATION_DIRECTORY_DESCRIPTION": (
        "整理结果缺少有效的目录说明。",
        "The organization result lacks a valid directory description.",
    ),
    "PCS_ORGANIZATION_DIRECTORY_NAVIGATION": ("整理后的目录导航不完整。", "The organized directory navigation is incomplete."),
    "PCS_ORGANIZATION_DIRECTORY_CAPACITY": ("整理后的目录子项数量超出上限。", "The organized directory exceeds its child-item limit."),
    "PCS_ORGANIZATION_MISSING_PAGE_TARGET": (
        "正文引用的页面未生成，本轮未发布该正文。",
        "A linked page was not generated. The referring page was not published.",
    ),
    "PCS_ORGANIZATION_BALANCED_RESPONSE": (
        "补问后的整理结果仍有缺项或无效字段。",
        "The corrected organization response still has missing or invalid entries.",
    ),
    "PCS_ORGANIZATION_UNASSIGNED_RESULT": (
        "无法确认该资料对应的整理成果，本轮未发布。",
        "The result could not be reliably assigned to this source and was not published.",
    ),
    "PCS_ORGANIZATION_FAILED": (
        "整理失败，该项留待下轮重试。",
        "Organization failed. This item remains eligible for the next collection.",
    ),
    "PCS_ORGANIZATION_CONFIG_INVALID": ("整理模型配置无效。", "The organization model configuration is invalid."),
    "PCS_ORGANIZATION_AUTHORIZATION_FAILED": ("整理模型鉴权失败。", "Authentication for the organization model failed."),
    "PCS_ORGANIZATION_RATE_LIMITED": ("整理模型请求受到限流。", "The organization model request was rate limited."),
    "PCS_ORGANIZATION_IO_FAILED": ("整理时读写文件失败。", "A file could not be read or written during organization."),
    "PCS_ORGANIZATION_PUBLICATION_FAILED": ("整理成果发布失败。", "The organized result could not be published."),
}
_FILE_CONVERSION_MESSAGE = (
    "文件转换后未通过大小或格式校验，请另存为支持的格式后重试。",
    "The converted file failed size or format validation. Save it in a supported format and retry.",
)
_MESSAGES = {
    "PCS_LOCAL_FILE_CONVERSION_INVALID": _FILE_CONVERSION_MESSAGE,
    "PCS_LOCAL_FILE_RUN_CONVERSION_INVALID": _FILE_CONVERSION_MESSAGE,
    "PCS_LOCAL_FILE_RUN_READ_FAILED": (
        "本轮未能读取或解析该文件，请检查格式、大小和访问权限。",
        "This file could not be read or parsed in this run. Check its format, size and permissions.",
    ),
    "vision_model_invalid": (
        "视觉模型不可用，请从已配置的模型中重新选择。",
        "The vision model is unavailable. Select a configured model again.",
    ),
    "vision_protocol_unsupported": (
        "当前辅助读图支持 OpenAI 兼容接口，请选择对应配置的模型。",
        "Auxiliary image reading supports OpenAI-compatible endpoints. Select a model with that configuration.",
    ),
    "vision_unsupported": (
        "该模型不支持图片输入，原设置保持不变。",
        "This model does not support image input. The previous setting is unchanged.",
    ),
    "vision_connection_failed": (
        "视觉模型连接或鉴权失败，原设置保持不变，可重新选择后重试。",
        "Vision connection or authentication failed. The previous setting is unchanged. Select again to retry.",
    ),
    "vision_timeout": (
        "视觉校验超时，原设置保持不变，可重新选择后重试。",
        "Vision validation timed out. The previous setting is unchanged. Select again to retry.",
    ),
    "vision_unconfirmed": (
        "未能确认模型可以理解图片，原设置保持不变，可重新选择后重试。",
        "Image understanding could not be confirmed. The previous setting is unchanged. Select again to retry.",
    ),
    "vision_model_changed": (
        "校验期间模型配置已改变，请重新选择并校验。",
        "The model configuration changed during validation. Select it again to validate.",
    ),
    "vision_selection_superseded": (
        "已忽略较早的视觉模型选择。",
        "An older vision model selection was ignored.",
    ),
    "config_invalid": (
        "PersonalContext 配置无效，请检查来源、时间范围和采集参数。",
        "Invalid PersonalContext configuration. Check the source, time range and collection settings.",
    ),
    "state_invalid": (
        "当前状态无法执行此操作，请等待任务结束后重试。",
        "The current state does not allow this operation. Wait for the task to finish and retry.",
    ),
    "file_error": (
        "无法读取或解析文件，请检查文件格式、大小和访问权限。",
        "Could not read or parse the file. Check its format, size and access permissions.",
    ),
    "audio_error": (
        "音频转写失败，请检查语音识别配置与音频文件后重试。",
        "Audio transcription failed. Check the speech recognition configuration and the audio file, then retry.",
    ),
    "video_error": (
        "视频转写失败，请检查语音识别配置与视频文件后重试。",
        "Video transcription failed. Check the speech recognition configuration and the video file, then retry.",
    ),
    "fetch_error": (
        "数据来源采集失败，请检查来源地址、网络和授权后重试。",
        "Could not collect from the source. Check its address, network and authorization, then retry.",
    ),
    "pipeline_error": (
        "内容处理失败，请重新采集。若仍失败，请查看运行日志。",
        "Content processing failed. Retry or check the run log if it fails again.",
    ),
    "publish_error": (
        "内容写入失败，请检查磁盘空间和目录写入权限后重试。",
        "Could not write the content. Check disk space and directory permissions, then retry.",
    ),
    "timeout": (
        "操作超时，请等待当前任务结束后刷新状态并重试。",
        "The operation timed out. Wait for the current task to finish, refresh the status and retry.",
    ),
    "unknown": (
        "PersonalContext 操作失败，请重试；若仍失败，请查看服务日志。",
        "PersonalContext operation failed. Please retry; if it fails again, check the service logs.",
    ),
    "parameter_invalid": (
        "请求参数无效，请检查输入内容后重试。",
        "Invalid request parameter. Check the input and retry.",
    ),
    "positive_integer": (
        "采集间隔和每次采集上限必须为正整数。",
        "The collection interval and item limit must be positive integers.",
    ),
    "duplicate_service": (
        "来源名称已存在，请使用其他名称。",
        "The source name already exists. Use a different name.",
    ),
    "not_configured": (
        "PersonalContext 尚未配置，请先开启总开关。",
        "PersonalContext is not configured. Turn on the master switch first.",
    ),
    "collection_disabled": (
        "采集已关闭，请开启采集开关后重试。",
        "PersonalContext collection is disabled. Turn on collection and retry.",
    ),
    "unknown_service": (
        "来源不存在，请刷新来源列表后重试。",
        "The source does not exist. Refresh the source list and retry.",
    ),
    "service_running": (
        "采集任务正在执行，请停止任务或等待结束后重试。",
        "A collection task is running. Stop it or wait for it to finish, then retry.",
    ),
    "service_limit": (
        "同一数据来源最多可添加 20 项，请删除不再使用的来源后重试。",
        "Each provider supports at most 20 sources. Remove an unused source and retry.",
    ),
    "model_invalid": (
        "所选模型不可用，请重新选择已配置的模型。",
        "The selected model is unavailable. Select a configured model again.",
    ),
    "authorization_required": (
        "请先完成数据来源授权，再创建采集来源。",
        "Authorize the provider before creating a collection source.",
    ),
    "authorization_failed": (
        "数据来源授权失败，请检查凭据和网络后重新授权。",
        "Provider authorization failed. Check the credentials and network, then authorize again.",
    ),
    "authorization_unsupported": (
        "该数据来源不支持此授权方式，请检查来源类型。",
        "This provider does not support this authorization method. Check the provider type.",
    ),
    "credentials_invalid": (
        "授权参数无效，请检查数据来源和所需凭据。",
        "Invalid authorization parameters. Check the provider and required credentials.",
    ),
    "config_file_error": (
        "配置文件读写失败，请检查文件格式、磁盘空间和访问权限。",
        "Could not read or write the configuration file. Check its format, disk space and access permissions.",
    ),
    **_ORGANIZATION_MESSAGES,
}
_CODE_REASONS = {
    "154000": "config_invalid",
    "154001": "state_invalid",
    "154002": "file_error",
    "154003": "fetch_error",
    "154004": "pipeline_error",
    "154005": "publish_error",
    "154006": "timeout",
    "BAD_REQUEST": "parameter_invalid",
}
_STATUS_REASONS = dict(
    zip(
        (
            "CONTEXT_PROACTIVE_CONFIG_INVALID",
            "CONTEXT_PROACTIVE_STATE_INVALID",
            "CONTEXT_PROACTIVE_FILE_EXECUTION_ERROR",
            "CONTEXT_PROACTIVE_FETCH_EXECUTION_ERROR",
            "CONTEXT_PROACTIVE_PIPELINE_EXECUTION_ERROR",
            "CONTEXT_PROACTIVE_PUBLISH_EXECUTION_ERROR",
            "CONTEXT_PROACTIVE_RUNTIME_TIMEOUT",
        ),
        (
            "config_invalid",
            "state_invalid",
            "file_error",
            "fetch_error",
            "pipeline_error",
            "publish_error",
            "timeout",
        ),
    )
)
_FILE_ITEM_REASONS = frozenset({
    "PCS_LOCAL_FILE_CONVERSION_INVALID", "PCS_LOCAL_FILE_RUN_CONVERSION_INVALID", "PCS_LOCAL_FILE_RUN_READ_FAILED",
})
# Collection run failures collapse into one of the Core stages below.  The Web
# channel renders the stage with its own translations, so only the stable
# identifier travels on the wire.
_STAGE_BY_REASON = {
    "config_invalid": "config",
    "parameter_invalid": "config",
    "state_invalid": "state",
    "file_error": "scan",
    "audio_error": "scan",
    "video_error": "scan",
    "fetch_error": "fetch",
    "pipeline_error": "pipeline",
    "publish_error": "publish",
    "timeout": "timeout",
    "unknown": "unknown",
    **dict.fromkeys(_FILE_ITEM_REASONS, "scan"),
    **dict.fromkeys(_ORGANIZATION_MESSAGES, "pipeline"),
    "PCS_ORGANIZATION_INVALID_REFERENCE": "validation",
    "PCS_ORGANIZATION_INVALID_SOURCE_REFERENCE": "validation",
    "PCS_ORGANIZATION_TIMEOUT": "timeout",
    "PCS_ORGANIZATION_CONFIG_INVALID": "config",
    "PCS_ORGANIZATION_PUBLICATION_FAILED": "publish",
}
_EMPTY_DIAGNOSTICS = {"code": "", "stage": ""}
_ITEM_KINDS = {
    "PCS_ORGANIZATION_INVALID_SOURCE_REFERENCE": "source_reference",
    # Only RUN reasons identify observations from this aborted run; the unqualified
    # conversion reason can be a persisted retry entry from a previous run.
    "PCS_LOCAL_FILE_RUN_CONVERSION_INVALID": "current_file",
    "PCS_LOCAL_FILE_RUN_READ_FAILED": "current_file",
    "PCS_ORGANIZATION_CONFIG_INVALID": "request",
    "PCS_ORGANIZATION_AUTHORIZATION_FAILED": "request",
    "PCS_ORGANIZATION_RATE_LIMITED": "request",
    "PCS_ORGANIZATION_REQUEST_FAILED": "request",
    "PCS_ORGANIZATION_TIMEOUT": "request",
}


def _resolve_error_key(error: object, reason: str | None = None) -> str:
    """Resolve a stable reason key from an error value, status name or code."""
    if isinstance(error, Mapping):
        code = error.get("code")
        status = error.get("status")
        message = error.get("message")
    else:
        code = getattr(error, "code", None)
        status = getattr(getattr(error, "status", None), "name", None)
        reason = reason or getattr(error, "pcs_reason", None)
        message = error if isinstance(error, str) else getattr(error, "message", None)
    if isinstance(error, str):
        # Allow only an exact known, bounded reason after the numeric prefix.
        match = re.match(r"^\[(\d+)\] ", error)
        code = match.group(1) if match else None
        message = error[match.end():] if match is not None else error
    if isinstance(message, str) and message in _ORGANIZATION_MESSAGES:
        return message
    if isinstance(message, str) and message in _FILE_ITEM_REASONS and str(code) == "154002":
        return message
    key = reason or _CODE_REASONS.get(str(code)) or _STATUS_REASONS.get(str(status))
    if isinstance(message, str) and message.startswith("音频转写失败"):
        return "audio_error"
    if isinstance(message, str) and message.startswith("视频转写失败"):
        return "video_error"
    return key if key in _MESSAGES else "unknown"


def _resolve_error_code(error: object) -> str:
    """Return only the stable numeric business code, never the raw reason text."""
    if isinstance(error, str):
        match = re.match(r"^\[(\d+)\] ", error)
        return match.group(1) if match else ""
    code = error.get("code") if isinstance(error, Mapping) else getattr(error, "code", None)
    return "" if code is None else str(code)


def describe_error(error: object) -> dict[str, str]:
    """Return the wire-safe business code and failure stage for one error."""
    if not error:
        return dict(_EMPTY_DIAGNOSTICS)
    key = _resolve_error_key(error)
    return {"code": _resolve_error_code(error), "stage": _STAGE_BY_REASON.get(key, "unknown")}


def localize_error(error: object, language: str, *, reason: str | None = None) -> str:
    """Resolve only explicit reason identifiers and stable Core status/code values."""
    key = _resolve_error_key(error, reason)
    return _MESSAGES[key][1 if language == "en" else 0]


def localize_payload(value: object, language: str) -> object:
    """Copy bounded status/history/authorization projections and translate errors only."""
    if isinstance(value, list):
        return [localize_payload(item, language) for item in value]
    if not isinstance(value, Mapping):
        return value
    result = {}
    # Collection run records keep ``last_error`` as the localized text the card
    # already shows, and gain the stable code/stage so the UI can explain where
    # the run failed instead of only saying "collection failed" (#7008).
    is_run_record = "run_state" in value
    for key, item in value.items():
        if key == "fetch_service_errors" and isinstance(item, Mapping):
            result[key] = {
                service: localize_error(error, language)
                for service, error in item.items()
            }
        elif key in {"last_error", "error"} and item:
            result[key] = (
                {**item, "message": localize_error(item, language)}
                if isinstance(item, Mapping)
                else localize_error(item, language)
            )
        elif key == "message" and "code" in value:
            result[key] = localize_error(value, language)
        else:
            result[key] = localize_payload(item, language)
    if is_run_record:
        diagnostics = describe_error(value.get("last_error"))
        result["last_error_code"] = diagnostics["code"]
        result["last_error_stage"] = diagnostics["stage"]
    if isinstance(value.get("item_ref"), str):
        item_kind = _ITEM_KINDS.get(_resolve_error_key(value))
        if item_kind is not None:
            result["kind"] = item_kind
    return result


def log_error(error: BaseException) -> None:
    """Retain a redacted diagnostic without credentials or credential-bearing causes."""
    # Header values can contain spaces (Basic auth) and semicolons (cookies).
    # Drop the rest of that diagnostic line rather than leaking a second value.
    message = re.sub(
        r"(?i)[\"']?(?:authorization|cookie)[\"']?\s*[:=][^\r\n]*",
        "[REDACTED]",
        str(error),
    ).replace("\r", " ").replace("\n", " ")
    message = re.sub(r"(?i)bearer\s+[^\s,;]+", "[REDACTED]", message)
    message = re.sub(
        r"""(?ix)["']?(?:api[_\ -]?key|(?:access[_\ -]?|refresh[_\ -]?)?token|"""
        r"""pat|secret|password|authorization|cookie|credentials?)["']?\s*[:=]\s*"""
        r"""(?:"[^"]*"|'[^']*'|[^\s,;]+)""",
        "[REDACTED]",
        message,
    )
    message = re.sub(r"https?://[^\s]+", "[URL REDACTED]", message)
    _LOGGER.warning(
        "PersonalContext error (%s): %s", type(error).__name__, message[:512]
    )
