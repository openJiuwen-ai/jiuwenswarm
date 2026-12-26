# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests verifying openJiuwen-DeepSearch skill keeps TLS verification enabled by default."""

from __future__ import annotations

import ast
from pathlib import Path

_MAIN_PY = (
    Path(__file__).resolve().parents[3]
    / "jiuwenswarm"
    / "resources"
    / "agent"
    / "workspace"
    / "skills"
    / "workswarm-builtin"
    / "references"
    / "capabilities"
    / "openJiuwen-DeepSearch"
    / "scripts"
    / "main.py"
)


def test_deepsearch_skill_does_not_force_disable_tls() -> None:
    src = _MAIN_PY.read_text(encoding="utf-8")
    assert 'os.environ["LLM_SSL_VERIFY"] = "false"' not in src
    assert 'os.environ["TOOL_SSL_VERIFY"] = "false"' not in src
    assert '"verify_ssl": False' not in src
    assert 'os.environ.setdefault("LLM_SSL_VERIFY", "true")' in src
    assert 'os.environ.setdefault("TOOL_SSL_VERIFY", "true")' in src


def test_env_bool_defaults_to_true_and_honors_explicit_false(monkeypatch) -> None:
    tree = ast.parse(_MAIN_PY.read_text(encoding="utf-8"))
    fn_node = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_env_bool"
    )
    ns: dict = {"os": __import__("os")}
    exec(compile(ast.Module(body=[fn_node], type_ignores=[]), str(_MAIN_PY), "exec"), ns)
    env_bool = ns["_env_bool"]

    monkeypatch.delenv("LLM_SSL_VERIFY", raising=False)
    assert env_bool("LLM_SSL_VERIFY", default=True) is True
    monkeypatch.setenv("LLM_SSL_VERIFY", "true")
    assert env_bool("LLM_SSL_VERIFY", default=True) is True
    monkeypatch.setenv("LLM_SSL_VERIFY", "false")
    assert env_bool("LLM_SSL_VERIFY", default=True) is False
    monkeypatch.setenv("LLM_SSL_VERIFY", "0")
    assert env_bool("LLM_SSL_VERIFY", default=True) is False
