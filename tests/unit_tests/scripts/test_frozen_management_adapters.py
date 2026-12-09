# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Frozen builds must bundle the management adapters loaded by module name."""

from __future__ import annotations

import ast
from pathlib import Path

from jiuwenswarm.server.worker.management_adapters import _PROVIDERS

ROOT = Path(__file__).resolve().parents[3]
SPEC_PATH = ROOT / "scripts" / "jiuwenswarm.spec"
WEBUI_ADAPTER = "jiuwenswarm.extensions_v2.webui.adapter"


def _provider_modules() -> set[str]:
    """Return the module names the runtime registry loads with ``import_module()``."""
    return {module for module, _class_name, _methods in _PROVIDERS.values()}


def _assigned_name(node: ast.AST) -> str | None:
    """Return the variable a statement adds values to, if any.

    Recognizes ``name = ...``, ``name: T = ...``, ``name += ...`` and
    ``name.extend(...)`` / ``name.append(...)``.
    """
    if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names = [target.id for target in targets if isinstance(target, ast.Name)]
        return names[0] if names else None
    if (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and node.value.func.attr in {"extend", "append"}
        and isinstance(node.value.func.value, ast.Name)
    ):
        return node.value.func.value.id
    return None


def _hidden_import_coverage(source: str) -> tuple[set[str], set[str]]:
    """Return the modules and packages that flow into the spec's ``hiddenimports``.

    Starting from ``hiddenimports``, follow every variable its values refer to
    (such as ``lazy_runtime_submodules``) and collect string literals and
    ``collect_submodules`` packages from statements that feed those variables.
    Loops that feed them contribute their iterated package names. Strings that
    only reach other variables, such as ``excludes``, are not counted.
    """
    tree = ast.parse(source)
    # Values that feed a variable, and loop iterables whose body feeds it.
    values: dict[str, list[ast.AST]] = {}
    loops: dict[str, list[ast.AST]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.For):
            for child in ast.walk(node):
                name = _assigned_name(child)
                if name:
                    loops.setdefault(name, []).append(node.iter)
        name = _assigned_name(node)
        if name and node.value is not None:
            values.setdefault(name, []).append(node.value)

    modules: set[str] = set()
    packages: set[str] = set()
    pending = ["hiddenimports"]
    seen: set[str] = set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        for value in values.get(name, []):
            for node in ast.walk(value):
                if isinstance(node, ast.Name):
                    pending.append(node.id)
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "collect_submodules"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    packages.add(node.args[0].value)
            modules.update(
                node.value
                for node in ast.walk(value)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            )
        # for package in ("a", "b"): name += collect_submodules(package)
        for iterable in loops.get(name, []):
            packages.update(
                node.value
                for node in ast.walk(iterable)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            )
    return modules, packages


def _uncovered(source: str) -> list[str]:
    modules, packages = _hidden_import_coverage(source)
    return sorted(
        module
        for module in _provider_modules()
        if module not in modules and not any(module.startswith(package + ".") for package in packages)
    )


def test_registry_lists_the_dynamic_adapters():
    modules = _provider_modules()
    assert modules
    assert all(module.startswith("jiuwenswarm.") for module in modules)


def test_spec_declares_every_management_adapter():
    """``import_module()`` hides these modules from PyInstaller's import graph,
    so each must reach ``hiddenimports`` directly or through a collected package."""
    uncovered = _uncovered(SPEC_PATH.read_text(encoding="utf-8"))
    assert not uncovered, f"Add to hiddenimports in scripts/jiuwenswarm.spec: {uncovered}"


def test_an_excluded_adapter_is_not_counted_as_bundled():
    source = SPEC_PATH.read_text(encoding="utf-8")
    declaration = f'    "{WEBUI_ADAPTER}",\n'
    assert source.count(declaration) == 1
    moved = source.replace(declaration, "").replace("excludes = [\n", f"excludes = [\n{declaration}", 1)
    assert moved != source

    assert WEBUI_ADAPTER in _uncovered(moved)
