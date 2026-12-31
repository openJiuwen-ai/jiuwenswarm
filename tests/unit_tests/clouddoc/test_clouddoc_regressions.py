# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Consolidated regression tests (merged from 3 small test modules)."""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

from jiuwenswarm.clouddoc.providers.base import DocProvider

# --- the package's callers ---

REPO = pathlib.Path(__file__).resolve().parents[3]


# The only places outside the package that may name it: the agent adapter, the
# permission rail and the Gateway plugin, each through ``clouddoc.host``. A new
# caller is a new hook into the core and belongs on this list on purpose, not by drift.
HOOK_FILES = frozenset({
    "jiuwenswarm/server/runtime/agent_adapter/interface_deep.py",
    "jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py",
    "jiuwenswarm/extensions/co_scribe/extension.py",
})


def test_only_the_hook_points_call_into_the_package():
    offenders = []
    for path in (REPO / "jiuwenswarm").rglob("*.py"):
        rel = path.relative_to(REPO).as_posix()
        if rel.startswith("jiuwenswarm/clouddoc/"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if "jiuwenswarm.clouddoc" not in text:
            continue
        if rel not in HOOK_FILES:
            offenders.append(rel)
            continue
        named = set(re.findall(r"jiuwenswarm\.clouddoc\.[\w.]+", text))
        if any(not name.startswith("jiuwenswarm.clouddoc.host.") for name in named):
            offenders.append(f"{rel}: {sorted(named)}")
    assert offenders == []

# --- from test_layering.py ---


ROOT = pathlib.Path(__file__).resolve().parents[3] / "jiuwenswarm" / "clouddoc"

PKG = "jiuwenswarm.clouddoc."

LAYERS = {
    "wording": 0, "settings": 0,
    "providers": 1,
    "edits": 2, "receipts": 2, "workmode": 2, "authority": 2, "state": 2,
    "tools": 3,
    "watch": 4,
    "panel": 5,
    "host": 6,
}

PROVIDER_SUBLAYERS = {"base": 0, "kinds": 0, "textmap": 0, "formats": 0, "google": 1, "feishu": 1, "factory": 2, "routing": 2}

HOST_PREFIXES = ("jiuwenswarm.", "openjiuwen")

MAY_IMPORT_HOST = ("settings", "host")

# The message wire format: the watcher speaks it to hand a turn to the agentserver,
# and it carries no runtime of its own, so every layer may use it.
WIRE_PREFIXES = ("jiuwenswarm.common.e2a.", "jiuwenswarm.common.schema.")


def _modules():
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).with_suffix("").as_posix().replace("/", ".")
        if rel.endswith("__init__"):
            rel = rel[: -len(".__init__")] or "__init__"
        yield rel, path


def _imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name


def _layer(rel):
    return LAYERS.get(rel.split(".")[0])


def _provider_sublayer(rel):
    parts = rel.split(".")
    return PROVIDER_SUBLAYERS.get(parts[1]) if parts[0] == "providers" and len(parts) > 1 else None


@pytest.mark.parametrize("rel, path", [m for m in _modules() if m[0] != "__init__"])
def test_a_module_imports_only_from_its_layer_or_below(rel, path):
    mine = _layer(rel)
    assert mine is not None, f"{rel}: not assigned to a layer in this test"
    for mod in _imports(path):
        if mod.startswith(PKG):
            target = mod[len(PKG):]
            theirs = _layer(target)
            assert theirs is not None, f"{rel} imports {mod}, which has no layer"
            assert theirs <= mine, f"{rel} (layer {mine}) imports upward from {target} (layer {theirs})"
            if mine == theirs == LAYERS["providers"]:
                a, b = _provider_sublayer(rel), _provider_sublayer(target)
                if a is not None and b is not None:
                    assert b <= a, f"{rel} imports upward within providers from {target}"
        elif mod.startswith(HOST_PREFIXES) and not mod.startswith(("jiuwenswarm.clouddoc", *WIRE_PREFIXES)):
            assert rel.split(".")[0] in MAY_IMPORT_HOST, f"{rel} imports the host application ({mod}); only settings and host may"

# --- from test_provider_contract.py ---


def test_the_abstract_base_still_declares_what_it_used_to():
    """A method quietly dropped from DocProvider would take its implementations'
    obligation with it, and nothing would fail.
    """
    for name in ("read", "edit_batch", "list_comments", "reply_comment", "capabilities"):
        assert hasattr(DocProvider, name), f"DocProvider 少了 {name}"

