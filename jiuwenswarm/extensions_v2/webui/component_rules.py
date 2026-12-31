# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Component rules corresponding to the browser's non-file component catalog."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any
from urllib.parse import urljoin, urlsplit

from jiuwenswarm.extensions_v2.webui.constants import MAX_LIST_ITEMS, MAX_PROP_DEPTH, MAX_TEXT_BYTES, WEBUI_RESOURCES
from jiuwenswarm.extensions_v2.webui.appearance import PREFERENCE
from jiuwenswarm.extensions_v2.webui.icon_whitelist_generated import WEBUI_ICON_NAMES
from jiuwenswarm.extensions_v2.webui.models import RenderNode, effective_render_props


def token(*values: str) -> dict[str, Any]:
    return {"kind": "token", "values": values}


def array(item: Any) -> dict[str, Any]:
    return {"kind": "array", "item": item}


def union(*choices: Any) -> dict[str, Any]:
    return {"kind": "union", "choices": choices}


def obj(fields: Mapping[str, Any], *required: str) -> dict[str, Any]:
    return {"kind": "object", "fields": fields, "required": required}


TEXT = {"kind": "string"}
LOCALIZED_TEXT = union(TEXT, obj({"zh": TEXT, "en": TEXT}, "zh", "en"))
BOOL = {"kind": "boolean"}
NUMBER = {"kind": "number"}
NIL = {"kind": "null"}
INTEGER = {"kind": "number", "integer": True, "min": 0}
SIZE = token("small", "medium", "large", "sm", "md", "lg")
COMPACT_SIZE = token("small", "medium", "sm", "md")
VARIANT = token("outlined", "borderless", "filled", "underlined")
# Ant Design preset colors (theme/interface/presetColors.ts), shared by Button.color.
PRESET_COLORS = (
    "blue", "purple", "cyan", "green", "magenta", "pink", "red",
    "orange", "yellow", "volcano", "geekblue", "lime", "gold",
)
INPUT_PROPS = {"disabled": BOOL, "ariaLabel": TEXT, "size": SIZE, "variant": VARIANT,
               "status": token("error", "warning")}
OPTION_VALUE = union(TEXT, NUMBER)
SELECT_ITEM_PROPS = {
    "value": OPTION_VALUE, "label": LOCALIZED_TEXT, "description": LOCALIZED_TEXT,
    "icon": token(*WEBUI_ICON_NAMES), "order": NUMBER, "disabled": BOOL,
}
SELECTION = union(TEXT, NIL, array(TEXT))
NO_DATA = obj({})
VALUE_TEXT = obj({"value": TEXT}, "value")
TREE_OPTION = obj({
    "key": TEXT, "value": TEXT, "title": TEXT, "disabled": BOOL, "disableCheckbox": BOOL,
    "selectable": BOOL, "checkable": BOOL, "children": array({"kind": "tree-option"}),
}, "value", "title")

_JSON_VALUE: dict[str, Any] = union(
    NIL,
    BOOL,
    NUMBER,
    TEXT,
    array({"kind": "lazy", "get": lambda: _JSON_VALUE}),
    {"kind": "record", "value": {"kind": "lazy", "get": lambda: _JSON_VALUE}},
)

_FILE_NODE: dict[str, Any] = obj({
    "key": TEXT, "title": TEXT, "path": TEXT, "kind": token("file", "directory"),
    "children": array({"kind": "lazy", "get": lambda: _FILE_NODE}),
    "loaded": BOOL, "truncated": BOOL,
}, "key", "title", "path", "kind")


def _load_definition(filename: str) -> dict[str, Any]:
    return json.loads(WEBUI_RESOURCES.joinpath("components", filename).read_text(encoding="utf-8"))


def _load_component_rule(filename: str) -> dict[str, Any]:
    rule = _load_definition(filename)
    rule["children"] = rule.pop("allowChildren")
    return rule


_BOX = _load_component_rule("box.json")
_TITLE = _load_component_rule("title.json")
_INPUT = _load_component_rule("input.json")
# Only page and Gateway plugins support autoComplete on plain Input (S_17 section 4.4).
_INPUT["props"].pop("autoComplete")
_PASSWORD = _load_component_rule("input-password.json")
_TEXT_AREA = _load_component_rule("textarea.json")
_CHECKBOX = _load_component_rule("checkbox.json")
_MODAL = _load_component_rule("modal.json")
_POPOVER = _load_component_rule("popover.json")
_FORM = _load_component_rule("form.json")
_FORM_ITEM = _load_component_rule("form-item.json")
_FORM_BUTTON = _load_definition("form-button.json")
FIELD_BINDINGS = _load_definition("form-fields.json")
_PRESENTATION = _load_definition("presentation.json")

