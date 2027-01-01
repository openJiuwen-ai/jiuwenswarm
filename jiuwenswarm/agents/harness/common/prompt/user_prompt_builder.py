# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""User prompt helpers for multimodal image attachments.

The internal RunContext.extra image snapshot has three states: a nonempty
list supplies the current images; [] explicitly clears images for a new task
or a non-native route; None lets an interrupt answer inherit the pending
task's images once Core has restored its interruption context.

Readers inspect inputs.run_context before ctx.extra["run_context"]. The first
carrier containing the snapshot key wins, including [] and None. Only a key
absent from both carriers permits the legacy in-process ContextVar fallback.

Inheritance uses an adapter on the same live ModelContext. Window adapters
are process-local and are not restored by an interruption checkpoint alone.
If that adapter is missing, inheritance resolves to no images rather than
using another request's ContextVar; reading the image again requires it to
be attached again.
"""

from __future__ import annotations

import base64
import copy
import json
import logging
import mimetypes
import re
from collections.abc import Mapping
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree

from openjiuwen.core.context_engine.processor.forked.compressor.support.util import INTERNAL_USER_PREFIXES
from openjiuwen.core.foundation.llm import OPENJIUWEN_MESSAGE_ORIGIN_EXTERNAL_USER, OPENJIUWEN_MESSAGE_ORIGIN_METADATA
from openjiuwen.core.session import InteractiveInput
from openjiuwen.harness.prompts import resolve_language
from openjiuwen.harness.prompts.prompt_attachment_manager import (
    PROMPT_ATTACHMENT_HISTORY_METADATA_KEY,
    PromptAttachment,
    PromptAttachmentKind,
    hash_prompt_attachment,
)

from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
    HOST_USER_ORIGIN_EXTERNAL,
    HOST_USER_PROMPT_PREFIX_EN,
    HOST_USER_PROMPT_PREFIX_ZH,
)

from jiuwenswarm.common.paths import get_agent_root_dir

IMAGE_CONTENT_OMITTED = (
    "[Image content omitted from chat-model context. Use the original image "
    "path or a vision tool when image analysis is required.]"
)

_IMAGE_CONTENT_TYPES = frozenset({"image", "image_url", "input_image"})
_VISION_INLINE_IMAGE_MIME_TYPES = frozenset({
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
})
_MAX_VISION_INLINE_IMAGE_BYTES = 10 * 1024 * 1024
_MULTIMODAL_IMAGE_WINDOW_STATE = "jiuwenswarm_multimodal_image_window_state"
_MULTIMODAL_IMAGE_WINDOW_REGISTERED = "jiuwenswarm_multimodal_image_window_registered"
_MULTIMODAL_IMAGE_RUN_CONTEXT_KEY = "jiuwenswarm_multimodal_image_files"
USER_ORIGIN_ATTACHMENT_SECTION = "runtime.user_origin"
USER_ORIGIN_ATTACHMENT_HEADINGS = ("# User Request Origin", "# 用户请求来源")
_ORDINARY_USER_TYPE = "user input"
_USER_ORIGIN_ATTRIBUTES = ("type", "origin_kind")
_USER_MESSAGE_ATTRIBUTES = ("source", "type", "origin_kind", "timestamp", "preferred_response_language")
_USER_FILE_ATTRIBUTES = ("filename", "path", "original_path", "mime_type", "size_bytes")
_XML_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_CURRENT_MULTIMODAL_IMAGE_FILES: ContextVar[tuple[dict[str, Any], ...]] = ContextVar(
    "jiuwenswarm_current_multimodal_image_files",
    default=(),
)
logger = logging.getLogger(__name__)

# Status lines are shared by the model-facing toolHint and the user-facing
# fallback notice, so both languages keep the three reasons apart.
_IMAGE_INPUT_STATUS_MESSAGES = {
    "cn": {
        "disabled": "当前模型{model_label}已在配置中关闭原生图片输入。",
        "unsupported": "当前模型{model_label}的当前接口经检测不支持原生图片输入。",
        "unknown": "尚未确认当前模型{model_label}的接口是否支持原生图片输入。",
    },
    "en": {
        "disabled": (
            "Native image input is disabled in configuration for the current "
            "model{model_label}."
        ),
        "unsupported": (
            "The current model{model_label} interface did not accept native image "
            "input in the capability check."
        ),
        "unknown": (
            "It is not confirmed whether the current model{model_label} interface "
            "accepts native image input."
        ),
    },
}
_IMAGE_NOT_NATIVE_INPUT = {
    "cn": "本次图片未作为原生图片输入发送给主模型。",
    "en": "This image was not sent to the primary model as native image input.",
}
_IMAGE_TOOL_HINT_AVAILABLE = {
    "cn": (
        "请调用已配置的图片理解工具；"
        "优先使用 image_reading(local_url=mediaPath, prompt=question)，"
        "或使用 visual_question_answering(image_path_or_url=mediaPath, question=question)。"
    ),
    "en": (
        "Please call the configured image-understanding tool; "
        "prefer image_reading(local_url=mediaPath, prompt=question), "
        "or use visual_question_answering(image_path_or_url=mediaPath, question=question)."
    ),
}
_IMAGE_TOOL_HINT_UNAVAILABLE = {
    "cn": (
        "没有配置可用的视觉模型工具。"
        "请根据上述状态向用户说明本次无法直接读图的原因，不要猜测图片内容。"
        "能力未确认不等于模型不支持读图。"
    ),
    "en": (
        "No vision model tool is configured. "
        "Based on the status above, explain to the user why the image cannot be "
        "read directly this turn; do not guess image contents. "
        "Unconfirmed capability does not mean the model cannot read images."
    ),
}
_IMAGE_STEER_HINT = {
    "cn": (
        "这是当前任务的补充输入。转向队列只携带文本；上传的图片尚未读取。"
        "对 mediaItems 中的每一项，在描述或比较图片之前，请先用该条目的 mediaPath 调用 "
        "{invocation}。"
        "若读取失败或仅返回元数据，请说明失败原因，不要猜测图片内容。"
    ),
    "en": (
        "This is supplemental input for the current task. The steering queue carries text only; "
        "the uploaded images have not yet been read. For every entry in mediaItems, call "
        "{invocation} using that entry's mediaPath before describing or comparing the images. "
        "If reading fails or returns only metadata, explain the failure; do not guess image contents."
    ),
}
_IMAGE_TOOL_CONTEXT_PREFIX = {
    "cn": "\n\n图片附件上下文（供 ReAct 选择图片理解工具使用）：\n",
    "en": "\n\nImage attachment context (for ReAct to select an image-understanding tool):\n",
}
_IMAGE_STEER_DEFAULT_QUESTION = {
    "cn": "阅读附带的图片，并据此继续当前任务。",
    "en": "Read the attached images and use them to continue the current task.",
}


def is_image_content_block(part: Any) -> bool:
    if not isinstance(part, dict):
        return False
    block_type = str(part.get("type") or "").strip().lower()
    if block_type in _IMAGE_CONTENT_TYPES:
        return True
    return "image_url" in part or "image" in part


def extract_multimodal_image_files(params: Any) -> list[dict[str, Any]]:
    """Return normalized image-file records from a request payload."""

    if not isinstance(params, dict):
        return []

    candidates: list[Any] = []
    raw_media_items = params.get("media_items")
    if isinstance(raw_media_items, list):
        candidates.extend(raw_media_items)

    files = params.get("files")
    if isinstance(files, dict):
        uploaded_images = files.get("uploaded_images")
        if isinstance(uploaded_images, list):
            candidates.extend(uploaded_images)

    normalized: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for item in candidates:
        image = _normalize_image_file(item)
        if not image:
            continue
        path = image["path"]
        if path in seen_paths:
            continue
        seen_paths.add(path)
        normalized.append(image)
    return normalized


def image_input_status_message(
    status: str,
    model_label: str = "",
    language: str = "cn",
) -> str:
    """Describe the same image-input capability in prompts and fallback notices."""
    language = resolve_language(language)
    catalog = _IMAGE_INPUT_STATUS_MESSAGES.get(language, _IMAGE_INPUT_STATUS_MESSAGES["cn"])
    template = catalog.get(status, catalog["unknown"])
    return template.format(model_label=model_label)


def _image_tool_hint(
    image_input_status: str,
    vision_tool_available: bool,
    steer_image_tool: str | None,
    language: str = "cn",
) -> str:
    language = resolve_language(language)
    if steer_image_tool:
        invocation = (
            "read_file(file_path=mediaPath)"
            if steer_image_tool == "read_file"
            else "visual_question_answering(image_path_or_url=mediaPath, question=question)"
        )
        template = _IMAGE_STEER_HINT.get(language, _IMAGE_STEER_HINT["cn"])
        return template.format(invocation=invocation)
    if vision_tool_available:
        tool_hint = _IMAGE_TOOL_HINT_AVAILABLE.get(language, _IMAGE_TOOL_HINT_AVAILABLE["cn"])
    else:
        tool_hint = _IMAGE_TOOL_HINT_UNAVAILABLE.get(language, _IMAGE_TOOL_HINT_UNAVAILABLE["cn"])
    not_native = _IMAGE_NOT_NATIVE_INPUT.get(language, _IMAGE_NOT_NATIVE_INPUT["cn"])
    status_msg = image_input_status_message(image_input_status, language=language)
    sep = " " if language == "en" else ""
    return sep.join([status_msg, not_native, tool_hint])


def prepare_image_tool_inputs(
    params: Any,
    inputs: dict[str, Any],
    *,
    enable_read_image_multimodal: bool,
    vision_tool_available: bool,
    image_input_status: str = "unknown",
    steer_image_tool: str | None = None,
    language: str = "cn",
) -> dict[str, Any]:
    """Serialize image-tool context for both ordinary chat and text-only steer.

    Every caller reaches this point with the routing decision made, so the log
    line naming the route taken is emitted here, not during extraction.
    """
    language = resolve_language(language)
    native = enable_read_image_multimodal and steer_image_tool is None
    pending = inputs.get("_multimodal_image_files")
    image_files = pending if native and isinstance(pending, list) else []
    # An answer continues the pending task. None requests inheritance from its
    # existing model context; [] explicitly clears images for a new task.
    snapshot = image_files
    if native and not image_files and isinstance(inputs.get("query"), InteractiveInput):
        snapshot = None
    inputs = _with_multimodal_image_run_context(
        inputs, snapshot,
    )
    if native:
        pending = inputs.get("_multimodal_image_files")
        if isinstance(pending, list) and pending:
            logger.info(
                "Native image input enabled: %d image attachment(s) routed to the "
                "model context window",
                len(pending),
            )
        return inputs
    image_files = inputs.get("_multimodal_image_files")
    if not isinstance(image_files, list) or not image_files:
        image_files = extract_multimodal_image_files(params)
    if not image_files:
        return inputs
    query = inputs.get("query")
    if isinstance(query, str) and steer_image_tool is None and "jiuwenswarm_image_tool_context" in query:
        # A second pass over a query that already carries the tool context.
        return inputs
    if not isinstance(query, str):
        # Reachable: resume turns carry an InteractiveInput, not a string.
        logger.warning(
            "Native image input not in use (image_input_status=%s) and the "
            "image-understanding tool prompt could not be built (no text query): "
            "%d image attachment(s) not routed to the model",
            image_input_status,
            len(image_files),
        )
        return inputs

    params = params if isinstance(params, dict) else {}
    raw_question = params.get("query")
    if not isinstance(raw_question, str) or not raw_question.strip():
        raw_question = params.get("content")
    question = raw_question.strip() if isinstance(raw_question, str) else ""
    if steer_image_tool and not question:
        question = _IMAGE_STEER_DEFAULT_QUESTION.get(
            language, _IMAGE_STEER_DEFAULT_QUESTION["cn"]
        )
    first_path = str(image_files[0].get("path") or "").strip()
    if not first_path:
        # Defensive: _normalize_image_file drops records with no path.
        logger.warning(
            "Native image input not in use (image_input_status=%s) and the "
            "image-understanding tool prompt could not be built (no file path): "
            "%d image attachment(s) not routed to the model",
            image_input_status,
            len(image_files),
        )
        return inputs
    media_items = []
    for image_file in image_files:
        path = str(image_file.get("path") or "").strip()
        if not path:
            continue
        media_items.append({
            "type": "image",
            "filename": image_file.get("filename") or Path(path).name,
            "mediaPath": path,
            "mimeType": image_file.get("mime_type") or image_file.get("mimeType"),
        })
    if not media_items:
        # Defensive: the first_path guard above guarantees one item.
        logger.warning(
            "Native image input not in use (image_input_status=%s) and the "
            "image-understanding tool prompt could not be built (no usable file "
            "path): %d image attachment(s) not routed to the model",
            image_input_status,
            len(image_files),
        )
        return inputs
    tool_context = {
        "marker": "jiuwenswarm_image_tool_context",
        "mediaPath": first_path,
        "mediaItems": media_items,
        "question": question,
        "imageInputStatus": image_input_status,
        "toolHint": _image_tool_hint(
            image_input_status, vision_tool_available, steer_image_tool, language=language,
        ),
    }
    updated = dict(inputs)
    updated.pop("_multimodal_image_files", None)
    prefix = _IMAGE_TOOL_CONTEXT_PREFIX.get(language, _IMAGE_TOOL_CONTEXT_PREFIX["cn"])
    updated["query"] = (
        query
        + prefix
        + json.dumps(tool_context, ensure_ascii=False)
    )
    # Without a vision tool the same block tells the model to say it cannot
    # read the image, so that case must not be logged as routed to a tool.
    if steer_image_tool:
        logger.info(
            "Steering input: %d image attachment(s) routed to the %s tool prompt; "
            "the steering queue carries text only",
            len(media_items),
            steer_image_tool,
        )
    elif vision_tool_available:
        logger.info(
            "Native image input not in use (image_input_status=%s): %d image "
            "attachment(s) routed to the image-understanding tool prompt, not to "
            "the model context window",
            image_input_status,
            len(media_items),
        )
    else:
        logger.warning(
            "Native image input not in use (image_input_status=%s) and no "
            "image-understanding tool is configured: %d image attachment(s) reach "
            "the model as paths only, and the prompt instructs it to state that "
            "it cannot read them",
            image_input_status,
            len(media_items),
        )
    return updated


def _with_multimodal_image_run_context(
    inputs: dict[str, Any], image_files: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Carry a turn's image snapshot through the SDK's persistent task queue."""
    from dataclasses import fields

    from openjiuwen.core.common.run_context import normalize_run_context

    raw_run = inputs.get("run")
    run = dict(raw_run) if isinstance(raw_run, Mapping) else {}
    original = normalize_run_context(run.get("context"))
    context = (
        {item.name: getattr(original, item.name) for item in fields(original)}
        if original is not None else {}
    )
    extra = dict(context.get("extra") or {})
    # An explicit empty snapshot also prevents a later text-only turn from
    # inheriting images through a task's older ContextVar or window mutator.
    extra[_MULTIMODAL_IMAGE_RUN_CONTEXT_KEY] = (
        _normalize_image_files(image_files) if image_files is not None else None
    )
    context["extra"] = extra
    run["context"] = context
    return {**inputs, "run": run}


