# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resolve form associations within one WebUI tree, without retaining input values."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from jiuwenswarm.extensions_v2.webui.component_rules import (
    FIELD_BINDINGS,
    node_children,
    selection_change_allowed,
    validate_props,
)
from jiuwenswarm.extensions_v2.webui.constants import MAX_LIST_ITEMS
from jiuwenswarm.extensions_v2.webui.models import RenderNode


def _form_key(node: RenderNode) -> str | None:
    return node.props.get("id", node.props.get("name"))


def _walk(node: RenderNode) -> Iterator[RenderNode]:
    yield node
    for child in node_children(node):
        yield from _walk(child)


def associated_form(root: RenderNode, button: RenderNode, parent: RenderNode | None) -> RenderNode | None:
    """Match an explicit reference, or use the button's containing form."""
    name = button.props.get("form")
    if name is None:
        return parent
    return next((node for node in _walk(root) if node.component == "Form" and _form_key(node) == name), None)


def _valid_field_value(control: RenderNode, value: Any) -> bool:
    # Reuse the control's value type, option list, selection mode and range constraints.
    prop = FIELD_BINDINGS[control.component]["valuePropName"]
    return validate_props(control.component, {**control.props, prop: value}) is None


def field_props(form: RenderNode, item: RenderNode) -> Mapping[str, Any]:
    """Resolve the effective initial value for the control's event validator."""
    control = item.children[0]
    name = item.props["name"]
    initial = form.props.get("initialValues", {})
    if name not in initial and "initialValue" not in item.props:
        return control.props
    prop = FIELD_BINDINGS[control.component]["valuePropName"]
    return {**control.props, prop: initial.get(name, item.props.get("initialValue"))}


def _register_field(item: RenderNode, fields: dict[str, RenderNode] | None) -> str | None:
    if fields is None or len(item.children) != 1:
        return "named Form.Item requires one control inside a Form"
    control = item.children[0]
    if control.component not in FIELD_BINDINGS or "preference" in control.props:
        return "Form.Item requires a bindable control without preference storage"
    name = item.props["name"]
    if name in fields:
        return "duplicate field name"
    if len(fields) >= MAX_LIST_ITEMS:
        return "form fields exceed the event object limit"
    if "initialValue" in item.props and not _valid_field_value(control, item.props["initialValue"]):
        return "invalid Form.Item initial value"
    fields[name] = item
    return None


def _valid_values(fields: Mapping[str, RenderNode], values: Mapping[str, Any]) -> bool:
    return all(name in fields and _valid_field_value(fields[name].children[0], value) for name, value in values.items())


def validate_forms(root: RenderNode) -> str | None:
    """Check field ownership and forward references after validating component shapes."""
    forms: set[str] = set()
    references: set[str] = set()

    def visit(node: RenderNode, fields: dict[str, RenderNode] | None) -> str | None:
        if node.component == "Form":
            if fields is not None:
                return "nested forms are not supported"
            fields = {}
            key = _form_key(node)
            if key is not None:
                if key in forms:
                    return "duplicate form identifier"
                forms.add(key)
        elif node.component == "Form.Item" and "name" in node.props:
            return _register_field(node, fields)
        elif node.component == "Button":
            if "form" in node.props:
                references.add(node.props["form"])
            elif node.props.get("htmlType") in ("submit", "reset") and fields is None:
                return "missing button form"

        for child in node_children(node):
            error = visit(child, fields)
            if error:
                return error
        if node.component == "Form" and fields is not None:
            if not _valid_values(fields, node.props.get("initialValues", {})):
                return "unknown or invalid Form initial value"
        return None

    error = visit(root, None)
    if error:
        return error
    return "unknown form reference" if references - forms else None


def valid_form_values(
    form: RenderNode,
    values: Mapping[str, Any],
    changed: Mapping[str, Any] | None = None,
) -> bool:
    """Validate registered values against the delivered form, including controls in layouts."""
    fields = {
        item.props["name"]: item
        for item in _walk(form)
        if item.component == "Form.Item" and "name" in item.props
    }
    if not _valid_values(fields, values):
        return False
    for name, value in values.items():
        item = fields[name]
        control = item.children[0]
        edited = changed is not None and name in changed
        if edited:
            if control.props.get("disabled", form.props.get("disabled", False)):
                return False
            if control.props.get("readOnly") or control.props.get("loading"):
                return False
        if control.component in ("Select", "TreeSelect") and (value is not None or edited):
            if not selection_change_allowed(control.component, field_props(form, item), value):
                return False
    return changed is not None or not form.props.get("disabled")