# The same rule vocabulary as catalog/types.ts, without UI adapters or callbacks.
COMPONENT_RULES: dict[str, dict[str, Any]] = {
    _BOX["name"]: _BOX,
    _TITLE["name"]: _TITLE,
    _FORM["name"]: _FORM,
    _FORM_ITEM["name"]: _FORM_ITEM,
    "Text": {"props": {
        "value": LOCALIZED_TEXT, "type": token("secondary", "success", "warning", "danger"),
        "size": SIZE, "strong": BOOL, "italic": BOOL, "underline": BOOL, "delete": BOOL,
        "code": BOOL, "mark": BOOL, "keyboard": BOOL, "disabled": BOOL, "ellipsis": BOOL,
    }},
    "Button": {"props": {
        **_FORM_BUTTON["props"],
        "openPanel": {"kind": "string", "maxBytes": 128},
        "value": LOCALIZED_TEXT, "type": token("default", "primary", "dashed", "link", "text"),
        "color": token("default", "primary", "danger", *PRESET_COLORS),
        "variant": token("outlined", "dashed", "solid", "filled", "text", "link"),
        "shape": token("default", "circle", "round", "square"),
        "size": SIZE, "danger": BOOL, "ghost": BOOL, "disabled": BOOL, "block": BOOL,
        "loading": union(BOOL, obj({"delay": NUMBER})), "href": TEXT, "target": token("_self", "_blank"),
        "icon": token(*WEBUI_ICON_NAMES), "iconPlacement": token("start", "end"), "aria-label": LOCALIZED_TEXT,
    }, "events": _FORM_BUTTON["events"]},
    _INPUT["name"]: _INPUT,
    _PASSWORD["name"]: _PASSWORD,
    _TEXT_AREA["name"]: _TEXT_AREA,
    _CHECKBOX["name"]: _CHECKBOX,
    _MODAL["name"]: _MODAL,
    _POPOVER["name"]: _POPOVER,
    "Switch": {"props": {
        "checked": BOOL, "defaultChecked": BOOL, "loading": BOOL, "disabled": BOOL,
        "preference": PREFERENCE,
        "ariaLabel": LOCALIZED_TEXT, "size": COMPACT_SIZE, "checkedChildren": TEXT, "unCheckedChildren": TEXT,
    }, "events": {name: obj({"checked": BOOL}, "checked") for name in ("ui.click", "ui.change")}},
    "Select": {"props": {
        **INPUT_PROPS,
        "ariaLabel": LOCALIZED_TEXT,
        "options": array(obj(
            {"value": OPTION_VALUE, "label": LOCALIZED_TEXT, "disabled": BOOL},
            "value", "label",
        )),
        "value": union(OPTION_VALUE, NIL, array(OPTION_VALUE)),
        "defaultValue": union(OPTION_VALUE, NIL, array(OPTION_VALUE)), "placeholder": TEXT, "allowClear": BOOL,
        "mode": token("multiple", "tags"), "maxCount": {"kind": "number", "integer": True, "min": 1},
        "maxTagCount": union(INTEGER, token("responsive")), "showSearch": BOOL,
        "popupMatchSelectWidth": union(BOOL, NUMBER),
    }, "required": ("options",), "events": {
        "ui.change": obj({"value": union(OPTION_VALUE, NIL, array(OPTION_VALUE))}, "value"),
        "ui.select": obj({"value": OPTION_VALUE}, "value"),
        "ui.search": obj({"searchValue": TEXT}, "searchValue"), "ui.clear": NO_DATA,
    }},
    "TreeSelect": {"props": {
        **INPUT_PROPS, "treeData": array(TREE_OPTION), "value": SELECTION, "defaultValue": SELECTION,
        "placeholder": TEXT, "allowClear": BOOL, "multiple": BOOL, "treeCheckable": BOOL,
        "showCheckedStrategy": token("SHOW_CHILD", "SHOW_PARENT", "SHOW_ALL"), "showSearch": BOOL,
        "treeDefaultExpandAll": BOOL, "treeDefaultExpandedKeys": array(TEXT), "maxTagCount": INTEGER,
    }, "required": ("treeData",), "events": {
        "ui.select": VALUE_TEXT, "ui.change": obj({"value": SELECTION}, "value"), "ui.clear": NO_DATA,
    }},
    "Slider": {"props": {
        "min": NUMBER, "max": NUMBER, "step": NUMBER, "value": NUMBER, "defaultValue": NUMBER,
        "disabled": BOOL, "ariaLabel": TEXT, "marks": {"kind": "record", "value": TEXT},
        "dots": BOOL, "included": BOOL, "reverse": BOOL, "orientation": token("horizontal", "vertical"),
    }, "events": {"ui.change": obj({"value": NUMBER}, "value")}},
    "Tabs": {"props": {
        "items": array(obj(
            {"key": TEXT, "label": TEXT, "disabled": BOOL, "children": {"kind": "nodes"}},
            "key", "label",
        )),
        "activeKey": TEXT, "defaultActiveKey": TEXT, "type": token("line", "card"),
        "tabPlacement": token("top", "end", "start", "bottom"), "size": SIZE,
        "centered": BOOL, "destroyOnHidden": BOOL, "ariaLabel": TEXT,
    }, "required": ("items",), "events": {"ui.change": obj({"activeKey": TEXT}, "activeKey")}},
    "Empty": {"props": {"image": TEXT, "description": TEXT}},
    "Avatar": {"props": {
        "src": TEXT, "children": TEXT, "alt": TEXT,
        "gap": {"kind": "number", "min": 0, "max": 4096},
        "style": obj({
            "backgroundColor": {"kind": "string", "maxBytes": 9},
            "color": {"kind": "string", "maxBytes": 9},
            "fontSize": {"kind": "number", "min": 1, "max": 4096},
        }),
        "size": union(token("small", "medium", "large", "sm", "md", "lg", "default"),
                      {"kind": "number", "min": 1, "max": 4096}),
        "shape": token("circle", "square"),
    }},
    "Image": {"props": {
        "src": TEXT, "alt": TEXT, "width": union(NUMBER, TEXT), "height": union(NUMBER, TEXT),
        "fallback": TEXT, "preview": union(BOOL, obj({"src": TEXT}, "src")),
    }, "required": ("src",)},
    "Divider": {"props": {
        "children": TEXT, "orientation": token("horizontal", "vertical"), "variant": token("solid", "dashed", "dotted"),
        "titlePlacement": token("start", "center", "end"), "plain": BOOL, "size": SIZE,
    }, "children": True, "childComponents": ("Text",)},
    "Card": {"props": {
        "title": TEXT, "extra": TEXT, "cover": TEXT, "hoverable": BOOL,
        "size": COMPACT_SIZE, "variant": token("outlined", "borderless"),
    }, "children": True},
    "Tag": {"props": {
        "children": TEXT, "color": token("default", "success", "processing", "warning", "error"),
        "variant": token("filled", "solid", "outlined"), "disabled": BOOL,
        "href": TEXT, "target": token("_self", "_blank"),
    }},
    "FileTree": {
        "props": {
            "treeData": array(_FILE_NODE), "selectedKey": union(TEXT, NIL), "expandedKeys": array(TEXT),
            "disabled": BOOL, "ariaLabel": TEXT, "emptyText": TEXT, "message": TEXT,
            "status": token("ready", "unavailable", "unsupported", "error"),
            "truncated": BOOL, "readFailed": BOOL,
        },
        "required": ("treeData",),
        "events": {
            "ui.select": obj({"key": TEXT}, "key"),
            "ui.change": obj({"key": TEXT, "expanded": BOOL, "expandedKeys": array(TEXT)}, "key", "expanded"),
        },
    },
    "FilePreview": {
        "props": {
            "file": union(NIL, obj({
                "name": TEXT, "path": TEXT, "mimeType": TEXT, "size": INTEGER, "content": TEXT,
                "downloadUrl": TEXT,
            }, "name", "path")),
            "emptyText": TEXT,
            "status": token("ready", "missing", "unsupported", "too_large", "forbidden", "unavailable", "error"),
        },
        "required": ("file",),
    },
    "Panel": {"props": {
        "title": {"kind": "string", "maxBytes": 200},
        "icon": token(*WEBUI_ICON_NAMES),
    }, "required": ("title",), "children": True},
    "Iframe": {"props": {
        "src": LOCALIZED_TEXT, "srcDoc": LOCALIZED_TEXT, "title": LOCALIZED_TEXT,
        "minWidth": {"kind": "number", "min": 0, "max": 4096},
        "icon": token(*WEBUI_ICON_NAMES),
        "permissions": array(TEXT),
        "hideRoute": BOOL,
    }, "required": ("title",)},
    "Dropdown": {
        "props": {
            "items": array(obj({
                "key": TEXT, "label": TEXT, "disabled": BOOL, "danger": BOOL,
            }, "key", "label")),
            "trigger": token("click", "hover"),
            "placement": token("bottomLeft", "bottomRight", "topLeft", "topRight"),
            "disabled": BOOL,
            "ariaLabel": TEXT,
            "icon": token(*WEBUI_ICON_NAMES),
        },
        "required": ("items",),
        "children": True,
        "events": {"ui.select": obj({"key": TEXT}, "key")},
    },
    "Icon": {
        "props": {"name": token(*WEBUI_ICON_NAMES), "size": SIZE, "aria-label": TEXT},
        "required": ("name",),
    },
    "SelectItem": {
        "props": SELECT_ITEM_PROPS,
        "required": ("value", "label"),
        "events": {"ui.change": obj({
            "value": OPTION_VALUE, "option": obj(SELECT_ITEM_PROPS, "value", "label"),
        }, "value", "option")},
    },
    "ModeItem": {
        "props": {
            "title": LOCALIZED_TEXT,
            "description": LOCALIZED_TEXT,
            "icon": token(*WEBUI_ICON_NAMES),
            "disabled": BOOL,
            "openPage": BOOL,
        },
        "required": ("title",),
        "events": {"ui.click": NO_DATA},
    },
    "MenuItem": {
        "props": {
            "appModes": array(token("personal", "team")),
            "visible": BOOL,
            "title": LOCALIZED_TEXT,
            "icon": token(*WEBUI_ICON_NAMES),
            "order": {"kind": "number", "integer": True, "min": -10000, "max": 10000},
            "disabled": BOOL,
            "opensMainPage": BOOL,
            "menuPolicy": obj({
                "enableOverflow": BOOL,
                "maxVisible": {"kind": "number", "integer": True, "min": 1, "max": 20},
                "orderOverrides": array(obj(
                    {
                        "builtin": {"kind": "string", "maxBytes": 200},
                        "order": {"kind": "number", "integer": True, "min": -10000, "max": 10000},
                    },
                    "builtin",
                    "order",
                )),
                "visibilityOverrides": array(obj(
                    {
                        "builtin": {"kind": "string", "maxBytes": 200},
                        "visible": BOOL,
                    },
                    "builtin",
                    "visible",
                )),
                "priority": {"kind": "number", "integer": True, "min": -10000, "max": 10000},
            }),
            "extra": {"kind": "record", "value": _JSON_VALUE},
        },
        "required": (),
        "events": {"ui.click": NO_DATA},
    },
}