def multimodal_image_files_for_context(ctx: Any) -> list[dict[str, Any]]:
    """Resolve the first explicit snapshot using the module's image contract."""
    inputs = getattr(ctx, "inputs", None)
    run_context = inputs.get("run_context") if isinstance(inputs, Mapping) else getattr(inputs, "run_context", None)
    callback_extra = getattr(ctx, "extra", None)
    bridged = callback_extra.get("run_context") if isinstance(callback_extra, Mapping) else None
    for context in (run_context, bridged):
        extra = context.get("extra") if isinstance(context, Mapping) else getattr(context, "extra", None)
        if isinstance(extra, Mapping) and _MULTIMODAL_IMAGE_RUN_CONTEXT_KEY in extra:
            images = extra[_MULTIMODAL_IMAGE_RUN_CONTEXT_KEY]
            if images is None and isinstance(callback_extra, Mapping) and "_original_query" in callback_extra:
                # Core restores _original_query when loading an interruption.
                # Reuse that context's adapter, never another task's ContextVar.
                state = getattr(getattr(ctx, "context", None), _MULTIMODAL_IMAGE_WINDOW_STATE, None)
                if state is not None:
                    images, _ = state
            return _normalize_image_files(images if isinstance(images, list) else [])
    # In-process callers such as Team keep their existing context binding.
    return current_multimodal_image_files()


