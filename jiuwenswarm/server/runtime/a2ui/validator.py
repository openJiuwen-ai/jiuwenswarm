# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A2UI schema and runtime semantic validation."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from typing import Any

from jiuwenswarm.server.runtime.a2ui.parser import (
    coerce_message_list,
    iter_tagged_block_bodies,
)
from jiuwenswarm.server.runtime.a2ui.types import A2UIResponsePart, A2UIValidationResult


def _normalize_data_path(path: Any) -> str:
    if not isinstance(path, str) or not path.strip() or path == "/":
        return "/"
    return "/" + path.strip("/")


def _join_data_path(base_path: str, key: str) -> str:
    normalized_base = _normalize_data_path(base_path)
    if key == ".":
        return normalized_base
    if normalized_base == "/":
        return f"/{key}"
    return f"{normalized_base}/{key}"


def _validate_value_map_keys(entries: Any, path: str) -> None:
    if not isinstance(entries, list):
        return
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        if not isinstance(key, str):
            continue
        if key in seen:
            raise ValueError(f"Duplicate dataModelUpdate key at {path}: {key}")
        seen.add(key)
        nested = entry.get("valueMap")
        if isinstance(nested, list):
            _validate_value_map_keys(nested, _join_data_path(path, key))


def _index_data_model_entries(
    entries: Any,
    path: str,
    index: dict[str, list[dict[str, Any]]],
) -> None:
    if not isinstance(entries, list):
        return
    index[_normalize_data_path(path)] = entries
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        nested = entry.get("valueMap")
        if isinstance(key, str) and isinstance(nested, list):
            _index_data_model_entries(nested, _join_data_path(path, key), index)


def _build_data_model_index(messages: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = {}
    for message in messages:
        update = message.get("dataModelUpdate")
        if not isinstance(update, dict):
            continue
        path = _normalize_data_path(update.get("path", "/"))
        _index_data_model_entries(update.get("contents"), path, index)
    return index


def _iter_templates(value: Any) -> list[dict[str, Any]]:
    templates: list[dict[str, Any]] = []
    if isinstance(value, dict):
        template = value.get("template")
        if isinstance(template, dict):
            templates.append(template)
        for nested in value.values():
            templates.extend(_iter_templates(nested))
    elif isinstance(value, list):
        for nested in value:
            templates.extend(_iter_templates(nested))
    return templates


def _iter_component_references(value: Any, component_ids: set[str]) -> list[str]:
    refs: list[str] = []
    if isinstance(value, str):
        if value in component_ids:
            refs.append(value)
    elif isinstance(value, dict):
        explicit_list = value.get("explicitList")
        if isinstance(explicit_list, list):
            refs.extend(item for item in explicit_list if isinstance(item, str) and item in component_ids)
        template = value.get("template")
        if isinstance(template, dict):
            component_id = template.get("componentId")
            if isinstance(component_id, str) and component_id in component_ids:
                refs.append(component_id)
        for nested in value.values():
            refs.extend(_iter_component_references(nested, component_ids))
    elif isinstance(value, list):
        for nested in value:
            refs.extend(_iter_component_references(nested, component_ids))
    return refs


def _component_subtree_ids(
    root_component_id: str,
    components_by_id: dict[str, dict[str, Any]],
) -> list[str]:
    visited: set[str] = set()
    ordered: list[str] = []
    stack = [root_component_id]
    component_ids = set(components_by_id)
    while stack:
        component_id = stack.pop()
        if component_id in visited or component_id not in components_by_id:
            continue
        visited.add(component_id)
        ordered.append(component_id)
        refs = _iter_component_references(components_by_id[component_id], component_ids)
        stack.extend(reversed(refs))
    return ordered


def _iter_binding_paths(value: Any) -> list[str]:
    paths: list[str] = []
    if isinstance(value, dict):
        for key, nested in value.items():
            if key == "dataBinding":
                continue
            if key == "path" and isinstance(nested, str):
                paths.append(nested)
                continue
            paths.extend(_iter_binding_paths(nested))
    elif isinstance(value, list):
        for nested in value:
            paths.extend(_iter_binding_paths(nested))
    return paths


def _component_has_template(value: Any) -> bool:
    return bool(_iter_templates(value))


def _is_valid_template_item_path(path: str) -> bool:
    if not path.startswith("/"):
        return True
    return path in {"/item", "/text", "/label"} or path.startswith(
        ("/item/", "/text/", "/label/")
    )


def _template_path_requires_object_item(path: str) -> bool:
    if path in {"", "."}:
        return False
    normalized = path
    for prefix in ("/item/", "./", "/"):
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix):]
            break
    return bool(normalized and normalized not in {".", "item", "text", "label"})


