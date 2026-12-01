# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify shared backing behavior independently of either runtime's lifecycle."""

import base64
import os
from pathlib import Path

import pytest

from jiuwenbox.models.policy import DirectoryMount, FileMount, SecurityPolicy
from jiuwenbox.supervisor import filesystem


@pytest.mark.parametrize("is_file", [False, True])
def test_backing_names_and_existing_content(tmp_path, is_file):
    materialize = filesystem.materialize_files if is_file else filesystem.materialize_directories
    rows = materialize(["/data/item"], tmp_path, SecurityPolicy(), os.getuid(), os.getgid())
    path = tmp_path / base64.urlsafe_b64encode(b"/data/item").decode().rstrip("=")
    assert rows == [{"host_path": str(path), "sandbox_path": "/data/item"}]
    content = path if is_file else path / "kept"
    content.write_bytes(b"preserved\x00content")
    assert materialize(["/data/item"], tmp_path, SecurityPolicy(), os.getuid(), os.getgid()) == rows
    assert content.read_bytes() == b"preserved\x00content"


@pytest.mark.parametrize("is_file,euid,userns,mode,expected", [
    (False, 0, True, "0755", 0o757),
    (True, 0, True, "0600", 0o606),
    (True, 0, True, "0755", 0o757),
    (False, 0, False, "0755", 0o755),
    (True, 0, False, "0600", 0o600),
    (False, 1000, True, "0755", 0o755),
    (True, 1000, True, "0600", 0o600),
])
def test_permissions_preserve_root_and_user_namespace_fallbacks(
    tmp_path, monkeypatch, is_file, euid, userns, mode, expected,
):
    ownership = []
    monkeypatch.setattr(filesystem.os, "geteuid", lambda: euid)
    monkeypatch.setattr(filesystem.os, "chown", lambda path, uid, gid: ownership.append((uid, gid)))
    policy = SecurityPolicy()
    policy.namespace.user = userns
    spec = FileMount(path="/entry", permissions=mode) if is_file else DirectoryMount(path="/entry", permissions=mode)
    materialize = filesystem.materialize_files if is_file else filesystem.materialize_directories
    row, = materialize([spec], tmp_path, policy, 1000, 1001)
    assert ownership == [(1000, 1001)]
    assert Path(row["host_path"]).stat().st_mode & 0o777 == expected


@pytest.mark.parametrize("is_file", [False, True])
def test_chown_failure_preserves_existing_write_fallback(tmp_path, monkeypatch, is_file):
    def denied(*_):
        raise PermissionError("test chown denied")

    monkeypatch.setattr(filesystem.os, "chown", denied)
    monkeypatch.setattr(filesystem.os, "geteuid", lambda: 1000)
    # Treat the backing owner as different from the current process.
    monkeypatch.setattr(filesystem.os, "getuid", lambda: 123456)
    spec = FileMount(path="/entry", permissions="0755") if is_file else DirectoryMount(path="/entry", permissions="0755")
    materialize = filesystem.materialize_files if is_file else filesystem.materialize_directories
    row, = materialize([spec], tmp_path, SecurityPolicy(), 1000, 1001)
    assert Path(row["host_path"]).stat().st_mode & 0o777 == 0o757