def set_current_multimodal_image_files(image_files: list[dict[str, Any]]) -> Any:
    """Bind request image files to the current Core model-call task."""

    return _CURRENT_MULTIMODAL_IMAGE_FILES.set(tuple(_normalize_image_files(image_files)))


def reset_current_multimodal_image_files(token: Any) -> None:
    try:
        _CURRENT_MULTIMODAL_IMAGE_FILES.reset(token)
    except ValueError:
        # Streaming teardown can run in a cancellation task different from
        # the request task that created the ContextVar token.
        pass


def current_multimodal_image_files() -> list[dict[str, Any]]:
    return list(_CURRENT_MULTIMODAL_IMAGE_FILES.get())


def prepare_multimodal_image_messages(
    messages: list[Any],
    image_files: list[dict[str, Any]] | None = None,
) -> tuple[list[Any], int]:
    images = _normalize_image_files(image_files or current_multimodal_image_files())
    if not images:
        return messages, 0

    target_index = _latest_user_message_index(messages)
    if target_index < 0:
        return messages, 0

    message = messages[target_index]
    content = (
        message.get("content")
        if isinstance(message, dict)
        else getattr(message, "content", None)
    )
    updated_content, injected = _append_image_files_to_content(content, images)
    if not injected:
        return messages, 0

    updated_messages = list(messages)
    updated_messages[target_index] = _copy_message_with_content(message, updated_content)
    return updated_messages, injected