def _entry_is_object_like(entry: dict[str, Any]) -> bool:
    if isinstance(entry.get("valueMap"), list):
        return True
    value = entry.get("valueString")
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return False
        return isinstance(parsed, dict)
    return False


def _validate_template_runtime_semantics(messages: list[dict[str, Any]]) -> None:
    data_model_index = _build_data_model_index(messages)
    for message in messages:
        update = message.get("dataModelUpdate")
        if isinstance(update, dict):
            _validate_value_map_keys(update.get("contents"), _normalize_data_path(update.get("path", "/")))

    for message in messages:
        surface_update = message.get("surfaceUpdate")
        if not isinstance(surface_update, dict):
            continue
        components = surface_update.get("components")
        if not isinstance(components, list):
            continue
        components_by_id = {
            component.get("id"): component
            for component in components
            if isinstance(component, dict) and isinstance(component.get("id"), str)
        }
        for component in components_by_id.values():
            for template in _iter_templates(component):
                template_component_id = template.get("componentId")
                data_binding = template.get("dataBinding")
                if not isinstance(template_component_id, str) or not isinstance(data_binding, str):
                    continue
                binding_path = _normalize_data_path(data_binding)
                paths: list[str] = []
                for component_id in _component_subtree_ids(template_component_id, components_by_id):
                    if _component_has_template(components_by_id[component_id]):
                        raise ValueError(
                            "A2UI v0.8 nested templates are not supported by the Web renderer; "
                            f"found a template inside template {template_component_id!r}. "
                            "Flatten repeated item content into fields on the outer item, or use "
                            "explicit child components inside the template."
                        )
                    component_paths = _iter_binding_paths(components_by_id[component_id])
                    for path in component_paths:
                        if not _is_valid_template_item_path(path):
                            raise ValueError(
                                "A2UI template component paths must be item-relative; "
                                f"found {path!r} under template {template_component_id!r}. "
                                "Use paths like 'name', 'price', or '/item/name' so the "
                                "React renderer can resolve the clicked item's data."
                            )
                    paths.extend(component_paths)

                entries = data_model_index.get(binding_path)
                if not entries or not any(_template_path_requires_object_item(path) for path in paths):
                    continue
                primitive_keys = [
                    entry.get("key")
                    for entry in entries
                    if isinstance(entry, dict) and not _entry_is_object_like(entry)
                ]
                if primitive_keys:
                    raise ValueError(
                        "A2UI template dataBinding must resolve to a collection of item objects; "
                        f"{binding_path} contains primitive entries {primitive_keys!r}. "
                        'Encode repeated items as one collection key with indexed valueMap entries, '
                        'for example key "0", key "1", each containing a nested valueMap.'
                    )


