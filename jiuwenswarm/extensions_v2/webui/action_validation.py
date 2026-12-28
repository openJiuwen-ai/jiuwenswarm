# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Validate upstream interactions before entering any business event handler."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from jiuwenswarm.extensions_v2.webui.component_rules import (
    FIELD_BINDINGS,
    finite_number,
    node_prop_children,
    submits_form,
    validate_event_data,
)
from jiuwenswarm.extensions_v2.webui.constants import (
    CODE_SCHEMA_ERROR,
    CODE_TARGET_INACTIVE,
    MAX_FRAME_BYTES,
    SLOT_READY_EVENT,
    UPSTREAM_EVENTS,
)
from jiuwenswarm.extensions_v2.webui.forms import associated_form, field_props, valid_form_values
from jiuwenswarm.extensions_v2.webui.models import (
    RenderMode,
    RenderNode,
    UiActionInput,
    UiActionOutput,
    _content_to_payload,
)
from jiuwenswarm.extensions_v2.webui.registry import ActiveRenderRegistry
from jiuwenswarm.extensions_v2.webui.schema import _validate_value, validate_target

_PAYLOAD_FIELDS = frozenset({"action_id", "args", "data", "node_key", "revision"})


def validate_upstream(request: UiActionInput, registry: ActiveRenderRegistry) -> UiActionOutput | None:
    """Return a rejection receipt, or None when the event chain may execute."""
    invalid = UiActionOutput(False, "invalid_action", CODE_SCHEMA_ERROR)
    if not isinstance(request, UiActionInput):
        return invalid
    report = validate_target(request.target)
    if not report.ok or not isinstance(request.event_type, str):
        return invalid
    if request.event_type not in UPSTREAM_EVENTS or not isinstance(request.payload, Mapping):
        return invalid
    if request.event_type == SLOT_READY_EVENT:
        if not request.payload:
            return None
        if request.target.slot_id == "application.entry" and dict(request.payload) == {"reason": "first_visit"}:
            return None
        return invalid
    if not request.target.package_id:
        return invalid
    instance = registry.get(request.target)
    if instance is None or instance.mode is not RenderMode.REPLACE or instance.root is None:
        return UiActionOutput(False, "inactive", CODE_TARGET_INACTIVE)
    payload = request.payload
    if set(payload) != _PAYLOAD_FIELDS:
        return invalid
    if type(payload["revision"]) is not int or payload["revision"] != instance.revision:
        return UiActionOutput(False, "stale", CODE_TARGET_INACTIVE)
    source = _find_node(instance.root, payload["node_key"])
    if source is None:
        return UiActionOutput(False, "inactive", CODE_TARGET_INACTIVE)
    node, parent_form, field = source
    if not _validate_value("payload", payload).ok:
        return invalid
    try:
        encoded_payload = json.dumps(
            _content_to_payload(payload), ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
        if len(encoded_payload) > MAX_FRAME_BYTES:
            return invalid
    except (TypeError, ValueError):
        return invalid
    if node.events is None:
        return invalid
    declaration = node.events.get(request.event_type)
    action_id = payload["action_id"]
    if not isinstance(declaration, Mapping) or not isinstance(action_id, str):
        return invalid
    if action_id.__class__ is not str:
        return invalid
    if payload["action_id"] != declaration.get("id") or not isinstance(payload["args"], Mapping):
        return invalid
    # Keep bool distinct from numbers and treat tuple/list as the same wire array.
    expected_args = declaration.get("args") or {}
    if not _same_json(payload["args"], expected_args):
        return invalid
    data = payload["data"]
    if not isinstance(data, Mapping):
        return invalid
    props = field_props(parent_form, field) if field is not None and parent_form is not None else node.props
    if not validate_event_data(node.component, request.event_type, data, props):
        return invalid
    if not _valid_form_action(instance.root, node, parent_form, data):
        return invalid
    return None


def _valid_form_action(
    root: RenderNode,
    node: RenderNode,
    parent: RenderNode | None,
    data: Mapping[str, Any],
) -> bool:
    if node.component == "Form":
        changed, values = data["changedValues"], data["allValues"]
        if not all(name in values and _same_json(value, values[name]) for name, value in changed.items()):
            return False
        return valid_form_values(node, values, changed)
    if parent is not None and (node.component in FIELD_BINDINGS or node.component == "Button"):
        if node.props.get("disabled", parent.props.get("disabled", False)):
            return False
    if node.component == "Button" and submits_form(node.props):
        form = associated_form(root, node, parent)
        return form is not None and valid_form_values(form, data)
    return True


def _same_json(actual: Any, expected: Any) -> bool:
    if isinstance(actual, Mapping) and isinstance(expected, Mapping):
        return actual.keys() == expected.keys() and all(_same_json(actual[key], expected[key]) for key in actual)
    if isinstance(actual, (list, tuple)) and isinstance(expected, (list, tuple)):
        return len(actual) == len(expected) and all(_same_json(a, b) for a, b in zip(actual, expected))
    if finite_number(actual) and finite_number(expected):
        return actual == expected
    return type(actual) is type(expected) and actual == expected


def _find_node(root: RenderNode, node_key: Any) -> tuple[RenderNode, RenderNode | None, RenderNode | None] | None:
    """Resolve the event source and its form from the same published node path."""
    if not isinstance(node_key, str) or len(node_key) > 200:
        return None
    parts = node_key.split(".")
    if parts[0] != "0":
        return None
    node = root
    parent_form = None
    field = None
    position = 1
    while position < len(parts):
        if node.component == "Form":
            parent_form = node
        if node.component == "Form.Item" and "name" in node.props:
            field = node
        segment = parts[position]
        if re.fullmatch(r"0|[1-9][0-9]{0,2}", segment):
            index = int(segment)
            if index >= len(node.children):
                return None
            node = node.children[index]
            position += 1
        elif node.component == "Tabs" and segment == "items":
            if position + 3 >= len(parts) or parts[position + 2] != "children":
                return None
            item_index, child_index = parts[position + 1], parts[position + 3]
            if not all(re.fullmatch(r"0|[1-9][0-9]{0,2}", item) for item in (item_index, child_index)):
                return None
            items = node.props.get("items", ())
            if int(item_index) >= len(items):
                return None
            item = items[int(item_index)]
            children = item.get("children", ())
            if item.get("disabled") or int(child_index) >= len(children):
                return None
            node = children[int(child_index)]
            position += 4
        else:
            if position + 1 >= len(parts) or not re.fullmatch(r"0|[1-9][0-9]{0,2}", parts[position + 1]):
                return None
            children = node_prop_children(node, segment)
            index = int(parts[position + 1])
            if index >= len(children):
                return None
            node = children[index]
            position += 2
    return node, parent_form, field