def _semantic_fields(spec: Mapping[str, Any], value: dict[str, Any]) -> dict[str, Any]:
    fields = {region: value for region in spec["regions"]}
    if "popup" in spec:
        fields["popup"] = obj({region: value for region in spec["popup"]})
    return obj(fields)


def _install_presentation_rules() -> None:
    """Share semantic keys with the Web Client while retaining server style restrictions."""
    style = obj({key: rule for key, rule in _BOX["props"]["style"]["fields"].items() if key != "backgroundImage"})
    for component, spec in _PRESENTATION["components"].items():
        props = COMPONENT_RULES[component]["props"]
        if not spec.get("semanticOnly"):
            props.setdefault("className", TEXT)
            props.setdefault("style", style)
        if "regions" in spec:
            props["classNames"] = _semantic_fields(spec, TEXT)
            props["styles"] = spec.get("serviceStyles") or _semantic_fields(spec, style)


_install_presentation_rules()


def finite_number(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return abs(value) <= 1.7976931348623157e308
    except OverflowError:
        return False


def check_value(rule: Mapping[str, Any], value: Any, *, depth: int = 0) -> bool:
    """Check one catalog value; render-node contents are walked by schema.py."""
    if depth > MAX_PROP_DEPTH:
        return False
    kind = rule["kind"]
    if kind == "tree-option":
        return check_value(TREE_OPTION, value, depth=depth)
    if kind == "lazy":
        return check_value(rule["get"](), value, depth=depth)
    if kind == "string":
        return isinstance(value, str) and len(value.encode("utf-8")) <= rule.get("maxBytes", MAX_TEXT_BYTES)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "null":
        return value is None
    if kind == "number":
        return (finite_number(value) and (not rule.get("integer") or value % 1 == 0)
                and value >= rule.get("min", -math.inf) and value <= rule.get("max", math.inf))
    if kind == "token":
        return isinstance(value, str) and value in rule["values"]
    if kind == "union":
        return any(check_value(choice, value, depth=depth) for choice in rule["choices"])
    if kind in ("array", "nodes"):
        if not isinstance(value, (list, tuple)) or len(value) > MAX_LIST_ITEMS:
            return False
        if kind == "nodes":
            return all(isinstance(item, RenderNode) for item in value)
        return all(check_value(rule["item"], item, depth=depth + 1) for item in value)
    if kind in ("object", "record"):
        if (not isinstance(value, Mapping) or len(value) > MAX_LIST_ITEMS
                or any(not isinstance(key, str) or len(key.encode("utf-8")) > MAX_TEXT_BYTES for key in value)):
            return False
        if kind == "record":
            return len(value) <= MAX_LIST_ITEMS and all(
                check_value(rule["value"], item, depth=depth + 1) for item in value.values()
            )
        fields = rule["fields"]
        return (not (set(value) - fields.keys()) and set(rule["required"]) <= value.keys()
                and all(check_value(fields[key], item, depth=depth + 1) for key, item in value.items()))
    return False


def node_prop_children(node: RenderNode, name: str) -> Sequence[RenderNode]:
    """Return direct node arrays only at positions declared by the component rule."""
    value = node.props.get(name)
    if not isinstance(value, (list, tuple)):
        return ()
    rule = COMPONENT_RULES[node.component]["props"].get(name)
    if not rule:
        return ()
    if rule["kind"] == "nodes" or (
        rule["kind"] == "union" and any(choice["kind"] == "nodes" for choice in rule["choices"])
    ):
        return value
    return ()


def node_children(node: RenderNode) -> Iterator[RenderNode]:
    """Visit only declared node positions, never ordinary arrays such as options."""
    yield from node.children
    for name in node.props:
        yield from node_prop_children(node, name)
    if node.component == "Tabs":
        for item in node.props["items"]:
            yield from item.get("children", ())


def submits_form(props: Mapping[str, Any]) -> bool:
    """An explicit HTML type takes priority over the existing Button.form click."""
    return props.get("htmlType") == "submit" or ("htmlType" not in props and "form" in props)


def _unique(values: list[Any]) -> bool:
    return len(set(values)) == len(values)


def _valid_menu_builtin_overrides(overrides: Sequence[Mapping[str, Any]]) -> bool:
    builtins = [entry["builtin"] for entry in overrides]
    return (
        all(
            name.strip()
            and name.strip() == name
            and name not in ("__proto__", "constructor", "prototype")
            for name in builtins
        )
        and _unique(builtins)
    )


def _tree_options(items: list[Any] | tuple[Any, ...], *, depth: int = 1) -> list[Mapping[str, Any]]:
    if depth > 8 and items:
        raise ValueError("tree option depth exceeds 8")
    result = []
    for item in items:
        result.append(item)
        result.extend(_tree_options(item.get("children", ()), depth=depth + 1))
        if len(result) > 512:
            raise ValueError("too many tree options")
    return result


def _workspace_path_ok(value: str) -> bool:
    return (
        bool(value) and "\\" not in value and "\0" not in value
        and not value.startswith("/") and ":" not in value
        and all(part and part not in {".", ".."} for part in value.split("/"))
    )


def _file_tree_nodes(items: Any) -> dict[str, Mapping[str, Any]]:
    nodes: dict[str, Mapping[str, Any]] = {}
    paths: set[str] = set()

    def walk(entries: Any, depth: int, parent: str | None) -> None:
        if entries and depth > 8:
            raise ValueError("file tree is too deep")
        for item in entries:
            key, path = item["key"], item["path"]
            if not key or key in nodes:
                raise ValueError("invalid file tree identities or paths")
            if not _workspace_path_ok(path) or path in paths:
                raise ValueError("invalid file tree identities or paths")
            if parent is not None and not path.startswith(f"{parent}/"):
                raise ValueError("invalid file tree identities or paths")
            nodes[key] = item
            paths.add(path)
            if len(nodes) > 512:
                raise ValueError("file tree has too many nodes")
            if item["kind"] == "file":
                if "children" in item or "loaded" in item or "truncated" in item:
                    raise ValueError("file nodes cannot declare directory fields")
            if item.get("loaded") is False and "children" in item:
                raise ValueError("unloaded directory has children")
            walk(item.get("children", ()), depth + 1, path)

    walk(items, 1, None)
    return nodes


def slider_value_allowed(props: Mapping[str, Any], value: Any) -> bool:
    minimum, maximum, step = props.get("min", 0), props.get("max", 100), props.get("step", 1)
    if not finite_number(value) or not minimum <= value <= maximum or step <= 0:
        return False
    if props.get("dots"):
        return value in (minimum, maximum) or value in [float(key) for key in props.get("marks", {})]
    steps = (value - minimum) / step
    return finite_number(steps) and abs(steps - round(steps)) <= 1e-7


def valid_url(value: str, *, iframe: bool = False) -> bool:
    """Accept host-relative or HTTP(S) resources, with stricter iframe authorities."""
    if not value.strip():
        return False
    source = value.strip()
    if iframe:
        if re.search(r"[\x00-\x1f\x7f\\]", value) or source.startswith("///"):
            return False
        if re.match(r"^[a-z][a-z0-9+.-]*:", source, re.I) and not re.match(r"^https?://", source, re.I):
            return False
        authority = re.match(r"^(?:https?:)?//([^/?#]*)", source, re.I)
        if authority and (not authority[1] or re.search(r"[\s%@<>^|]", authority[1])):
            return False
    try:
        parsed = urlsplit(urljoin("https://webui.invalid/", source.replace("\\", "/")))
        parsed.port  # Validate the optional port while accepting port zero.
        return (parsed.scheme in ("http", "https") and bool(parsed.hostname)
                and not re.search(r"[\s<>^|]", parsed.netloc)
                and (not iframe or not (parsed.username or parsed.password)))
    except ValueError:
        return False


def _valid_dimension(value: Any) -> bool:
    if finite_number(value):
        return 0 <= value <= 4096
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(px|%)", value) if isinstance(value, str) else None
    return match is not None and float(match[1]) <= (100 if match[2] == "%" else 4096)


def _validate_form_props(component: str, props: Mapping[str, Any]) -> str | None:
    if any(not props[key].strip() for key in ("name", "id") if key in props):
        return "form identifiers must not be blank"
    if props.get("validateTrigger") is True:
        return "validateTrigger accepts false or field event names"
    if component == "Form.Item" and props.get("name") in ("__proto__", "constructor", "prototype"):
        return "invalid field name"
    for rule in props.get("rules", ()):
        if not set(rule).difference({"message", "warningOnly"}):
            return "missing form constraint"
        if "message" in rule:
            message = rule["message"]
            texts = message.values() if isinstance(message, Mapping) else (message,)
            if not all(text.strip() for text in texts):
                return "empty form validation message"
        if "min" in rule and "max" in rule and rule["min"] > rule["max"]:
            return "form minimum exceeds maximum"
    return None


def _uses_scope_class(value: object) -> bool:
    if isinstance(value, str):
        return any(token.startswith(_PRESENTATION["scopeClassPrefix"]) for token in value.split())
    return isinstance(value, Mapping) and any(_uses_scope_class(child) for child in value.values())


def validate_props(component: str, props: Mapping[str, Any]) -> str | None:
    """Validate types, required fields and dependent component properties."""
    rule = COMPONENT_RULES[component]
    props = effective_render_props(component, props)
    if not set(rule.get("required", ())) <= props.keys():
        return "required component prop missing"
    for key, value in props.items():
        if key not in rule["props"] or not check_value(rule["props"][key], value):
            return f"invalid {component}.{key}"
    if _uses_scope_class(props.get("className")) or _uses_scope_class(props.get("classNames")):
        return "reserved view scope class"
    if component not in ("Avatar", "Box"):
        styles = props.get("styles", {})
        regions = [value for key, value in styles.items() if key != "popup"]
        regions.extend(styles.get("popup", {}).values())
        if "style" in props:
            regions.append(props["style"])
        if any("backgroundImage" in style or validate_props("Box", {"style": style}) for style in regions):
            return "invalid component style"
    if component in ("Form", "Form.Item"):
        return _validate_form_props(component, props)
    preference = props.get("preference") if component == "Switch" else None
    if preference is not None and not preference["key"].strip():
        return "preference key must not be empty"
    if component == "Switch" and "preference" in props and any(key in props for key in ("checked", "defaultChecked")):
        return "preference cannot be combined with checked or defaultChecked"
    if component == "Button":
        if "form" in props and not props["form"].strip():
            return "empty form reference"
        if "href" in props and ("form" in props or "htmlType" in props):
            return "link buttons do not support form actions"
        label = props.get("value", "")
        labels = label.values() if isinstance(label, Mapping) else (label,)
        accessible = props.get("aria-label", "")
        accessible_labels = accessible.values() if isinstance(accessible, Mapping) else (accessible,)
        if props.get("icon"):
            if not all(text.strip() for text in labels) and not all(
                text.strip() for text in accessible_labels
            ):
                return "icon-only buttons require a non-empty aria-label"
        if "target" in props and "href" not in props:
            return "button target requires href"
    if component == "Dropdown" and props.get("icon") and not props.get("ariaLabel", "").strip():
        return "icon dropdowns require a non-empty ariaLabel"
    if component == "Icon" and "aria-label" in props and not props["aria-label"].strip():
        return "icon label must be non-empty"
    if component == "TextArea":
        auto_size = props.get("autoSize")
        if isinstance(auto_size, Mapping) and auto_size.get("minRows", 1) > auto_size.get("maxRows", math.inf):
            return "minRows exceeds maxRows"
    if component == "Select":
        values = [item["value"] for item in props["options"]]
        value_type = str if props.get("mode") == "tags" else (str if values and isinstance(values[0], str) else float)
        if not _unique(values):
            return "invalid option values"
        if any(value == "" or isinstance(value, str) != (value_type is str) for value in values):
            return "invalid option values"
        for key in ("value", "defaultValue"):
            if key in props and not _selection_allowed(props[key], values, "mode" in props,
                                                      tags=props.get("mode") == "tags", maximum=props.get("maxCount")):
                return "invalid selection"
    if component == "TreeSelect":
        try:
            options = _tree_options(props["treeData"])
        except ValueError as exc:
            return str(exc)
        values = [item["value"] for item in options]
        keys = [item.get("key", item["value"]) for item in options]
        if not all(values) or not all(keys):
            return "invalid tree identities"
        if not _unique(values) or not _unique(keys):
            return "invalid tree identities"
        if props.get("treeCheckable") and props.get("multiple") is False:
            return "treeCheckable conflicts with multiple=false"
        multiple = props.get("treeCheckable", False) or props.get("multiple", False)
        if any(
            key in props and not _selection_allowed(props[key], values, multiple)
            for key in ("value", "defaultValue")
        ):
            return "invalid tree selection"
        expanded = props.get("treeDefaultExpandedKeys", [])
        if not _unique(expanded) or any(key not in keys for key in expanded):
            return "invalid tree expansion"
        if expanded and props.get("treeDefaultExpandAll"):
            return "invalid tree expansion"
    if component == "Button" and "openPanel" in props and re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", props["openPanel"],
    ) is None:
        return "invalid panel instance key"
    if component == "Slider":
        minimum, maximum, step = props.get("min", 0), props.get("max", 100), props.get("step", 1)
        if maximum <= minimum or step <= 0 or not finite_number((maximum - minimum) / step):
            return "invalid slider interval"
        count = (maximum - minimum) / step
        if abs(count - round(count)) > 1e-7:
            return "step must divide interval"
        try:
            marks = [float(key) if key.strip() else math.nan for key in props.get("marks", {})]
        except ValueError:
            return "invalid slider marks"
        if not _unique(marks) or any(not finite_number(mark) or not minimum <= mark <= maximum for mark in marks):
            return "invalid slider marks"
        if any(key in props and not slider_value_allowed(props, props[key]) for key in ("value", "defaultValue")):
            return "invalid slider value"
    if component == "Tabs":
        items = props["items"]
        keys = [item["key"] for item in items]
        if not all(keys) or not _unique(keys):
            return "invalid tab keys"
        enabled = [item["key"] for item in items if not item.get("disabled")]
        if any(key in props and props[key] not in enabled for key in ("activeKey", "defaultActiveKey")):
            return "invalid active tab"
    if component == "FileTree":
        try:
            nodes = _file_tree_nodes(props["treeData"])
        except ValueError as exc:
            return str(exc)
        selected = props.get("selectedKey")
        if selected is not None and nodes.get(selected, {}).get("kind") != "file":
            return "unknown selected file"
        expanded = props.get("expandedKeys", [])
        if not _unique(expanded) or any(nodes.get(key, {}).get("kind") != "directory" for key in expanded):
            return "unknown expanded directory"
    if component == "FilePreview":
        file = props["file"]
        if file is not None and (not file["name"].strip() or not _workspace_path_ok(file["path"])):
            return "invalid preview file"
        if file is not None and "content" not in file and "downloadUrl" not in file:
            return "preview content or URL is required"
        if file is not None and "downloadUrl" in file and not valid_url(file["downloadUrl"]):
            return "invalid preview URL"
    if component == "Panel" and not props["title"].strip():
        return "title is required"
    if component == "MenuItem":
        app_modes = props.get("appModes")
        if app_modes is not None and (not app_modes or not _unique(list(app_modes))):
            return "invalid menu item appModes"
        visible = props.get("visible", True)
        if visible is not False and ("title" not in props or "icon" not in props):
            return "required component prop missing"
        if "title" in props:
            title = props["title"]
            titles = [title] if isinstance(title, str) else list(title.values())
            if any(not value.strip() or len(value.encode("utf-8")) > 200 for value in titles):
                return "invalid menu item title"
        menu_policy = props.get("menuPolicy")
        if isinstance(menu_policy, Mapping):
            for field_name in ("orderOverrides", "visibilityOverrides"):
                overrides = menu_policy.get(field_name)
                if overrides is not None and not _valid_menu_builtin_overrides(overrides):
                    return f"invalid menu item menuPolicy.{field_name}"
        if visible is False:
            has_effective_policy = isinstance(menu_policy, Mapping) and (
                "enableOverflow" in menu_policy
                or "maxVisible" in menu_policy
                or bool(menu_policy.get("orderOverrides"))
                or bool(menu_policy.get("visibilityOverrides"))
            )
            if not has_effective_policy:
                return "hidden menu item requires menuPolicy"
    if component == "SelectItem":
        label = props["label"]
        labels = label.values() if isinstance(label, Mapping) else (label,)
        if any(not text.strip() for text in labels):
            return "SelectItem label is required"
    if component == "ModeItem":
        title = props["title"]
        titles = [title] if isinstance(title, str) else list(title.values())
        if any(not value.strip() or len(value.encode("utf-8")) > 200 for value in titles):
            return "invalid mode item title"
        description = props.get("description")
        if description is not None:
            descriptions = [description] if isinstance(description, str) else list(description.values())
            if any(not value.strip() or len(value.encode("utf-8")) > 400 for value in descriptions):
                return "invalid mode item description"
    if component == "Iframe":
        title = props["title"]
        titles = [title] if isinstance(title, str) else list(title.values())
        if any(not value.strip() or len(value.encode("utf-8")) > 200 for value in titles):
            return "invalid iframe title"
        if ("src" in props) == ("srcDoc" in props):
            return "Iframe requires exactly one document source"
        if any(not re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in props.get("permissions", ())):
            return "invalid iframe permission name"
        document = props.get("srcDoc")
        if document is not None:
            documents = [document] if isinstance(document, str) else list(document.values())
            if any(not value.strip() for value in documents):
                return "iframe document is required"
        source = props.get("src")
        if source is not None:
            sources = [source] if isinstance(source, str) else source.values()
            if any(not valid_url(value, iframe=True) for value in sources):
                return "invalid iframe URL"
    if component == "Avatar":
        style = props.get("style", {})
        if any(key in style and re.fullmatch(r"#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", style[key]) is None
               for key in ("backgroundColor", "color")):
            return "Avatar colors must use hexadecimal notation"
    url_fields = {
        "Button": ("href",),
        "Avatar": ("src",),
        "Card": ("cover",),
        "Tag": ("href",),
        "Image": ("src", "fallback"),
    }
    if any(
        key in props and not valid_url(props[key], iframe=component == "Iframe")
        for key in url_fields.get(component, ())
    ):
        return "invalid resource URL"
    if component == "Box":
        for source in (props, props.get("style", {})):
            if "backgroundImage" in source and not valid_url(source["backgroundImage"]):
                return "invalid resource URL"
            for key in ("width", "height", "minWidth", "maxWidth", "minHeight", "maxHeight", "marginInline"):
                if key not in source:
                    continue
                value = source[key]
                if value == "auto" and key in ("width", "height", "marginInline"):
                    continue
                if (isinstance(value, str) and not value.isascii()) or not _valid_dimension(value):
                    return "invalid Box dimension"
    if component == "Image":
        if isinstance(props.get("preview"), Mapping) and not valid_url(props["preview"]["src"]):
            return "invalid preview URL"
        for key in ("width", "height"):
            if key not in props or props[key] == "auto":
                continue
            if not _valid_dimension(props[key]):
                return "invalid image dimension"
    if component == "Empty" and "image" in props:
        if props["image"] not in ("default", "simple") and not valid_url(props["image"]):
            return "invalid Empty image"
    if component == "Divider" and props.get("orientation") == "vertical" and props.get("children"):
        return "vertical Divider cannot have a title"
    if component == "Dropdown":
        items = props["items"]
        keys = [item["key"] for item in items]
        if not items or any(not key.strip() for key in keys):
            return "invalid dropdown items"
        if not _unique(keys) or any(not item["label"].strip() for item in items):
            return "invalid dropdown items"
    return None