_CHART_ALLOWED_PROPS = frozenset(
    {"type", "title", "categories", "series", "xAxis", "yAxis", "stacked", "legend", "height"}
)
_CHART_TYPES = frozenset({"line", "bar", "column", "pie", "scatter", "area"})
_CHART_STACKED_TYPES = frozenset({"bar", "column", "area"})
_CHART_NULLABLE_TYPES = frozenset({"line", "bar", "column", "area"})
_CHART_SERIES_ALLOWED_PROPS = frozenset({"name", "data"})
_CHART_AXIS_ALLOWED_PROPS = frozenset({"show", "title"})
_CHART_LEGEND_ALLOWED_PROPS = frozenset({"show", "position"})
_CHART_LEGEND_POSITIONS = frozenset({"top", "bottom"})
_CHART_MAX_SERIES = 8
_CHART_MAX_CATEGORIES = 2000
_CHART_MAX_POINTS_PER_SERIES = 2000
_CHART_MAX_TOTAL_POINTS = 10000
_CHART_MAX_TITLE_LENGTH = 256
_CHART_MAX_LABEL_LENGTH = 128
_CHART_MAX_ABS_VALUE = 1e15
_CHART_MIN_HEIGHT = 200
_CHART_MAX_HEIGHT = 640

# Accepted numeric strings (single source of truth mirrored by the Web frontend):
# optional sign, decimal mantissa, optional exponent, ASCII digits only; the whole
# string must match (no padding), keeping the SDK schema, this validator, and the
# frontend RegExp in exact parity.
_CHART_NUMERIC_STRING_RE = re.compile(r"^[+-]?([0-9]+(\.[0-9]+)?|\.[0-9]+)([eE][+-]?[0-9]+)?$")
_CHART_MAX_NUMERIC_STRING_LENGTH = 32

_CHART_UNRESOLVED = object()


def _entry_to_data_node(entry: dict[str, Any]) -> Any:
    value_map = entry.get("valueMap")
    if isinstance(value_map, list):
        node: dict[str, Any] = {}
        for child in value_map:
            if isinstance(child, dict) and isinstance(child.get("key"), str):
                node[child["key"]] = _entry_to_data_node(child)
        return node
    for key in ("valueString", "valueNumber", "valueBoolean"):
        if key in entry:
            return entry[key]
    return None


def _assign_data_entry(tree: dict[str, Any], path: str, entry: dict[str, Any]) -> None:
    segments = [segment for segment in path.split("/") if segment]
    node_value = _entry_to_data_node(entry)
    if not segments:
        if isinstance(node_value, dict):
            tree.update(node_value)
        return
    target = tree
    for segment in segments[:-1]:
        child = target.get(segment)
        if not isinstance(child, dict):
            child = {}
            target[segment] = child
        target = child
    target[segments[-1]] = node_value


