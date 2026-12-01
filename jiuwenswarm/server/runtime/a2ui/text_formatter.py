# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Format A2UI responses into plain text for fallback paths."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from a2ui.schema.constants import A2UI_OPEN_TAG

from jiuwenswarm.server.runtime.a2ui.parser import (
    may_contain_a2ui_content,
    strip_tagged_a2ui_blocks,
)
from jiuwenswarm.server.runtime.a2ui.types import A2UIResponsePart, A2UIValidationResult


def _literal_value(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    for key in (
        "literalString",
        "literalNumber",
        "literalBoolean",
        "valueString",
        "valueNumber",
        "valueBoolean",
    ):
        if key in value:
            return str(value[key])
    return None


_CHART_SUMMARY_MAX_ITEMS = 8
_CHART_SUMMARY_MAX_TEXT = 128
_CHART_SUMMARY_MAX_VALUE = 32
_CHART_SUMMARY_MAX_LINE = 240


def _truncate_summary_text(value: Any, limit: int = _CHART_SUMMARY_MAX_TEXT) -> str:
    text = str(value)
    if len(text) <= limit:
        return text
    return f"{text[:limit]}..."


def _bounded_line(line: str) -> str:
    return _truncate_summary_text(line, _CHART_SUMMARY_MAX_LINE)


def _chart_literal_string(spec: Any) -> str | None:
    if not isinstance(spec, dict):
        return None
    value = spec.get("literalString")
    return value if isinstance(value, str) else None


def _chart_literal_array(spec: Any) -> list[Any] | None:
    if not isinstance(spec, dict):
        return None
    value = spec.get("literalArray")
    return value if isinstance(value, list) else None


def _chart_binding_path(spec: Any) -> str | None:
    if not isinstance(spec, dict):
        return None
    value = spec.get("path")
    return value if isinstance(value, str) else None


def _chart_sample(values: list[Any], limit: int = _CHART_SUMMARY_MAX_TEXT) -> str:
    shown = [_truncate_summary_text(value, limit) for value in values[:_CHART_SUMMARY_MAX_ITEMS]]
    if len(values) > _CHART_SUMMARY_MAX_ITEMS:
        shown.append("...")
    return ", ".join(shown)


def _chart_series_summary(item: Any) -> str | None:
    if not isinstance(item, dict):
        return None
    name = item.get("name")
    if not isinstance(name, str) or not name:
        return None
    label = _truncate_summary_text(name)
    data = item.get("data")
    if isinstance(data, list):
        sample = _chart_sample(data, _CHART_SUMMARY_MAX_VALUE)
        return f"{label} [{sample}]"
    return label


def _summarize_chart_props(props: dict[str, Any]) -> list[str]:
    chart_type = props.get("type")
    type_label = chart_type if isinstance(chart_type, str) else "unknown"
    title = _chart_literal_string(props.get("title"))
    title_path = _chart_binding_path(props.get("title"))
    header = f"Chart ({type_label})"
    if title:
        header = f"{header}: {_truncate_summary_text(title, 256)}"
    elif title_path:
        header = f"{header}: title bound to {_truncate_summary_text(title_path)}"
    lines = [_bounded_line(header)]

    categories = _chart_literal_array(props.get("categories"))
    categories_path = _chart_binding_path(props.get("categories"))
    series = _chart_literal_array(props.get("series"))
    series_path = _chart_binding_path(props.get("series"))

    if categories is not None:
        line = f"categories ({len(categories)})"
        if categories:
            line = f"{line}: {_chart_sample(categories)}"
        lines.append(_bounded_line(line))
    elif categories_path:
        lines.append(
            _bounded_line(f"categories bound to {_truncate_summary_text(categories_path)}")
        )

    if series is not None:
        total_points = 0
        for item in series:
            if isinstance(item, dict) and isinstance(item.get("data"), list):
                total_points += len(item["data"])
        summaries = [
            summary
            for summary in (_chart_series_summary(item) for item in series[:_CHART_SUMMARY_MAX_ITEMS])
            if summary
        ]
        if len(series) > _CHART_SUMMARY_MAX_ITEMS:
            summaries.append("...")
        line = f"series ({len(series)})"
        if summaries:
            line = f"{line}: {', '.join(summaries)}"
        lines.append(_bounded_line(line))
        lines.append(f"total points: {total_points}")
    elif series_path:
        lines.append(
            _bounded_line(f"series bound to {_truncate_summary_text(series_path)}")
        )
    return lines


def _extract_component_text(component_node: dict[str, Any]) -> list[str]:
    component = component_node.get("component")
    if not isinstance(component, dict):
        return []

    snippets: list[str] = []
    for component_name, props in component.items():
        if not isinstance(props, dict):
            continue
        if component_name == "Text":
            text = _literal_value(props.get("text"))
            if text:
                snippets.append(text)
        elif component_name in {"TextField", "CheckBox", "Slider"}:
            label = _literal_value(props.get("label"))
            if label:
                snippets.append(label)
        elif component_name == "MultipleChoice":
            for option in props.get("options") or []:
                if isinstance(option, dict):
                    label = _literal_value(option.get("label"))
                    if label:
                        snippets.append(label)
        elif component_name == "Button":
            action = props.get("action")
            if isinstance(action, dict) and action.get("name"):
                snippets.append(f"Action: {action['name']}")
        elif component_name == "Chart":
            snippets.extend(_summarize_chart_props(props))
    return snippets


def _summarize_messages(messages: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        if "beginRendering" in message:
            payload = message["beginRendering"]
            surface_id = payload.get("surfaceId", "default") if isinstance(payload, dict) else "default"
            lines.append(f"A2UI surface: {surface_id}")
        elif "surfaceUpdate" in message:
            payload = message["surfaceUpdate"]
            components = payload.get("components") if isinstance(payload, dict) else None
            for component in components or []:
                if isinstance(component, dict):
                    lines.extend(_extract_component_text(component))
        elif "dataModelUpdate" in message:
            payload = message["dataModelUpdate"]
            contents = payload.get("contents") if isinstance(payload, dict) else None
            for entry in contents or []:
                if not isinstance(entry, dict):
                    continue
                value = _literal_value(entry)
                if value:
                    lines.append(f"{entry.get('key')}: {value}")
        elif "deleteSurface" in message:
            payload = message["deleteSurface"]
            surface_id = payload.get("surfaceId", "default") if isinstance(payload, dict) else "default"
            lines.append(f"A2UI surface deleted: {surface_id}")
    return lines


def _escape_summary_line(line: str) -> str:
    """Quote a bare summary line that itself parses as an A2UI payload.

    Extracted literal text may look like a raw A2UI message (for example a
    Text literal holding ``{"deleteSurface": ...}``); left as-is it would be
    re-detected and re-degraded on a second formatting pass, breaking the
    idempotence the publication path relies on.
    """
    stripped = line.strip()
    if stripped.startswith(("{", "[")) and may_contain_a2ui_content(stripped):
        return f'"{line}"'
    return line


def format_for_text_channel(
    content: str,
    *,
    parse_response: Callable[[str], list[A2UIResponsePart]],
    validate_response: Callable[[str], A2UIValidationResult],
) -> str:
    if A2UI_OPEN_TAG in (content or ""):
        validation = validate_response(content)
        if not validation.valid:
            return strip_tagged_a2ui_blocks(content)
    try:
        parts = parse_response(content)
    except Exception:
        return ""
    lines: list[str] = []
    for part in parts:
        if part.kind == "text" and part.text.strip():
            lines.append(part.text.strip())
            continue
        if part.kind != "a2ui":
            continue
        summary = _summarize_messages(part.messages or [])
        if summary:
            lines.extend(summary)
    return "\n".join(
        _escape_summary_line(line) for line in lines if line
    ).strip()


__all__ = ["format_for_text_channel"]
