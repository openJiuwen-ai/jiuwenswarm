# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Security unit tests for multimodal image path & magic-byte validation in user_prompt_builder."""

from __future__ import annotations

import ast
import base64
import logging
import os

import pytest
from pathlib import Path

_BUILDER_PY = (
    Path(__file__).resolve().parents[3]
    / "jiuwenswarm"
    / "agents"
    / "harness"
    / "common"
    / "prompt"
    / "user_prompt_builder.py"
)


def _load_image_helpers():
    src = _BUILDER_PY.read_text(encoding="utf-8")
    tree = ast.parse(src)
    wanted_fns = {
        "_is_blocked_inline_image_path",
        "_matches_inline_image_magic",
        "_image_data_uri_from_path",
    }
    wanted_assigns = {
        "_VISION_INLINE_IMAGE_MIME_TYPES",
        "_MAX_VISION_INLINE_IMAGE_BYTES",
        "_SENSITIVE_IMAGE_PATH_PREFIXES",
        "_SENSITIVE_IMAGE_PATH_SEGMENTS",
    }
    body = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted_fns:
            body.append(node)
        elif isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if any(t in wanted_assigns for t in targets):
                body.append(node)
    ns = {
        "Path": Path,
        "base64": base64,
        "logger": logging.getLogger("test_user_prompt_image"),
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), str(_BUILDER_PY), "exec"), ns)
    return ns


def test_image_data_uri_rejects_non_image_host_files(tmp_path: Path) -> None:
    ns = _load_image_helpers()
    fn = ns["_image_data_uri_from_path"]

    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("root:x:0:0:root:/root:/bin/bash\n", encoding="utf-8")
    assert fn(str(secret_file), "image/png") == ""

    env_file = tmp_path / ".env"
    env_file.write_bytes(b"\x89PNG\r\n\x1a\nAPI_KEY=secret")
    assert fn(str(env_file), "image/png") == ""

    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    ssh_png = ssh_dir / "key.png"
    ssh_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    assert fn(str(ssh_png), "image/png") == ""


def test_image_data_uri_accepts_real_png_and_jpeg(tmp_path: Path) -> None:
    ns = _load_image_helpers()
    fn = ns["_image_data_uri_from_path"]

    png_file = tmp_path / "ok.png"
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    png_file.write_bytes(png_bytes)
    uri = fn(str(png_file), "image/png")
    assert uri.startswith("data:image/png;base64,")
    assert base64.b64decode(uri.split(",", 1)[1]) == png_bytes

    jpg_file = tmp_path / "ok.jpg"
    jpg_bytes = b"\xff\xd8\xff\xe0" + b"\x00" * 32
    jpg_file.write_bytes(jpg_bytes)
    assert fn(str(jpg_file), "image/jpeg").startswith("data:image/jpeg;base64,")
    assert fn(str(jpg_file), "image/png") == ""


@pytest.mark.skipif(os.name == "nt", reason="POSIX root workspace")
def test_root_workspace_allows_images_only_in_the_bound_agent_directory() -> None:
    ns = _load_image_helpers()
    ns["get_agent_root_dir"] = lambda: Path("/root/app-data/tenant-a/agent")
    is_blocked = ns["_is_blocked_inline_image_path"]

    assert not is_blocked(Path("/root/app-data/tenant-a/agent/picture.png"))
    assert is_blocked(Path("/root/app-data/tenant-b/agent/picture.png"))
    assert is_blocked(Path("/root/app-data/tenant-a/agent/.ssh/picture.png"))