def _build_surface_data_models(messages: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    models: dict[str, dict[str, Any]] = {}
    for message in messages:
        update = message.get("dataModelUpdate")
        if not isinstance(update, dict):
            continue
        surface_id = update.get("surfaceId")
        if not isinstance(surface_id, str):
            continue
        base_path = _normalize_data_path(update.get("path", "/"))
        tree = models.setdefault(surface_id, {})
        contents = update.get("contents")
        if not isinstance(contents, list):
            continue
        for entry in contents:
            if not isinstance(entry, dict) or not isinstance(entry.get("key"), str):
                continue
            _assign_data_entry(tree, _join_data_path(base_path, entry["key"]), entry)
    return models


def _is_canonical_chart_index(key: str) -> bool:
    # Chart arrays have at most 2000 entries. Bounding the key length also
    # avoids Python's huge-integer conversion limit on untrusted input.
    if not key.isascii() or not key.isdigit() or len(key) > 4:
        return False
    return key == str(int(key))


def _data_node_to_value(node: Any) -> Any:
    if not isinstance(node, dict):
        return node
    keys = list(node.keys())
    if keys and all(_is_canonical_chart_index(key) for key in keys):
        indices = sorted(int(key) for key in keys)
        if indices == list(range(len(indices))):
            return [_data_node_to_value(node[str(index)]) for index in range(len(indices))]
    return {key: _data_node_to_value(child) for key, child in node.items()}


def _resolve_chart_data_path(
    models: dict[str, dict[str, Any]],
    surface_id: str,
    path: str,
) -> Any:
    tree = models.get(surface_id)
    if tree is None:
        return _CHART_UNRESOLVED
    normalized = _normalize_data_path(path)
    if normalized == "/":
        return tree
    node: Any = tree
    for segment in [segment for segment in normalized.split("/") if segment]:
        if not isinstance(node, dict) or segment not in node:
            return _CHART_UNRESOLVED
        node = node[segment]
    return node


def _resolve_chart_value_spec(
    spec: Any,
    field: str,
    literal_key: str,
    surface_id: str,
    models: dict[str, dict[str, Any]],
    where: str,
    *,
    required: bool,
) -> Any:
    if spec is None:
        if required:
            raise ValueError(f"{where}: {field} is required")
        return None
    if not isinstance(spec, dict):
        raise ValueError(
            f"{where}: {field} must be an object with exactly one of "
            f"'{literal_key}' or 'path'"
        )
    unknown = sorted(set(spec) - {literal_key, "path"})
    if unknown:
        raise ValueError(
            f"{where}: {field} has unsupported keys {unknown}; "
            f"use exactly one of '{literal_key}' or 'path'"
        )
    has_literal = literal_key in spec
    has_path = "path" in spec
    if has_literal == has_path:
        raise ValueError(
            f"{where}: {field} must contain exactly one of '{literal_key}' or 'path'"
        )
    if has_literal:
        return spec[literal_key]
    path = spec["path"]
    if not isinstance(path, str) or not path.strip():
        raise ValueError(f"{where}: {field} path must be a non-empty string")
    node = _resolve_chart_data_path(models, surface_id, path)
    if node is _CHART_UNRESOLVED:
        raise ValueError(
            f"{where}: {field} path {path!r} does not resolve in the current "
            f"response data model for surface {surface_id!r}"
        )
    return _data_node_to_value(node)


def _resolve_chart_text(
    spec: Any,
    field: str,
    max_length: int,
    surface_id: str,
    models: dict[str, dict[str, Any]],
    where: str,
) -> None:
    if spec is None:
        return
    value = _resolve_chart_value_spec(
        spec, field, "literalString", surface_id, models, where, required=False
    )
    if not isinstance(value, str):
        raise ValueError(f"{where}: {field} must resolve to a string")
    if len(value) > max_length:
        raise ValueError(
            f"{where}: {field} exceeds {max_length} characters ({len(value)})"
        )


def _coerce_chart_array(value: Any) -> Any:
    """Treat an empty A2UI valueMap as an empty array for array-typed chart fields.

    A2UI 0.8 encodes both maps and arrays as valueMap adjacency lists, so an
    empty valueMap resolves to ``{}``; for categories/series/series.data the
    empty array is the only valid reading. A non-empty plain object is still
    rejected by the callers.
    """
    if isinstance(value, dict) and not value:
        return []
    return value


def _resolve_chart_categories(
    spec: Any,
    surface_id: str,
    models: dict[str, dict[str, Any]],
    where: str,
) -> list[str]:
    value = _resolve_chart_value_spec(
        spec, "categories", "literalArray", surface_id, models, where, required=True
    )
    value = _coerce_chart_array(value)
    if not isinstance(value, list):
        raise ValueError(f"{where}: categories must resolve to a string array")
    if len(value) > _CHART_MAX_CATEGORIES:
        raise ValueError(
            f"{where}: categories exceeds {_CHART_MAX_CATEGORIES} entries ({len(value)})"
        )
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ValueError(f"{where}: categories[{index}] must be a string")
        if len(item) > _CHART_MAX_LABEL_LENGTH:
            raise ValueError(
                f"{where}: categories[{index}] exceeds {_CHART_MAX_LABEL_LENGTH} characters"
            )
    return value


def _validate_chart_number(
    value: Any,
    field: str,
    where: str,
    *,
    allow_null: bool = False,
    allow_numeric_string: bool = False,
) -> None:
    if value is None:
        if allow_null:
            return
        raise ValueError(f"{where}: {field} must be a number")
    if isinstance(value, str):
        if allow_numeric_string:
            _validate_chart_numeric_string(value, field, where)
            return
        raise ValueError(f"{where}: {field} must be a number")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where}: {field} must be a number")
    if not math.isfinite(value):
        raise ValueError(f"{where}: {field} must be a finite number")
    if abs(value) > _CHART_MAX_ABS_VALUE:
        raise ValueError(
            f"{where}: {field} exceeds the allowed magnitude {_CHART_MAX_ABS_VALUE}"
        )


