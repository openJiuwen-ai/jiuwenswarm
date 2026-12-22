# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Lightweight config reads must not pull in the Symphony/OpenJiuwen layer."""

from __future__ import annotations

import sys
import types

import pytest

from jiuwenswarm.common import config as config_module
from jiuwenswarm.common import system_plugin_recovery


class _ExplodingModule(types.ModuleType):
    """Fail loudly if a light path touches the Symphony config module."""

    def __getattr__(self, name: str):
        raise AssertionError(f"light path imported jiuwenswarm.common.symphony_config.{name}")


@pytest.fixture(name="no_symphony")
def _no_symphony(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.common.symphony_config",
        _ExplodingModule("jiuwenswarm.common.symphony_config"),
    )


def test_config_without_symphony_does_not_resolve_symphony(
    no_symphony: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolved = {"extensions": {"install_dir": "pkgs"}, "symphony": {"enabled": True}}
    monkeypatch.setattr(config_module, "_resolved_config", lambda: dict(resolved))
    monkeypatch.setattr(config_module, "apply_runtime_model_config", lambda cfg: cfg)

    assert config_module.get_config_without_symphony() == resolved


def test_extension_config_value_uses_light_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        config_module,
        "get_config_without_symphony",
        lambda: {"extensions": {"install_dir": "  pkgs  "}},
    )
    monkeypatch.setattr(
        config_module,
        "get_config",
        lambda: (_ for _ in ()).throw(AssertionError("full get_config must not run")),
    )

    assert system_plugin_recovery._extension_config_value("install_dir") == "pkgs"


def test_extension_config_value_tolerates_a_broken_light_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _broken():
        raise OSError("config disappeared")

    monkeypatch.setattr(config_module, "get_config_without_symphony", _broken)

    assert system_plugin_recovery._extension_config_value("install_dir") == ""