def strip_image_content_blocks(content: Any) -> tuple[Any, int]:
    if not isinstance(content, list):
        return content, 0

    kept_parts: list[Any] = []
    removed = 0
    for part in content:
        if is_image_content_block(part):
            removed += 1
            continue
        kept_parts.append(part)

    if not removed:
        return content, 0
    if not kept_parts:
        return IMAGE_CONTENT_OMITTED, removed

    text_parts: list[str] = []
    for part in kept_parts:
        text = _text_from_content_part(part)
        if text is None:
            return kept_parts, removed
        if text:
            text_parts.append(text)
    return "\n".join(text_parts).strip() or IMAGE_CONTENT_OMITTED, removed


def strip_image_content_from_model_context(context: Any) -> int:
    removed_total = 0
    for message in context.get_messages():
        sanitized_content, removed = strip_image_content_blocks(
            getattr(message, "content", None)
        )
        if not removed:
            continue
        message.content = sanitized_content
        removed_total += removed
    return removed_total


def prepare_multimodal_image_context_window(
    window: Any,
    image_files: list[dict[str, Any]] | None = None,
    *,
    render_user_xml: bool = False,
) -> tuple[Any, int]:
    context_messages = list(getattr(window, "context_messages", []) or [])
    if render_user_xml:
        updated_messages, injected = _project_user_messages_as_xml(context_messages, image_files or [])
    else:
        updated_messages, injected = prepare_multimodal_image_messages(context_messages, image_files)
    if updated_messages is context_messages:
        return window, 0

    model_copy = getattr(window, "model_copy", None)
    if callable(model_copy):
        return model_copy(update={"context_messages": updated_messages}), injected
    window.context_messages = updated_messages
    return window, injected