def _validate_chart_numeric_string(value: str, field: str, where: str) -> None:
    if len(value) > _CHART_MAX_NUMERIC_STRING_LENGTH:
        raise ValueError(
            f"{where}: {field} numeric string exceeds "
            f"{_CHART_MAX_NUMERIC_STRING_LENGTH} characters"
        )
    # fullmatch: Python's $ also matches before a trailing newline, unlike the
    # JavaScript regex the frontend uses; the contract requires the whole string.
    if _CHART_NUMERIC_STRING_RE.fullmatch(value) is None:
        raise ValueError(
            f"{where}: {field} must be a number or a decimal numeric string"
        )
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"{where}: {field} must be a finite number")
    if abs(parsed) > _CHART_MAX_ABS_VALUE:
        raise ValueError(
            f"{where}: {field} exceeds the allowed magnitude {_CHART_MAX_ABS_VALUE}"
        )


def _validate_chart_scatter_point(point: Any, field: str, where: str) -> None:
    if not isinstance(point, list) or len(point) != 2:
        raise ValueError(f"{where}: {field} must be a two-element [x, y] array")
    for axis_index, coordinate in enumerate(point):
        _validate_chart_number(
            coordinate,
            f"{field}[{axis_index}]",
            where,
            allow_numeric_string=True,
        )


def _resolve_chart_series(
    spec: Any,
    chart_type: str,
    surface_id: str,
    models: dict[str, dict[str, Any]],
    where: str,
) -> list[dict[str, Any]]:
    value = _resolve_chart_value_spec(
        spec, "series", "literalArray", surface_id, models, where, required=True
    )
    value = _coerce_chart_array(value)
    if not isinstance(value, list):
        raise ValueError(f"{where}: series must resolve to an array of series objects")
    if len(value) > _CHART_MAX_SERIES:
        raise ValueError(
            f"{where}: series exceeds {_CHART_MAX_SERIES} entries ({len(value)})"
        )
    if chart_type == "pie" and len(value) > 1:
        raise ValueError(
            f"{where}: pie requires exactly one series, got {len(value)}"
        )
    names: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(
                f"{where}: series[{index}] must be an object with 'name' and 'data'"
            )
        unknown = sorted(set(item) - _CHART_SERIES_ALLOWED_PROPS)
        if unknown:
            raise ValueError(
                f"{where}: series[{index}] has unsupported keys {unknown}; "
                "only 'name' and 'data' are allowed"
            )
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{where}: series[{index}].name must be a non-empty string")
        if len(name) > _CHART_MAX_LABEL_LENGTH:
            raise ValueError(
                f"{where}: series[{index}].name exceeds {_CHART_MAX_LABEL_LENGTH} characters"
            )
        if name in names:
            raise ValueError(f"{where}: duplicate series name {name!r}")
        names.add(name)
        data = _coerce_chart_array(item.get("data"))
        if not isinstance(data, list):
            raise ValueError(f"{where}: series[{index}].data must be a number array")
        if len(data) > _CHART_MAX_POINTS_PER_SERIES:
            raise ValueError(
                f"{where}: series[{index}].data exceeds "
                f"{_CHART_MAX_POINTS_PER_SERIES} points ({len(data)})"
            )
        for point_index, point in enumerate(data):
            point_field = f"series[{index}].data[{point_index}]"
            if chart_type == "scatter":
                _validate_chart_scatter_point(point, point_field, where)
            else:
                _validate_chart_number(
                    point,
                    point_field,
                    where,
                    allow_null=chart_type in _CHART_NULLABLE_TYPES,
                    allow_numeric_string=True,
                )
        normalized.append({"name": name, "data": data})
    return normalized


