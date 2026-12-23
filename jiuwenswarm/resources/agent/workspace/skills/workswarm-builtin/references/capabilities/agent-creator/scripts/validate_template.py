#!/usr/bin/env python3
"""Validate an agent template package in three stages.

L0: Check for unresolved placeholders and incomplete display fields.
L1: Check for load blockers using only the standard library (JSON, AST and file system).
L2: Run validate_hot_load_worker.py in a subprocess and parse its result.

Run L2 only after L0 and L1 both pass.

Usage:
    validate_template.py <path | agent-name>
    validate_template.py <path> --no-hot-load

Exit code: 0 for PASS, 1 for FAIL or PARTIAL. See the RESULT line if hot loading was skipped.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


def write_stdout(text: str) -> None:
    """CLI product output to fd 1 (avoid print/sys.stdout for G.LOG.02)."""
    os.write(1, text.encode("utf-8"))


HOT_LOAD_WORKER = Path(__file__).resolve().parent / "validate_hot_load_worker.py"
HOT_LOAD_TIMEOUT_SEC = 120

LAYER_QUALITY = "L0 Package quality"
LAYER_STATIC = "L1 Static checks for load blockers"
LAYER_HOT_LOAD = "L2 Hot loading in the harness"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
TODO_MARKER = "[TODO"
TODO_SCAN_SUFFIXES = (".md", ".py", ".json")
TODO_SKIP_DIRS = {"__pycache__", ".git", ".state"}
SKILL_MODES = ("all", "auto_list")
I18N_FIELDS = ("display_name", "display_description", "default_init_input")
FIXED_LIST_FIELDS = (("tags", 3), ("quick_inputs", 3))
OPTIONAL_ARRAY_FIELDS = ("skills", "tools", "rails", "mcps", "subagents")
_LEGACY_CAMEL_KEYS = {
    "packageType": "package_type",
    "displayName": "display_name",
    "displayDescription": "display_description",
    "defaultInitInput": "default_init_input",
    "defaultInitPrompt": "default_init_input",
    "quickInputs": "quick_inputs",
}
FORBIDDEN_ROOT_NAMES = {
    "artifact_root",
    "output_root",
    "workspace_root",
    "base_output_dir",
}
FORBIDDEN_OUTPUT_PARAMS = {
    "artifact_root",
    "output_root",
    "workspace_root",
    "base_output_dir",
    "absolute_path",
}
PATH_RECEIVER_WRITE_METHODS = {
    "mkdir",
    "touch",
    "write_bytes",
    "write_text",
}
PATH_ARGUMENT_WRITE_METHODS = {
    "save",
    "to_csv",
    "to_excel",
    "to_html",
    "to_json",
    "to_markdown",
    "to_parquet",
}


class Layer:
    """Collect blocking errors, advisory warnings and informational notes for one layer."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.errors: list[tuple[str, str]] = []
        self.warnings: list[str] = []
        self.notes: list[str] = []
        self.skip_reason = ""
        self.skip_fix = ""

    def error(self, msg: str, fix: str = "") -> None:
        self.errors.append((msg, fix))

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)

    def note(self, msg: str) -> None:
        self.notes.append(msg)

    def skip(self, reason: str, fix: str = "") -> None:
        self.skip_reason = reason
        self.skip_fix = fix

    @property
    def tag(self) -> str:
        return self.name.split()[0]

    @property
    def status(self) -> str:
        if self.skip_reason:
            return "SKIP"
        return "FAIL" if self.errors else "PASS"

    def render(self) -> str:
        lines = [f"---- {self.name} ----"]
        if self.status == "SKIP":
            lines.append(f"  SKIP  {self.skip_reason}")
            if self.skip_fix:
                lines.append(f"        -> {self.skip_fix}")
            return "\n".join(lines)
        lines.append(
            f"  {self.status}  {len(self.errors)} error(s), {len(self.warnings)} warning(s)"
        )
        for msg, fix in self.errors:
            lines.append(f"    x {msg}")
            if fix:
                lines.append(f"      -> {fix}")
        for msg in self.warnings:
            lines.append(f"    ! {msg}")
        for msg in self.notes:
            lines.append(f"    . {msg}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


from workspace_paths import get_agent_workspace_dir


def get_agent_templates_local_dir() -> Path:
    return get_agent_workspace_dir() / "plugins" / "agent_templates" / "local"


def resolve_pkg(arg: str) -> Path:
    p = Path(arg).expanduser()
    if p.is_dir():
        return p.resolve()
    local = get_agent_templates_local_dir() / arg
    if local.is_dir():
        return local.resolve()
    raise FileNotFoundError(
        f"Package directory not found: {arg} (also checked {get_agent_templates_local_dir()})"
    )


def _read_json(path: Path, layer: Layer, *, label: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        layer.error(f"{label}: cannot parse JSON: {exc}")
        return None
    if not isinstance(payload, dict):
        layer.error(f"{label}: expected a JSON object at the top level")
        return None
    return payload


def _resolve_declared_path(
    pkg: Path, raw: str, *, field: str, must_be_dir: bool, layer: Layer
) -> Path | None:
    """Resolve paths using the loader's _resolve_new_manifest_path rules."""
    if not raw:
        layer.error(f"manifest.json: {field} is empty")
        return None
    if Path(raw).expanduser().is_absolute():
        layer.error(
            f"manifest.json: {field} must be relative to the package, got absolute path {raw!r}",
            "Use a relative path such as './xxx'",
        )
        return None
    resolved = (pkg / raw).resolve()
    if not resolved.is_relative_to(pkg):
        layer.error(f"manifest.json: {field} {raw!r} points outside the package")
        return None
    if not resolved.exists():
        layer.error(f"manifest.json: {field} points to a missing path: {raw}")
        return None
    kind_ok = resolved.is_dir() if must_be_dir else resolved.is_file()
    if not kind_ok:
        expected = "directory" if must_be_dir else "file"
        layer.error(f"manifest.json: expected a {expected} for {field}: {raw}")
        return None
    return resolved


# ---------------------------------------------------------------------------
# L0 package quality
# ---------------------------------------------------------------------------


def _check_todo_residue(pkg: Path, layer: Layer) -> None:
    for path in sorted(pkg.rglob("*")):
        if not path.is_file() or path.suffix not in TODO_SCAN_SUFFIXES:
            continue
        if any(part in TODO_SKIP_DIRS for part in path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        hits = [n for n, line in enumerate(text.splitlines(), 1) if TODO_MARKER in line]
        if not hits:
            continue
        shown = ", ".join(str(n) for n in hits[:5])
        more = f" ({len(hits)} occurrences in total)" if len(hits) > 5 else ""
        rel = path.relative_to(pkg).as_posix()
        layer.error(f"{rel}: unresolved [TODO] placeholders on lines {shown}{more}")


def _check_i18n(value: Any, field: str, layer: Layer) -> None:
    if not isinstance(value, dict):
        layer.error(f"manifest.json: {field} must be an object with 'en' and 'zh' keys")
        return
    for lang in ("en", "zh"):
        if not str(value.get(lang) or "").strip():
            layer.error(f"manifest.json: {field}.{lang} must not be empty")


def _check_default_init_consistency(manifest: dict[str, Any], layer: Layer) -> None:
    default_input = manifest.get("default_init_input")
    quick = manifest.get("quick_inputs")
    if not isinstance(default_input, dict) or not isinstance(quick, list) or not quick:
        return
    first = quick[0]
    if not isinstance(first, dict):
        return
    if any(default_input.get(lang) != first.get(lang) for lang in ("en", "zh")):
        layer.error(
            "manifest.json: default_init_input must match quick_inputs[0] exactly",
            "Copy the first quick_inputs entry into default_init_input",
        )


def _check_legacy_camel_keys(obj: Any, layer: Layer, prefix: str = "") -> None:
    """Reject leftover camelCase manifest keys; canonical names are snake_case."""
    if not isinstance(obj, dict):
        return
    for old, new in _LEGACY_CAMEL_KEYS.items():
        if old not in obj:
            continue
        field = f"{prefix}.{old}" if prefix else old
        layer.error(
            f"manifest.json: use '{new}' instead of the legacy field '{old}'",
            f"Rename {field} to {new}",
        )
    for key in ("tools", "rails", "mcps"):
        items = obj.get(key)
        if not isinstance(items, list):
            continue
        for idx, item in enumerate(items):
            _check_legacy_camel_keys(item, layer, prefix=f"{key}[{idx}]")


def _check_display_fields(manifest: dict[str, Any], layer: Layer) -> None:
    _check_legacy_camel_keys(manifest, layer)
    for field in I18N_FIELDS:
        _check_i18n(manifest.get(field), field, layer)

    for field, expected in FIXED_LIST_FIELDS:
        value = manifest.get(field)
        if not isinstance(value, list):
            layer.error(f"manifest.json: expected {field!r} to be an array of {expected} items")
            continue
        if len(value) != expected:
            layer.error(
                f"manifest.json: {field} must contain exactly {expected} items, got {len(value)}"
            )
        for idx, item in enumerate(value):
            _check_i18n(item, f"{field}[{idx}]", layer)

    _check_default_init_consistency(manifest, layer)

    display = manifest.get("display_description")
    zh_desc = display.get("zh") if isinstance(display, dict) else None
    if isinstance(zh_desc, str) and zh_desc and not 40 <= len(zh_desc) <= 50:
        layer.warn(
            f"manifest.json: display_description.zh has {len(zh_desc)} characters (recommended: 40-50)"
        )

    if not str(manifest.get("description") or "").strip():
        layer.error("manifest.json: description must not be empty")

    category = manifest.get("category")
    if not isinstance(category, str) or not category.strip():
        layer.error(
            "manifest.json: category must be a nonempty string",
            "Choose a category such as Design, Engineering, Life or IndustryConsultant",
        )

    if "avatar" not in manifest:
        layer.error(
            "manifest.json: missing avatar field",
            'Set "avatar": "" for packages generated by this skill',
        )
    elif manifest.get("avatar") != "":
        layer.error(
            "manifest.json: avatar must be an empty string",
            'Set "avatar": "" and omit the avatar path and avatars/ directory',
        )


def _persona_named_md(pkg: Path) -> tuple[bool, bool, bool]:
    """Return (has_zh_slot, has_en_slot, has_flat_named) for package-named persona files."""
    persona_dir = pkg / "persona"
    name = pkg.name
    if not persona_dir.is_dir():
        return False, False, False
    has_zh = (persona_dir / "zh" / f"{name}.md").is_file() or (
        persona_dir / "cn" / f"{name}.md"
    ).is_file() or (persona_dir / f"{name}.zh.md").is_file() or (
        persona_dir / f"{name}.cn.md"
    ).is_file()
    has_en = (persona_dir / "en" / f"{name}.md").is_file() or (
        persona_dir / f"{name}.en.md"
    ).is_file()
    has_flat = (persona_dir / f"{name}.md").is_file()
    return has_zh, has_en, has_flat


def _persona_slot_text(pkg: Path, *, lang: str) -> str | None:
    """Read package-named persona markdown for one language slot, if present."""
    persona_dir = pkg / "persona"
    name = pkg.name
    if not persona_dir.is_dir():
        return None
    candidates: list[Path] = []
    if lang == "zh":
        candidates = [
            persona_dir / "zh" / f"{name}.md",
            persona_dir / "cn" / f"{name}.md",
            persona_dir / f"{name}.zh.md",
            persona_dir / f"{name}.cn.md",
        ]
    elif lang == "en":
        candidates = [
            persona_dir / "en" / f"{name}.md",
            persona_dir / f"{name}.en.md",
        ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return None


def _check_quality(pkg: Path, manifest: dict[str, Any], layer: Layer) -> None:
    _check_todo_residue(pkg, layer)
    _check_display_fields(manifest, layer)
    if not (pkg / "README.md").is_file():
        layer.error("README.md is missing")
    has_zh, has_en, has_flat = _persona_named_md(pkg)
    if has_zh or has_en:
        if not (has_zh and has_en):
            layer.warn(
                "Only one persona language is present. Provide both zh and en in "
                f"persona/{{zh,en}}/{pkg.name}.md or persona/{pkg.name}.[zh|en].md"
            )
        else:
            zh_text = _persona_slot_text(pkg, lang="zh")
            en_text = _persona_slot_text(pkg, lang="en")
            # Keep the if-condition to <=3 boolean expressions (G.CTL.03).
            zh_norm = zh_text.strip() if isinstance(zh_text, str) else ""
            en_norm = en_text.strip() if isinstance(en_text, str) else ""
            if zh_norm and zh_norm == en_norm:
                layer.warn(
                    "The zh and en personas have identical text. "
                    "Write a separate English persona instead of copying the Chinese text"
                )
        return
    if has_flat:
        layer.warn(
            f"Single-language persona/{pkg.name}.md found. Use persona/{{zh,en}}/{pkg.name}.md for new packages"
        )
        return
    layer.warn(
        f"Missing persona file {pkg.name}.md. Expected persona/{{zh,en}}/{pkg.name}.md or a flat file of that name"
    )


# ---------------------------------------------------------------------------
# L1 helpers for inspecting Python syntax trees
# ---------------------------------------------------------------------------


def _callee_name(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    return getattr(func, "attr", "")


def _string_literal(node: ast.expr | None) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def _dict_value(node: ast.Dict, key: str) -> ast.expr | None:
    for raw_key, value in zip(node.keys, node.values):
        if isinstance(raw_key, ast.Constant) and raw_key.value == key:
            return value
    return None


def _has_base(cls: ast.ClassDef, keyword: str) -> bool:
    for base in cls.bases:
        name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
        if keyword in name:
            return True
    return False


def _has_async_method(cls: ast.ClassDef, name: str) -> bool:
    return any(
        isinstance(node, ast.AsyncFunctionDef) and node.name == name
        for node in cls.body
    )


def _required_init_params(init: ast.FunctionDef) -> int:
    """Count required constructor arguments other than self."""
    args = init.args
    positional = [a.arg for a in (*args.posonlyargs, *args.args)]
    if positional and positional[0] in ("self", "cls"):
        positional = positional[1:]
    required = max(0, len(positional) - len(args.defaults))
    required += sum(1 for default in args.kw_defaults if default is None)
    return required


def _target_names(target: ast.expr) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names: list[str] = []
        for item in target.elts:
            names.extend(_target_names(item))
        return names
    return []


def _contains_package_path(node: ast.AST, package_path_vars: set[str]) -> bool:
    return any(
        isinstance(child, ast.Name)
        and (child.id == "__file__" or child.id in package_path_vars)
        for child in ast.walk(node)
    )


def _open_mode_is_write(node: ast.Call) -> bool:
    mode = _string_literal(node.args[1]) if len(node.args) > 1 else ""
    for keyword in node.keywords:
        if keyword.arg == "mode":
            mode = _string_literal(keyword.value)
            break
    return any(flag in mode for flag in ("w", "a", "x", "+"))


def _is_runtime_cwd_bypass(node: ast.Call) -> bool:
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr in {"cwd", "getcwd"}
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in {"Path", "os"}
    )


def _is_package_path_write(node: ast.Call, package_path_vars: set[str]) -> bool:
    attr = _callee_name(node.func)
    if attr in PATH_RECEIVER_WRITE_METHODS:
        return _contains_package_path(node.func, package_path_vars)
    if attr == "open":
        return _contains_package_path(
            node.func, package_path_vars
        ) and _open_mode_is_write(node)
    if isinstance(node.func, ast.Name) and node.func.id == "open":
        return (
            bool(node.args)
            and _contains_package_path(node.args[0], package_path_vars)
            and _open_mode_is_write(node)
        )
    if attr in PATH_ARGUMENT_WRITE_METHODS:
        return any(_contains_package_path(arg, package_path_vars) for arg in node.args)
    return False


def _check_runtime_path_policy(
    tree: ast.Module, rel: str, component: str, layer: Layer
) -> None:
    """Detect explicit path policy violations without attempting full data flow analysis."""
    package_path_vars: set[str] = set()

    assignments = sorted(
        (
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.Assign, ast.AnnAssign))
        ),
        key=lambda node: getattr(node, "lineno", 0),
    )
    for node in assignments:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            for name in _target_names(target):
                if name in FORBIDDEN_ROOT_NAMES:
                    layer.error(
                        f"{rel}: custom root variable {name!r} is not allowed",
                        "Use the root provided by the JiuwenSwarm or OpenJiuwen runtime",
                    )

        value = node.value
        if value is not None and _contains_package_path(value, package_path_vars):
            for target in targets:
                package_path_vars.update(_target_names(target))

    for node in sorted(
        (n for n in ast.walk(tree) if isinstance(n, ast.Call)), key=lambda n: n.lineno
    ):
        if _is_runtime_cwd_bypass(node):
            fix = (
                "Pass the tool's output path explicitly as an input"
                if component == "Tool"
                else "Use get_workspace() for internal state"
            )
            layer.error(
                f"{rel}: Path.cwd() and os.getcwd() are not allowed (line {node.lineno})",
                fix,
            )
        if _is_package_path_write(node, package_path_vars):
            fix = (
                "Package paths are read-only. Pass the tool's output path explicitly"
                if component == "Tool"
                else "Package paths are read-only. Use get_workspace() for internal state"
            )
            layer.error(
                f"{rel}: {component} must not write runtime files inside the package (line {node.lineno})",
                fix,
            )


def _check_no_arg_init(
    cls: ast.ClassDef, rel: str, layer: Layer, *, required: bool, fix: str
) -> None:
    init = next(
        (
            n
            for n in cls.body
            if isinstance(n, ast.FunctionDef) and n.name == "__init__"
        ),
        None,
    )
    if init is None:
        if required:
            layer.error(f"{rel}: {cls.name} must define an __init__ callable without arguments", fix)
        return
    missing = _required_init_params(init)
    if missing:
        layer.error(
            f"{rel}: {cls.name}.__init__ must accept no arguments, got {missing} required arguments",
            fix,
        )


def _check_tool_card(cls: ast.ClassDef, rel: str, layer: Layer) -> None:
    call = next(
        (
            node
            for node in ast.walk(cls)
            if isinstance(node, ast.Call) and _callee_name(node.func) == "ToolCard"
        ),
        None,
    )
    if call is None:
        layer.warn(
            f"{rel}: no literal ToolCard(...) call in {cls.name}. "
            "Cannot verify id, name or input_params statically"
        )
        return
    kwargs = {kw.arg: kw.value for kw in call.keywords if kw.arg}
    for key in ("id", "name"):
        if key not in kwargs:
            layer.error(f"{rel}: ToolCard must explicitly set {key!r}")
    params = kwargs.get("input_params")
    if params is None:
        layer.error(
            f"{rel}: ToolCard must set input_params",
            'Even without arguments, use input_params={"type": "object", "properties": {}}',
        )
        return
    if not isinstance(params, ast.Dict):
        layer.warn(
            f'{rel}: input_params is not a literal dict. Cannot verify "type": "object" statically'
        )
        return
    has_object_type = any(
        isinstance(key, ast.Constant)
        and key.value == "type"
        and isinstance(value, ast.Constant)
        and value.value == "object"
        for key, value in zip(params.keys, params.values)
    )
    if not has_object_type:
        layer.error(
            f'{rel}: input_params must include "type": "object"',
            'Even without arguments, use {"type": "object", "properties": {}}',
        )
    properties = _dict_value(params, "properties")
    if isinstance(properties, ast.Dict):
        for raw_key in properties.keys:
            key = _string_literal(raw_key)
            if key in FORBIDDEN_OUTPUT_PARAMS:
                layer.error(
                    f"{rel}: input_params.properties must not expose {key!r}",
                    "Require output_dir for file output. Do not expose other output root parameters",
                )


def _load_declared_class(
    pkg: Path, item: Any, *, field: str, layer: Layer
) -> tuple[ast.ClassDef | None, str, ast.Module | None]:
    if not isinstance(item, dict) or "file" not in item:
        layer.error(f"manifest.json: {field} must contain both 'file' and 'class'")
        return None, field, None
    raw = str(item["file"])
    path = _resolve_declared_path(
        pkg, raw, field=f"{field}.file", must_be_dir=False, layer=layer
    )
    if path is None:
        return None, raw, None
    rel = path.relative_to(pkg).as_posix()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        layer.error(f"{rel}: Python syntax error on line {exc.lineno}: {exc.msg}")
        return None, rel, None
    except (OSError, UnicodeDecodeError) as exc:
        layer.error(f"{rel}: read failed: {exc}")
        return None, rel, None

    class_name = str(item.get("class") or item.get("class_name") or "")
    if not class_name:
        layer.error(f"manifest.json: {field} is missing 'class'")
        return None, rel, tree
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return node, rel, tree
    defined = [n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    layer.error(
        f"{rel}: class {class_name!r} not found (defined classes: {', '.join(defined) or 'none'})"
    )
    return None, rel, tree


# ---------------------------------------------------------------------------
# L1 component checks
# ---------------------------------------------------------------------------


def _check_manifest_basics(pkg: Path, manifest: dict[str, Any], layer: Layer) -> None:
    if not NAME_RE.match(pkg.name):
        layer.error(f"Package directory name {pkg.name!r} must use kebab-case")
    package_type = manifest.get("package_type")
    if package_type != "agent_template":
        layer.error(
            f"manifest.json: package_type must be 'agent_template', got {package_type!r}"
        )
    source = manifest.get("source")
    if source != "local":
        layer.error(
            f"manifest.json: source must be 'local', got {source!r}",
            'Set "source": "local" for packages generated by this skill',
        )
    version = manifest.get("version")
    if not isinstance(version, str) or not version.strip():
        layer.error(
            "manifest.json: version must be a nonempty string",
            "Start at 1.0.0. For installed experts, register_template.py --bump increments the patch version",
        )
    package_name = manifest.get("name")
    if package_name != pkg.name:
        layer.error(
            f"manifest.json: name ({package_name!r}) must match the package directory ({pkg.name!r})"
        )
    for removed_field in ("agent_card", "agentCard"):
        if removed_field in manifest:
            layer.error(f"manifest.json: remove unsupported field {removed_field!r}")
    for field in OPTIONAL_ARRAY_FIELDS:
        if manifest.get(field) == []:
            layer.error(
                f"manifest.json: {field} is an empty array",
                f"Omit {field} entirely when empty instead of writing []",
            )


def _check_unsupported_sections(manifest: dict[str, Any], layer: Layer) -> None:
    forbidden = {
        "subagents": "Remove the subagents field and subagents/ directory",
        "mcps": "Remove the mcps field and mcps/ directory",
        "model": "Remove the model field and model.json. This skill does not create a separate model configuration",
    }
    for key, fix in forbidden.items():
        if manifest.get(key):
            layer.error(
                f"manifest.json: this skill does not support {key!r}",
                fix,
            )


def _check_persona(pkg: Path, manifest: dict[str, Any], layer: Layer) -> None:
    persona = manifest.get("persona")
    if not isinstance(persona, dict) or "dir" not in persona:
        layer.error('manifest.json: persona is required, e.g. {"dir": "./persona"}')
        return
    persona_dir = _resolve_declared_path(
        pkg, str(persona["dir"]), field="persona.dir", must_be_dir=True, layer=layer
    )
    if persona_dir is None:
        return
    if not any(p.is_file() for p in persona_dir.rglob("*.md")):
        layer.error(f"{persona['dir']}: no Markdown files in the persona directory")


def _check_skill_dir(pkg: Path, skill_dir: Path, layer: Layer) -> None:
    rel = skill_dir.relative_to(pkg).as_posix()
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        layer.error(f"{rel}: missing SKILL.md")
        return
    try:
        text = skill_md.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        layer.error(f"{rel}/SKILL.md: read failed: {exc}")
        return
    match = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    if not match:
        layer.error(f"{rel}/SKILL.md: missing YAML frontmatter")
        return
    front = match.group(1)
    name = re.search(r"^name\s*:\s*['\"]?([^'\"\s]+)['\"]?\s*$", front, re.MULTILINE)
    if not name:
        layer.error(f"{rel}/SKILL.md: missing 'name' in frontmatter")
    elif name.group(1) != skill_dir.name:
        layer.error(
            f"{rel}/SKILL.md: frontmatter name {name.group(1)!r} must match directory name {skill_dir.name!r}"
        )
    if not re.search(r"^description\s*:\s*\S", front, re.MULTILINE):
        layer.error(f"{rel}/SKILL.md: missing 'description' in frontmatter")


def _check_skills(pkg: Path, manifest: dict[str, Any], layer: Layer) -> None:
    for idx, raw_item in enumerate(manifest.get("skills") or []):
        field = f"skills[{idx}]"
        item = {"dir": raw_item} if isinstance(raw_item, str) else raw_item
        if not isinstance(item, dict) or "dir" not in item:
            layer.error(f"manifest.json: {field} must contain 'dir'")
            continue
        skill_dir = _resolve_declared_path(
            pkg, str(item["dir"]), field=f"{field}.dir", must_be_dir=True, layer=layer
        )
        if skill_dir is None:
            continue
        mode = item.get("mode", "all")
        if mode not in SKILL_MODES:
            layer.error(
                f"manifest.json: {field}.mode must be one of {' / '.join(SKILL_MODES)}, got {mode!r}"
            )
        _check_skill_dir(pkg, skill_dir, layer)


def _check_capability_display_fields(item: Any, *, field: str, layer: Layer) -> None:
    """Require per-entry display_name / display_description on tools[] and rails[]."""
    if not isinstance(item, dict):
        return
    for key in ("display_name", "display_description"):
        _check_i18n(item.get(key), f"{field}.{key}", layer)


def _check_tools(pkg: Path, manifest: dict[str, Any], layer: Layer) -> None:
    for idx, item in enumerate(manifest.get("tools") or []):
        field = f"tools[{idx}]"
        _check_capability_display_fields(item, field=field, layer=layer)
        cls, rel, tree = _load_declared_class(pkg, item, field=field, layer=layer)
        if tree is not None:
            _check_runtime_path_policy(tree, rel, "Tool", layer)
        if cls is None:
            continue
        if not _has_base(cls, "Tool"):
            layer.error(
                f"{rel}: {cls.name} must inherit from Tool",
                "from openjiuwen.core.foundation.tool import Tool, ToolCard",
            )
        _check_no_arg_init(
            cls,
            rel,
            layer,
            required=True,
            fix="Define def __init__(self) -> None and construct the ToolCard inside it",
        )
        if not _has_async_method(cls, "invoke"):
            layer.error(f"{rel}: {cls.name} is missing async def invoke(...)")
        _check_tool_card(cls, rel, layer)


def _check_rails(pkg: Path, manifest: dict[str, Any], layer: Layer) -> None:
    for idx, item in enumerate(manifest.get("rails") or []):
        field = f"rails[{idx}]"
        _check_capability_display_fields(item, field=field, layer=layer)
        cls, rel, tree = _load_declared_class(pkg, item, field=field, layer=layer)
        if tree is not None:
            _check_runtime_path_policy(tree, rel, "Rail", layer)
        if cls is None:
            continue
        if not _has_base(cls, "Rail"):
            layer.error(f"{rel}: {cls.name} must inherit from a Rail base class such as DeepAgentRail")
        _check_no_arg_init(
            cls,
            rel,
            layer,
            required=False,
            fix="The loader constructs rails without arguments. Obtain dependencies in lifecycle hooks",
        )


def _check_structure(pkg: Path, manifest: dict[str, Any], layer: Layer) -> None:
    _check_manifest_basics(pkg, manifest, layer)
    _check_unsupported_sections(manifest, layer)
    _check_persona(pkg, manifest, layer)
    _check_skills(pkg, manifest, layer)
    _check_tools(pkg, manifest, layer)
    _check_rails(pkg, manifest, layer)


# ---------------------------------------------------------------------------
# Static validation entry point
# ---------------------------------------------------------------------------


def validate_static(pkg: Path) -> list[Layer]:
    """Collect all L0 and L1 errors in a single pass using the standard library."""
    quality = Layer(LAYER_QUALITY)
    static = Layer(LAYER_STATIC)

    manifest_path = pkg / "manifest.json"
    if not manifest_path.is_file():
        static.error("Missing manifest.json", "Run init_template.py to initialize the package first")
        return [quality, static]

    manifest = _read_json(manifest_path, static, label="manifest.json")
    if manifest is None:
        return [quality, static]

    _check_quality(pkg, manifest, quality)
    _check_structure(pkg, manifest, static)
    _check_enterprise_code_entries(pkg, manifest, static)
    return [quality, static]


def _enterprise_edition() -> bool:
    return os.environ.get("JIUWENSWARM_EDITION", "").strip().lower() == "enterprise"


def _check_enterprise_code_entries(
    pkg: Path, manifest: dict[str, Any], layer: Layer
) -> None:
    """企业版用户自建专家包禁止 tools / rails / subagents。"""
    if not _enterprise_edition():
        return
    for field in ("tools", "rails", "subagents"):
        if manifest.get(field):
            layer.error(
                f"manifest.json: 企业版不能声明 {field!r}",
                f"删除 {field} 及对应目录；企业版自建专家只保留 persona、skills、mcps 等非代码条目",
            )
    for dirname in ("tools", "rails", "subagents"):
        path = pkg / dirname
        if path.exists():
            layer.error(
                f"企业版不能包含 {dirname}/ 目录",
                f"删除 {dirname}/；企业版热装载会拒绝带代码条目的自建包",
            )


# ---------------------------------------------------------------------------
# Hot-load validation runs in a subprocess to isolate openjiuwen imports.
# ---------------------------------------------------------------------------


def _apply_worker_result(layer: Layer, payload: dict[str, Any]) -> None:
    status = str(payload.get("status") or "")
    if status == "skip":
        layer.skip(
            str(payload.get("skip_reason") or "Hot loading was skipped"),
            str(payload.get("skip_fix") or ""),
        )
        return
    for item in payload.get("errors") or []:
        if isinstance(item, (list, tuple)) and item:
            msg = str(item[0])
            fix = str(item[1]) if len(item) > 1 else ""
            layer.error(msg, fix)
        elif isinstance(item, str):
            layer.error(item)
    for note in payload.get("notes") or []:
        layer.note(str(note))
    if status not in ("pass", "fail"):
        layer.skip(
            f"Unknown worker status: {status!r}",
            "Check the output protocol of validate_hot_load_worker.py",
        )


def _parse_worker_stdout(stdout: str) -> dict[str, Any] | None:
    for line in reversed(stdout.splitlines()):
        text = line.strip()
        if not text:
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


def validate_hot_load(pkg: Path) -> Layer:
    """Run the L2 worker and populate the layer from its last JSON line."""
    layer = Layer(LAYER_HOT_LOAD)
    if not HOT_LOAD_WORKER.is_file():
        layer.skip(
            f"Hot-load worker not found: {HOT_LOAD_WORKER}",
            "Place validate_hot_load_worker.py in the same scripts directory as this file",
        )
        return layer

    cmd = [sys.executable, str(HOT_LOAD_WORKER), str(pkg)]
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=HOT_LOAD_TIMEOUT_SEC,
            check=False,
        )
    except subprocess.TimeoutExpired:
        layer.skip(
            f"Hot-load worker timed out after {HOT_LOAD_TIMEOUT_SEC}s",
            "Check for tools or rails blocking during import or binding",
        )
        return layer
    except OSError as exc:
        layer.skip(
            f"Cannot start the hot-load worker: {exc}",
            "Check the Python interpreter and scripts/validate_hot_load_worker.py",
        )
        return layer

    payload = _parse_worker_stdout(completed.stdout or "")
    if payload is None:
        detail = (completed.stderr or completed.stdout or "").strip()
        if len(detail) > 300:
            detail = detail[-300:]
        hint = f". End of stderr/stdout: {detail}" if detail else ""
        layer.skip(
            f"Hot-load worker returned no valid JSON (exit={completed.returncode}){hint}",
            "Check the openjiuwen runtime environment and worker crash logs",
        )
        return layer

    _apply_worker_result(layer, payload)
    return layer


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def _print_summary(quality: Layer, static: Layer, hot: Layer) -> None:
    parts = []
    for layer in (quality, static, hot):
        state = "SKIP" if layer.status == "SKIP" else f"{len(layer.errors)} error(s)"
        parts.append(f"{layer.tag}={state}")
    summary = "  ".join(parts)

    if static.errors:
        tail = f", then the {len(quality.errors)} L0 error(s)" if quality.errors else ""
        write_stdout(f"RESULT: FAIL   {summary}\n")
        write_stdout(
            f"NEXT:   Fix the {len(static.errors)} L1 load blocker(s){tail} and rerun validation\n"
        )
        return
    if quality.errors:
        write_stdout(f"RESULT: FAIL   {summary}\n")
        write_stdout(f"NEXT:   Fix the {len(quality.errors)} L0 error(s) and rerun validation\n")
        return
    if hot.errors:
        write_stdout(f"RESULT: FAIL   {summary}\n")
        write_stdout("NEXT:   Fix the L2 package errors and rerun validation\n")
        return
    if hot.status == "SKIP":
        write_stdout(f"RESULT: PARTIAL   {summary}\n")
        write_stdout(
            "NEXT:   L0 and L1 passed, but L2 was skipped. Resolve the issue above before registering.\n"
        )
        return
    write_stdout(f"RESULT: PASS   {summary}\n")
    write_stdout(
        "NEXT:   Run register_template.py for the selected mode, then report the result as described in SKILL.md\n"
    )


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Validate an agent template (L0 quality, L1 static checks, L2 hot loading)"
    )
    parser.add_argument("target", help="Absolute package path or agent name under local/")
    parser.add_argument(
        "--no-hot-load", action="store_true", help="Run only L0 and L1, skipping hot loading"
    )
    args = parser.parse_args()

    try:
        pkg = resolve_pkg(args.target)
    except FileNotFoundError as exc:
        write_stdout(f"Error: {exc}\n")
        return 1

    write_stdout(f"Validating agent template: {pkg.name}\n")
    write_stdout(f"  Path: {pkg}\n\n")

    quality, static = validate_static(pkg)
    if args.no_hot_load:
        hot = Layer(LAYER_HOT_LOAD)
        hot.skip("Skipped with --no-hot-load", "Remove this flag to run hot loading")
    elif quality.errors or static.errors:
        hot = Layer(LAYER_HOT_LOAD)
        hot.skip("Skipped because static validation failed", "Fix the L0 and L1 errors and rerun validation")
    else:
        hot = validate_hot_load(pkg)

    for layer in (quality, static, hot):
        write_stdout(layer.render() + "\n")
        write_stdout("\n")
    _print_summary(quality, static, hot)

    ok = all(layer.status == "PASS" for layer in (quality, static, hot))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