def _selection_allowed(
    value: Any,
    values: list[Any],
    multiple: bool,
    *,
    tags: bool = False,
    maximum: int | None = None,
) -> bool:
    if multiple != isinstance(value, (list, tuple)):
        return False
    selected = list(value) if multiple else ([] if value is None else [value])
    return (_unique(selected) and (maximum is None or not multiple or len(selected) <= maximum)
            and all((isinstance(item, str) and bool(item)) if tags else item in values for item in selected))


def selection_change_allowed(component: str, props: Mapping[str, Any], value: Any) -> bool:
    """Allow existing unavailable values to be retained, but never newly selected."""
    initial = props.get("value", props.get("defaultValue"))
    retained = initial if isinstance(initial, (list, tuple)) else ([] if initial is None else [initial])
    if component == "Select":
        if value is None and not props.get("allowClear"):
            return False
        options = props["options"]
        values = [item["value"] for item in options]
        if not _selection_allowed(
            value, values, "mode" in props, tags=props.get("mode") == "tags", maximum=props.get("maxCount"),
        ):
            return False
        selected = value if isinstance(value, (list, tuple)) else [value]
        return not any(
            item.get("disabled") and item["value"] in selected and item["value"] not in retained
            for item in options
        )
    values = [item["value"] for item in _tree_options(props["treeData"]) if _tree_selectable(item, props)]
    return _selection_allowed(value, [*values, *retained], bool(props.get("treeCheckable") or props.get("multiple")))