def _validate_chart_data_shape(
    chart_type: str,
    categories: list[str],
    series: list[dict[str, Any]],
    where: str,
) -> None:
    total_points = 0
    for item in series:
        if chart_type != "scatter" and len(item["data"]) != len(categories):
            raise ValueError(
                f"{where}: series {item['name']!r} has {len(item['data'])} data "
                f"points but categories has {len(categories)} entries; lengths "
                "must match exactly"
            )
        total_points += len(item["data"])
    if total_points > _CHART_MAX_TOTAL_POINTS:
        raise ValueError(
            f"{where}: total data points exceed {_CHART_MAX_TOTAL_POINTS} "
            f"({total_points})"
        )


def _validate_chart_axis(
    axis: Any,
    axis_name: str,
    surface_id: str,
    models: dict[str, dict[str, Any]],
    where: str,
) -> None:
    if axis is None:
        return
    if not isinstance(axis, dict):
        raise ValueError(f"{where}: {axis_name} must be an object")
    unknown = sorted(set(axis) - _CHART_AXIS_ALLOWED_PROPS)
    if unknown:
        raise ValueError(
            f"{where}: {axis_name} has unsupported keys {unknown}; "
            "only 'show' and 'title' are allowed"
        )
    show = axis.get("show")
    if show is not None and not isinstance(show, bool):
        raise ValueError(f"{where}: {axis_name}.show must be a boolean")
    _resolve_chart_text(
        axis.get("title"),
        f"{axis_name}.title",
        _CHART_MAX_LABEL_LENGTH,
        surface_id,
        models,
        where,
    )


def _validate_chart_legend(legend: Any, where: str) -> None:
    if legend is None:
        return
    if isinstance(legend, bool):
        return
    if not isinstance(legend, dict):
        raise ValueError(f"{where}: legend must be a boolean or an object")
    unknown = sorted(set(legend) - _CHART_LEGEND_ALLOWED_PROPS)
    if unknown:
        raise ValueError(
            f"{where}: legend has unsupported keys {unknown}; "
            "only 'show' and 'position' are allowed"
        )
    show = legend.get("show")
    if show is not None and not isinstance(show, bool):
        raise ValueError(f"{where}: legend.show must be a boolean")
    position = legend.get("position")
    if position is not None and position not in _CHART_LEGEND_POSITIONS:
        raise ValueError(
            f"{where}: legend.position must be one of {sorted(_CHART_LEGEND_POSITIONS)}"
        )


def _validate_chart_height(height: Any, where: str) -> None:
    if height is None:
        return
    if isinstance(height, bool) or not isinstance(height, (int, float)):
        raise ValueError(f"{where}: height must be a number")
    if not float(height).is_integer():
        raise ValueError(f"{where}: height must be an integer pixel value")
    if height < _CHART_MIN_HEIGHT or height > _CHART_MAX_HEIGHT:
        raise ValueError(
            f"{where}: height must be between {_CHART_MIN_HEIGHT} and "
            f"{_CHART_MAX_HEIGHT} pixels"
        )


def _validate_chart_stacked(stacked: Any, chart_type: str, where: str) -> None:
    if stacked is None:
        return
    if not isinstance(stacked, bool):
        raise ValueError(f"{where}: stacked must be a boolean")
    if stacked and chart_type not in _CHART_STACKED_TYPES:
        raise ValueError(
            f"{where}: stacked is not supported for type {chart_type!r}; "
            f"only {sorted(_CHART_STACKED_TYPES)} can stack series"
        )


