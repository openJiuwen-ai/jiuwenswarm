# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Worker metadata caching must never share runtime state or stale definitions."""

import asyncio
import json
import os
from unittest.mock import Mock

import pytest

from jiuwenswarm.common import extension_cache as cache
from jiuwenswarm.common import paths


@pytest.fixture(autouse=True)
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_CONFIG_SOURCE", "yaml")
    monkeypatch.setenv("JIUWENSWARM_EXTENSION_CACHE", "1")
    monkeypatch.setattr(paths, "get_profile_data_dir", lambda: tmp_path)


def test_manifest_unchanged_then_rewritten_and_deleted(tmp_path):
    from jiuwenswarm.server.runtime.extension_package_manager import read_package_manifest

    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"list":[1]}')
    original = manifest.stat()
    read_package_manifest(tmp_path)["list"].clear()
    assert read_package_manifest(tmp_path) == {"list": [1]}
    manifest.write_text('{"list":[2]}')
    os.utime(manifest, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert read_package_manifest(tmp_path) == {"list": [2]}
    manifest.unlink()
    assert read_package_manifest(tmp_path) is None
    manifest.write_text("invalid")
    assert read_package_manifest(tmp_path) is None
    manifest.write_text('{"list":[3]}')
    assert read_package_manifest(tmp_path) == {"list": [3]}


def test_template_isolated_and_member_edits_invalidate(tmp_path):
    member = tmp_path / "leader"
    member.mkdir()
    path = member / "intro.md"
    path.write_text("before")
    reader = Mock(side_effect=lambda _: {"team": [path.read_text()]})
    cache.load("group", tmp_path, reader)["team"].clear()
    assert cache.load("group", tmp_path, reader)["team"] == ["before"]
    reader.assert_called_once()
    path.write_text("after")
    assert cache.load("group", tmp_path, reader)["team"] == ["after"]
    (member / "new.md").touch()
    cache.load("group", tmp_path, reader)
    assert reader.call_count == 3


def test_disable_profile_and_eviction(tmp_path, monkeypatch):
    path = tmp_path / "card"
    path.write_text("{}")
    reader = Mock(side_effect=lambda p: json.loads(p.read_text()))
    monkeypatch.setattr(cache, "_MAX_ENTRIES", 1)
    for kind in ("expert", "expert", "manifest", "expert"):
        cache.load(kind, path, reader)
    assert reader.call_count == 3
    monkeypatch.setattr(paths, "get_profile_data_dir", lambda: tmp_path / "another")
    cache.load("expert", path, reader)
    monkeypatch.setenv("JIUWENSWARM_EXTENSION_CACHE", "0")
    cache.load("expert", path, reader)
    assert reader.call_count == 5


def test_edit_while_reading_does_not_publish(tmp_path):
    file = tmp_path / "manifest.json"
    file.write_text("old")

    def replace(path):
        value = path.read_text()
        path.write_text("changed")
        return value

    assert cache.load("manifest", file, replace) == "old"
    assert cache.load("manifest", file, lambda p: p.read_text()) == "changed"


def test_skill_headers_share_only_in_same_scope(tmp_path):
    path = tmp_path / "SKILL.md"
    path.write_text("first")
    seen = []

    async def read(p):
        seen.append(p)
        return {"description": p.read_text()}

    async def run():
        first = await cache.aload("skill", path, read, ("a",))
        first.clear()
        assert (await cache.aload("skill", path, read, ("a",)))["description"] == "first"
        assert len(seen) == 1
        await cache.aload("skill", path, read, ("b",))
        assert len(seen) == 2
        path.write_text("second")
        assert (await cache.aload("skill", path, read, ("a",)))["description"] == "second"

    asyncio.run(run())


def test_directory_check_without_windows_attributes(tmp_path, monkeypatch):
    monkeypatch.delattr(cache.stat, "FILE_ATTRIBUTE_REPARSE_POINT", raising=False)
    assert not cache._linked(tmp_path)


def test_same_tick_rewrite_has_distinct_revision(tmp_path, monkeypatch):
    from types import SimpleNamespace

    path = tmp_path / "manifest.json"
    path.write_bytes(b"one")
    info = path.stat()
    fixed = SimpleNamespace(st_dev=info.st_dev, st_ino=info.st_ino, st_size=3,
                            st_ctime_ns=cache.time.time_ns(), st_mtime_ns=info.st_mtime_ns)
    monkeypatch.setattr(cache, "os", SimpleNamespace(name="posix", fstat=lambda _: fixed))
    before = cache._revision(path)
    path.write_bytes(b"two")
    assert cache._revision(path) != before
