# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Structural guard for #8053: no second response once the download is committed."""

from __future__ import annotations

import ast
from pathlib import Path

_SOURCE = Path(__file__).resolve().parents[3] / "jiuwenswarm/channels/web/app_web.py"


def _handler_method(tree: ast.AST, name: str) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found")


def test_write_json_in_the_error_path_is_guarded_by_headers_sent() -> None:
    method = _handler_method(ast.parse(_SOURCE.read_text(encoding="utf-8")), "_serve_verified_local_download")

    handlers = [h for node in ast.walk(method) if isinstance(node, ast.Try) for h in node.handlers]
    error_handlers = [h for h in handlers if any(
        isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute) and inner.func.attr == "_write_json"
        for inner in ast.walk(h)
    )]
    assert error_handlers, "expected an error handler that writes a JSON response"

    for handler in error_handlers:
        guarded = any(
            isinstance(stmt, ast.If)
            and isinstance(stmt.test, ast.Name)
            and stmt.test.id == "headers_sent"
            and any(isinstance(body, ast.Return) for body in stmt.body)
            for stmt in handler.body
        )
        assert guarded, "the error handler must return early once headers_sent is True"