def _validate_chart_component(
    surface_id: str,
    component_id: str,
    props: Any,
    models: dict[str, dict[str, Any]],
) -> None:
    where = f"Chart component {component_id!r}"
    if not isinstance(props, dict):
        raise ValueError(f"{where}: props must be an object")
    unknown = sorted(set(props) - _CHART_ALLOWED_PROPS)
    if unknown:
        raise ValueError(
            f"{where}: unsupported fields {unknown}; only "
            f"{sorted(_CHART_ALLOWED_PROPS)} are allowed"
        )
    chart_type = props.get("type")
    if chart_type not in _CHART_TYPES:
        raise ValueError(
            f"{where}: type must be one of {sorted(_CHART_TYPES)}, got {chart_type!r}"
        )
    _resolve_chart_text(
        props.get("title"),
        "title",
        _CHART_MAX_TITLE_LENGTH,
        surface_id,
        models,
        where,
    )
    categories = _resolve_chart_categories(
        props.get("categories"), surface_id, models, where
    )
    if chart_type == "scatter" and categories:
        raise ValueError(
            f"{where}: scatter requires empty categories, got {len(categories)} entries"
        )
    series = _resolve_chart_series(props.get("series"), chart_type, surface_id, models, where)
    _validate_chart_data_shape(chart_type, categories, series, where)
    _validate_chart_stacked(props.get("stacked"), chart_type, where)
    for axis_name in ("xAxis", "yAxis"):
        _validate_chart_axis(props.get(axis_name), axis_name, surface_id, models, where)
    _validate_chart_legend(props.get("legend"), where)
    _validate_chart_height(props.get("height"), where)


def _validate_chart_semantics(messages: list[dict[str, Any]]) -> None:
    models = _build_surface_data_models(messages)
    for message in messages:
        surface_update = message.get("surfaceUpdate")
        if not isinstance(surface_update, dict):
            continue
        surface_id = surface_update.get("surfaceId")
        if not isinstance(surface_id, str):
            surface_id = ""
        components = surface_update.get("components")
        if not isinstance(components, list):
            continue
        for component in components:
            if not isinstance(component, dict):
                continue
            wrapper = component.get("component")
            if not isinstance(wrapper, dict) or "Chart" not in wrapper:
                continue
            component_id = component.get("id")
            if not isinstance(component_id, str):
                component_id = "<unknown>"
            _validate_chart_component(
                surface_id, component_id, wrapper["Chart"], models
            )


def validate_a2ui_messages(catalog: Any, messages: list[dict[str, Any]]) -> None:
    if not messages:
        raise ValueError("A2UI message list is empty")
    catalog.validator.validate(messages)
    _validate_template_runtime_semantics(messages)
    _validate_chart_semantics(messages)


def validate_a2ui_response(
    content: str,
    *,
    parse_response: Callable[[str], list[A2UIResponsePart]],
    validate_messages: Callable[[list[dict[str, Any]]], None],
) -> A2UIValidationResult:
    try:
        tagged_blocks = iter_tagged_block_bodies(content or "")
        if tagged_blocks:
            for block_index, body in tagged_blocks:
                try:
                    parsed = json.loads(body.strip())
                except json.JSONDecodeError as exc:
                    return A2UIValidationResult(
                        valid=False,
                        error=(
                            f"A2UI block {block_index} at $: invalid JSON "
                            f"({exc.msg} at line {exc.lineno} column {exc.colno})"
                        ),
                    )
                messages = coerce_message_list(parsed)
                if messages is None:
                    return A2UIValidationResult(
                        valid=False,
                        error=(
                            f"A2UI block {block_index} at $: expected an A2UI "
                            "0.8 server-to-client message list"
                        ),
                    )
                try:
                    validate_messages(messages)
                except Exception as exc:  # noqa: BLE001
                    return A2UIValidationResult(
                        valid=False,
                        error=f"A2UI block {block_index}: {exc}",
                    )
            return A2UIValidationResult(valid=True)

        for part in parse_response(content):
            if part.kind == "a2ui":
                validate_messages(part.messages or [])
        return A2UIValidationResult(valid=True)
    except Exception as exc:  # noqa: BLE001
        return A2UIValidationResult(valid=False, error=str(exc))


__all__ = [
    "validate_a2ui_messages",
    "validate_a2ui_response",
]
