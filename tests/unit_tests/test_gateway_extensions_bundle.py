# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regression checks for modules only imported by installed Gateway packages."""

from importlib import import_module
from importlib.metadata import distribution
from pathlib import Path

import pytest

from scripts import verify_gateway_extensions_bundle as verifier


ROOT = Path(__file__).resolve().parents[2]


def test_spec_keeps_plugin_only_gateway_modules():
    source = (ROOT / "scripts/jiuwenswarm.spec").read_text(encoding="utf-8")
    compact = "".join(source.split())
    assert '"agent_gateway.extensions_v2.webui.ops",' in compact


def test_verifier_requires_a_frozen_process(monkeypatch):
    monkeypatch.setattr(verifier.sys, "frozen", False, raising=False)
    with pytest.raises(RuntimeError, match="frozen executable"):
        verifier.verify_gateway_extensions_bundle()


def test_verifier_imports_every_registered_module(monkeypatch):
    monkeypatch.setattr(verifier.sys, "frozen", True, raising=False)
    imported = []
    monkeypatch.setattr(verifier, "import_module", imported.append)
    verifier.verify_gateway_extensions_bundle()
    assert imported == list(verifier.VERIFIED_MODULES)


@pytest.mark.parametrize(
    "builder",
    ["build-exe.ps1", "build-exe.bat", "build-electron-exe.ps1", "build-macos.sh"],
)
def test_desktop_builds_run_the_frozen_gateway_extensions_check(builder):
    source = (ROOT / "scripts" / builder).read_text(encoding="utf-8")
    assert "verify_gateway_extensions_bundle.py" in source


def test_plugin_only_modules_belong_to_the_installed_external_gateway():
    package_root = Path(distribution("agent-gateway").locate_file("agent_gateway")).resolve()
    for name in verifier.PLUGIN_ONLY_MODULES:
        assert name.startswith("agent_gateway.")
        module = import_module(name)
        assert Path(module.__file__).resolve().is_relative_to(package_root)


def test_lazy_namespace_modules_belong_to_jiuwenswarm():
    # In-repo entries of the frozen bundle check (namespace-package modules
    # lazily imported by path-loaded extensions) are owned by jiuwenswarm,
    # not the external agent-gateway distribution; keep the two lists apart
    # so the ownership guards above stay meaningful.
    assert verifier.VERIFIED_MODULES == verifier.PLUGIN_ONLY_MODULES + verifier.LAZY_NAMESPACE_MODULES
    for name in verifier.LAZY_NAMESPACE_MODULES:
        assert name.startswith("jiuwenswarm.")
        import_module(name)
