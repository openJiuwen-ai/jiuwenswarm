# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Windows Python stdio MCP children default to system code page; force UTF-8."""

from __future__ import annotations

import pytest

from jiuwenswarm.common import mcp_config
from jiuwenswarm.common.mcp_config import build_mcp_server_config


def _build(command: str, env: dict[str, str] | None = None):
    entry = {
        "name": "demo-python",
        "transport": "stdio",
        "command": command,
        "args": ["server.py"],
    }
    if env is not None:
        entry["env"] = env
    cfg = build_mcp_server_config(entry)
    assert cfg is not None
    return cfg


@pytest.mark.parametrize(
    "command",
    [
        "python",
        "python3",
        "python.exe",
        "python3.12.exe",
        r"C:\Python312\python.exe",
        "py",
        "py.exe",
    ],
)
def test_windows_python_launcher_receives_utf8_env(monkeypatch, command: str) -> None:
    monkeypatch.setattr(mcp_config, "_IS_WINDOWS", True)

    cfg = _build(command)

    assert cfg.params["env"] == {
        "PYTHONIOENCODING": "utf-8",
    }


def test_windows_python_empty_env_dict_receives_utf8_env(monkeypatch) -> None:
    monkeypatch.setattr(mcp_config, "_IS_WINDOWS", True)

    cfg = _build("python", env={})

    assert cfg.params["env"] == {
        "PYTHONIOENCODING": "utf-8",
    }


def test_windows_python_preserves_user_env(monkeypatch) -> None:
    monkeypatch.setattr(mcp_config, "_IS_WINDOWS", True)

    cfg = _build("python", env={"LOG_LEVEL": "DEBUG"})

    assert cfg.params["env"] == {
        "LOG_LEVEL": "DEBUG",
        "PYTHONIOENCODING": "utf-8",
    }


def test_windows_python_resolves_placeholders_and_adds_utf8_env(monkeypatch) -> None:
    monkeypatch.setattr(mcp_config, "_IS_WINDOWS", True)
    entry = {
        "name": "demo-python",
        "transport": "stdio",
        "command": "python",
        "args": ["server.py"],
        "env": {"TOKEN": "${MY_TOKEN}"},
    }

    cfg = build_mcp_server_config(
        entry,
        credential_resolver=lambda key: "secret" if key == "MY_TOKEN" else None,
    )

    assert cfg is not None
    assert cfg.params["env"] == {
        "TOKEN": "secret",
        "PYTHONIOENCODING": "utf-8",
    }


@pytest.mark.parametrize(
    "env",
    [
        {"PYTHONIOENCODING": "gbk"},
        {"pythonioencoding": "gbk"},
    ],
)
def test_windows_python_respects_explicit_encoding_env(monkeypatch, env: dict[str, str]) -> None:
    monkeypatch.setattr(mcp_config, "_IS_WINDOWS", True)

    cfg = _build("python", env=env)

    assert cfg.params["env"] == env


def test_windows_python_pythonutf8_override_still_gets_stdio_encoding(monkeypatch) -> None:
    monkeypatch.setattr(mcp_config, "_IS_WINDOWS", True)

    cfg = _build("python", env={"PYTHONUTF8": "0"})

    assert cfg.params["env"] == {
        "PYTHONUTF8": "0",
        "PYTHONIOENCODING": "utf-8",
    }


@pytest.mark.parametrize("command", ["npx", "node", "uvx", "python-wrapper", "mypython.exe"])
def test_windows_non_python_launcher_unchanged(monkeypatch, command: str) -> None:
    monkeypatch.setattr(mcp_config, "_IS_WINDOWS", True)

    cfg = _build(command)

    assert "env" not in cfg.params


def test_non_windows_python_launcher_unchanged(monkeypatch) -> None:
    monkeypatch.setattr(mcp_config, "_IS_WINDOWS", False)

    cfg = _build("python")

    assert "env" not in cfg.params