async def _project_multimodal_image_window(context: Any, window: Any) -> Any:
    state = getattr(context, _MULTIMODAL_IMAGE_WINDOW_STATE, None)
    if state is None:
        return window
    images, render_user_xml = state
    return prepare_multimodal_image_context_window(window, images, render_user_xml=render_user_xml)[0]


def ensure_multimodal_image_window_mutator(
    context: Any,
    image_files: list[dict[str, Any]] | None = None,
    *,
    context_engine: Any,
    render_user_xml: bool = False,
) -> bool:
    """Register the shared projection and set its state for this live context."""
    if context is None:
        return False

    images = _normalize_image_files(
        image_files if image_files is not None else current_multimodal_image_files()
    )
    if not images and not render_user_xml:
        setattr(context, _MULTIMODAL_IMAGE_WINDOW_STATE, None)
        return False

    register = getattr(context_engine, "register_window_mutator", None)
    if not callable(register):
        return False
    if not getattr(context_engine, _MULTIMODAL_IMAGE_WINDOW_REGISTERED, False):
        register(_project_multimodal_image_window)
        setattr(context_engine, _MULTIMODAL_IMAGE_WINDOW_REGISTERED, True)

    # The callback is engine-wide. Data remains local to the live context.
    setattr(context, _MULTIMODAL_IMAGE_WINDOW_STATE, (images, render_user_xml))
    return True


def _read_user_envelope(content: str) -> tuple[dict[str, Any], str, dict[str, Any]] | None:
    """Read a host-rendered ordinary turn and its optional image-tool context."""
    prefixes = (HOST_USER_PROMPT_PREFIX_ZH, HOST_USER_PROMPT_PREFIX_EN)
    start, prefix = max((content.rfind(prefix), prefix) for prefix in prefixes)
    if start < 0:
        return None
    preamble = content[:start]
    if preamble and not (preamble.startswith("\n") and preamble.endswith("\n\n")):
        return None
    body = content[start + len(prefix):]
    try:
        envelope, end = json.JSONDecoder().raw_decode(body)
    except ValueError:
        return None
    if not isinstance(envelope, dict) or not isinstance(envelope.get("content"), str):
        return None
    if envelope.get("type") != _ORDINARY_USER_TYPE or envelope.get("origin_kind") != HOST_USER_ORIGIN_EXTERNAL:
        return None
    if not all(isinstance(envelope.get(name), str) for name in _USER_MESSAGE_ATTRIBUTES):
        return None

    tail = body[end:]
    if not tail.strip():
        return envelope, preamble.strip(), {}
    for marker in _IMAGE_TOOL_CONTEXT_PREFIX.values():
        if not tail.startswith(marker):
            continue
        try:
            tool_context = json.loads(tail[len(marker):])
        except ValueError:
            return None
        if isinstance(tool_context, dict) and tool_context.get("marker") == "jiuwenswarm_image_tool_context":
            return envelope, preamble.strip(), tool_context
    return None


def _xml_text(text: str) -> str:
    return _XML_CONTROL_CHARACTERS.sub(lambda match: f"\\u{ord(match[0]):04x}", text)


def _xml_record(parent: ElementTree.Element, tag: str, values: dict[str, Any]) -> None:
    attributes = ("url", "filename") if tag == "image" and "url" in values else _USER_FILE_ATTRIBUTES
    fields = {
        key: _xml_text(str(values[key]))
        for key in attributes if isinstance(values.get(key), (str, int))
    }
    ElementTree.SubElement(parent, tag, fields)