def _tree_selectable(item: Mapping[str, Any], props: Mapping[str, Any]) -> bool:
    if item.get("disabled"):
        return False
    if props.get("treeCheckable"):
        return item.get("checkable", True) and not item.get("disableCheckbox")
    return item.get("selectable", True)


def validate_event_data(component: str, event: str, data: Mapping[str, Any], props: Mapping[str, Any]) -> bool:
    """Check event data before business handlers, including mutable selection values."""
    rule = COMPONENT_RULES.get(component, {}).get("events", {}).get(event)
    if rule is None or not check_value(rule, data):
        return False
    if component == "Form":
        # Form.disabled can be overridden on individual fields.
        return bool(data["changedValues"])
    if props.get("disabled") or props.get("loading", False) is not False:
        return False
    if component == "SelectItem":
        option = data["option"]
        return data["value"] == option["value"] and validate_props(component, option) is None
    if component == "Button":
        return submits_form(props) or not data
    if component in ("Input", "Input.Password", "TextArea"):
        return not (props.get("readOnly") and event == "ui.change")
    if component == "Slider":
        return slider_value_allowed(props, data["value"])
    if component == "Tabs":
        return any(item["key"] == data["activeKey"] and not item.get("disabled") for item in props["items"])
    if component in ("Select", "TreeSelect"):
        if event == "ui.clear":
            return props.get("allowClear", False)
        if event == "ui.search":
            return props.get("showSearch", "mode" in props)
        value = data["value"]
        if event == "ui.change":
            return selection_change_allowed(component, props, value)
        if component == "Select" and props.get("mode") == "tags":
            return isinstance(value, str) and bool(value)
        if component == "Select":
            values = [item["value"] for item in props["options"] if not item.get("disabled")]
        else:
            values = [item["value"] for item in _tree_options(props["treeData"]) if _tree_selectable(item, props)]
        for item in values:
            if value.__class__ is item.__class__ and value == item:
                return True
            if finite_number(value) and finite_number(item) and value == item:
                return True
        return False
    if component == "FileTree":
        if props.get("status") not in (None, "ready"):
            return False
        try:
            nodes = _file_tree_nodes(props["treeData"])
        except ValueError:
            return False
        item = nodes.get(data.get("key"))
        if event == "ui.select":
            return item is not None and item["kind"] == "file"
        if event != "ui.change" or item is None or item["kind"] != "directory":
            return False
        if "expandedKeys" in data:
            expanded = data["expandedKeys"]
            if not _unique(expanded) or any(nodes.get(key, {}).get("kind") != "directory" for key in expanded):
                return False
            if (data["key"] in expanded) != data["expanded"]:
                return False
        return True
    if component == "Dropdown":
        item = next((entry for entry in props["items"] if entry["key"] == data["key"]), None)
        return item is not None and not item.get("disabled")
    return True