def _image_references(files: dict[str, Any], local_images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project remote references in upload order without passing URLs to local image readers."""
    items = files.get("uploaded_images")
    if not isinstance(items, list) or not any(isinstance(item, dict) and item.get("url") for item in items):
        return local_images
    remaining = {image["path"]: image for image in local_images}
    references = []
    seen_urls: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or item.get("type") not in (None, "image"):
            continue
        path = str(item.get("path") or "").strip()
        if path in remaining:
            references.append(remaining.pop(path))
            continue
        value = item.get("url")
        if not isinstance(value, str):
            continue
        url = value.strip()
        if url in seen_urls or any(char.isspace() for char in url):
            continue
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
                continue
        except ValueError:
            continue
        seen_urls.add(url)
        references.append({"url": url, "filename": item.get("filename")})
    references.extend(remaining.values())
    return references


def _render_user_message_with_context(
    envelope: dict[str, Any],
    preamble: str,
    tool_context: dict[str, Any],
    native_images: list[dict[str, Any]],
    *,
    origin_in_attachment: bool,
) -> str:
    attributes = {}
    for name in _USER_MESSAGE_ATTRIBUTES:
        if name in ("source", "timestamp") or (origin_in_attachment and name in _USER_ORIGIN_ATTRIBUTES):
            continue
        if name == "preferred_response_language" and envelope[name] in ("auto", "match"):
            continue
        attributes[name] = _xml_text(envelope[name])
    root = ElementTree.Element("request_context", attributes)
    if preamble:
        ElementTree.SubElement(root, "interaction_context").text = _xml_text(preamble)

    try:
        files = json.loads(envelope.get("files_updated_by_user") or "{}")
    except (TypeError, ValueError):
        files = {}
    if not isinstance(files, dict):
        files = {}
    documents = files.get("uploaded_documents")
    document_records = [item for item in documents if isinstance(item, dict)] if isinstance(documents, list) else []
    if document_records:
        block = ElementTree.SubElement(root, "files_updated_by_user")
        for item in document_records:
            _xml_record(block, "file", item)

    uploaded_images = extract_multimodal_image_files({"files": files})
    tool_images = [
        {"path": item.get("mediaPath"), "filename": item.get("filename"), "mime_type": item.get("mimeType")}
        for item in tool_context.get("mediaItems", []) if isinstance(item, dict)
    ]
    local_images = _normalize_image_files([*native_images, *uploaded_images, *tool_images])
    images = _image_references(files, local_images)
    if images:
        block = ElementTree.SubElement(root, "images")
        for item in images:
            _xml_record(block, "image", item)
    if tool_context:
        block = ElementTree.SubElement(root, "image_tool_context")
        for key in ("imageInputStatus", "mediaPath", "question", "toolHint"):
            value = tool_context.get(key)
            if isinstance(value, str) and value:
                ElementTree.SubElement(block, key).text = _xml_text(value)

    skills = envelope.get("skills_to_use")
    if isinstance(skills, list) and skills:
        block = ElementTree.SubElement(root, "skills_to_use")
        for skill in skills:
            if isinstance(skill, str) and skill:
                ElementTree.SubElement(block, "skill").text = _xml_text(skill)

    rendered_fields = {*_USER_MESSAGE_ATTRIBUTES, "content", "files_updated_by_user", "skills_to_use"}
    for key, value in envelope.items():
        if key not in rendered_fields and value:
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            ElementTree.SubElement(root, "metadata", {"name": _xml_text(key)}).text = _xml_text(text)
    if not root.attrib and len(root) == 0:
        return envelope["content"]
    context = ElementTree.tostring(root, encoding="unicode").replace("\r", "&#13;")
    return f"{context}\n\n{envelope['content']}"


def _project_user_messages_as_xml(
    messages: list[Any], image_files: list[dict[str, Any]],
) -> tuple[list[Any], int]:
    """Project user text, request metadata and images without changing stored messages."""
    changed = None
    injected = 0
    current_turn = True
    origin_in_attachment = _user_origin_is_in_window(messages)
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if not _is_user_message(message):
            continue
        metadata = message.get("metadata") if isinstance(message, dict) else getattr(message, "metadata", None)
        if isinstance(metadata, Mapping) and metadata.get(PROMPT_ATTACHMENT_HISTORY_METADATA_KEY):
            continue

        content = message.get("content") if isinstance(message, dict) else getattr(message, "content", None)
        images = image_files if current_turn else []
        current_turn = False
        if not isinstance(content, str):
            continue
        parsed = _read_user_envelope(content)
        if parsed is None:
            if not images:
                continue
            projected, count = _append_image_files_to_content(content, images)
            if not count:
                continue
            injected += count
        else:
            text = _render_user_message_with_context(*parsed, images, origin_in_attachment=origin_in_attachment)
            image_parts, _ = _native_image_parts(images)
            projected = [{"type": "text", "text": text}, *image_parts] if image_parts else text
            injected += len(image_parts)
        if changed is None:
            changed = list(messages)
        changed[index] = _copy_message_with_content(message, projected)
    return changed if changed is not None else messages, injected


def _normalize_image_files(image_files: list[dict[str, Any]] | tuple[Any, ...]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for item in image_files:
        image = _normalize_image_file(item)
        if not image:
            continue
        path = image["path"]
        if path in seen_paths:
            continue
        seen_paths.add(path)
        normalized.append(image)
    return normalized


def _normalize_image_file(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    item_type = item.get("type")
    if item_type is not None and item_type != "image":
        return None

    path = str(item.get("path") or "").strip()
    if not path:
        return None

    mime_type = str(item.get("mime_type") or item.get("mimeType") or "").strip().lower()
    if not mime_type:
        mime_type = mimetypes.guess_type(path)[0] or ""
    if mime_type not in _VISION_INLINE_IMAGE_MIME_TYPES:
        return None

    filename = str(item.get("filename") or Path(path).name).strip() or Path(path).name
    image: dict[str, Any] = {
        "type": "image",
        "filename": filename,
        "path": path,
        "mime_type": mime_type,
    }
    size_bytes = item.get("size_bytes")
    if isinstance(size_bytes, int):
        image["size_bytes"] = size_bytes
    return image


def _latest_user_message_index(messages: list[Any]) -> int:
    for index in range(len(messages) - 1, -1, -1):
        if _is_user_message(messages[index]):
            return index
    return -1


def _is_user_message(message: Any) -> bool:
    role = (
        message.get("role")
        if isinstance(message, dict)
        else getattr(message, "role", None)
    )
    if str(role or "").lower() == "user":
        return True
    return message.__class__.__name__ == "UserMessage"


def latest_external_user_envelope(messages: Any) -> dict[str, Any] | None:
    """Read the latest ordinary external user turn, skipping generated context."""
    if not isinstance(messages, (list, tuple)):
        return None

    for message in reversed(messages):
        if not _is_user_message(message):
            continue
        metadata = message.get("metadata") if isinstance(message, dict) else getattr(message, "metadata", None)
        metadata = metadata if isinstance(metadata, Mapping) else {}
        if metadata.get(PROMPT_ATTACHMENT_HISTORY_METADATA_KEY):
            continue
        content = message.get("content") if isinstance(message, dict) else getattr(message, "content", None)
        origin = metadata.get(OPENJIUWEN_MESSAGE_ORIGIN_METADATA)
        if origin != OPENJIUWEN_MESSAGE_ORIGIN_EXTERNAL_USER and isinstance(content, str):
            if content.lstrip().startswith(INTERNAL_USER_PREFIXES):
                continue
        parsed = _read_user_envelope(content) if isinstance(content, str) else None
        return parsed[0] if parsed is not None else None
    return None


def external_user_request_timestamp(messages: Any) -> str | None:
    """Return the latest ordinary external user's timestamp from raw history."""
    envelope = latest_external_user_envelope(messages)
    timestamp = envelope.get("timestamp") if envelope is not None else None
    return timestamp if isinstance(timestamp, str) and timestamp.strip() else None


def user_origin_attachment_content(*, chinese: bool) -> str:
    """Render the origin fields shared by ordinary external user turns."""
    heading = USER_ORIGIN_ATTACHMENT_HEADINGS[int(chinese)]
    return f"{heading}\n\n- type: {_ORDINARY_USER_TYPE}\n- origin_kind: {HOST_USER_ORIGIN_EXTERNAL}"


@lru_cache(maxsize=1)
def _user_origin_attachment_text_by_hash() -> dict[str, str]:
    expected: dict[str, str] = {}
    for chinese in (False, True):
        text = user_origin_attachment_content(chinese=chinese)
        attachment = PromptAttachment(
            id=USER_ORIGIN_ATTACHMENT_SECTION, section=USER_ORIGIN_ATTACHMENT_SECTION,
            session_id="", kind=PromptAttachmentKind.RUNTIME, content=text, content_kind="text/markdown",
        )
        expected[hash_prompt_attachment(attachment)] = text
    return expected


def _user_origin_is_in_window(messages: list[Any]) -> bool:
    """Keep inline origin fields as a fallback when the attachment is unavailable."""
    expected = _user_origin_attachment_text_by_hash()
    for message in messages:
        metadata = message.get("metadata") if isinstance(message, dict) else getattr(message, "metadata", None)
        if not isinstance(metadata, Mapping) or not metadata.get(PROMPT_ATTACHMENT_HISTORY_METADATA_KEY):
            continue
        state = metadata.get("state")
        if not isinstance(state, Mapping):
            continue
        digest = state.get(USER_ORIGIN_ATTACHMENT_SECTION)
        text = expected.get(digest) if isinstance(digest, str) else None
        content = message.get("content") if isinstance(message, dict) else getattr(message, "content", None)
        if text and isinstance(content, str) and text in content:
            return True
    return False


def _append_image_files_to_content(
    content: Any,
    image_files: list[dict[str, Any]],
) -> tuple[Any, int]:
    image_url_parts, injected_files = _native_image_parts(image_files)
    if not injected_files:
        return content, 0

    parts: list[Any] = [{"type": "text", "text": _build_query_file_text(content, injected_files)}]
    parts.extend(image_url_parts)
    return parts, len(injected_files)


def _native_image_parts(image_files: list[dict[str, Any]]) -> tuple[list[Any], list[dict[str, Any]]]:
    image_url_parts: list[Any] = []
    injected_files: list[dict[str, Any]] = []
    for image_file in image_files:
        data_uri = _image_data_uri_from_path(image_file["path"], image_file["mime_type"])
        if _append_image_url_part(image_url_parts, data_uri):
            injected_files.append(image_file)
    return image_url_parts, injected_files


def _build_query_file_text(content: Any, image_files: list[dict[str, Any]]) -> str:
    """Serialize the user query and attached images as a ``{query, file}`` JSON text block.

    The multimodal image content parts are appended separately; this text block gives the
    model both the original query and the image file paths in a single serialized payload.
    """

    payload = {
        "query": _content_to_query_text(content),
        "file": [
            {
                "filename": image_file["filename"],
                "path": image_file["path"],
                "mime_type": image_file["mime_type"],
            }
            for image_file in image_files
        ],
    }
    return json.dumps(payload, ensure_ascii=False)


def _content_to_query_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts: list[str] = []
        for part in content:
            text = _text_from_content_part(part)
            if text:
                texts.append(text)
        return "\n".join(texts)
    if content is None:
        return ""
    return str(content)


def _text_from_content_part(part: Any) -> str | None:
    if isinstance(part, str):
        return part
    if isinstance(part, dict) and isinstance(part.get("text"), str):
        return part["text"]
    return None


_SENSITIVE_IMAGE_PATH_PREFIXES = (
    "/etc",
    "/proc",
    "/sys",
    "/dev",
    "/root",
    "/boot",
)
_SENSITIVE_IMAGE_PATH_SEGMENTS = frozenset({".ssh", ".aws", ".gnupg", ".kube"})


def _is_blocked_inline_image_path(path: Path) -> bool:
    """Reject sensitive host paths and credential directories for inline image reading."""
    try:
        resolved = path.resolve()
    except OSError:
        return True
    posix_str = resolved.as_posix()
    for prefix in _SENSITIVE_IMAGE_PATH_PREFIXES:
        if posix_str != prefix and not posix_str.startswith(prefix + "/"):
            continue
        if prefix != "/root":
            return True
        try:
            agent_root = get_agent_root_dir().resolve()
        except (OSError, RuntimeError):
            return True
        if agent_root == Path("/root") or not resolved.is_relative_to(agent_root):
            return True
    lower_parts = {part.lower() for part in resolved.parts}
    if lower_parts & _SENSITIVE_IMAGE_PATH_SEGMENTS:
        return True
    name_lower = resolved.name.lower()
    if name_lower == ".env" or name_lower.startswith(".env."):
        return True
    return False


def _matches_inline_image_magic(data: bytes, mime_type: str) -> bool:
    """Verify file header magic bytes match the declared inline image MIME type."""
    if mime_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime_type == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if mime_type == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def _image_data_uri_from_path(path_text: str, mime_type: str) -> str:
    raw_text = (path_text or "").strip()
    if not raw_text or "\x00" in raw_text:
        return ""
    if mime_type not in _VISION_INLINE_IMAGE_MIME_TYPES:
        return ""
    path = Path(raw_text)
    if path.is_symlink() or _is_blocked_inline_image_path(path):
        logger.warning("Rejected unsafe multimodal image attachment path: %r", raw_text)
        return ""
    if not path.is_file():
        return ""
    try:
        size = path.stat().st_size
        if size <= 0 or size > _MAX_VISION_INLINE_IMAGE_BYTES:
            return ""
        data = path.read_bytes()
    except OSError:
        return ""
    if not data or len(data) > _MAX_VISION_INLINE_IMAGE_BYTES:
        return ""
    if not _matches_inline_image_magic(data, mime_type):
        logger.warning(
            "Rejected multimodal image attachment whose bytes do not match %s: %r",
            mime_type,
            raw_text,
        )
        return ""
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def _append_image_url_part(parts: list[Any], data_uri: str) -> bool:
    if not data_uri.startswith("data:image/"):
        return False
    parts.append({"type": "image_url", "image_url": {"url": data_uri}})
    return True


def _copy_message_with_content(message: Any, content: Any) -> Any:
    if isinstance(message, dict):
        updated = dict(message)
        updated["content"] = content
        return updated
    model_copy = getattr(message, "model_copy", None)
    if callable(model_copy):
        return model_copy(update={"content": content})
    updated = copy.copy(message)
    updated.content = content
    return updated
