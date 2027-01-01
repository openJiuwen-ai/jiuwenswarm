# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""file_lock() must not re-create a directory it already created for this process."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.session import project_store


@pytest.fixture(autouse=True)
def _clean_ensured_dirs():
    project_store._ENSURED_DIRS.clear()
    yield
    project_store._ENSURED_DIRS.clear()


@pytest.fixture(name="mkdirs")
def _mkdirs(monkeypatch):
    calls: list[Path] = []
    original = Path.mkdir

    def record(self, *args, **kwargs):
        calls.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", record)
    return calls


def test_repeated_locks_create_the_directory_once(tmp_path, mkdirs):
    data = tmp_path / "agent" / "projects.json"

    for _ in range(3):
        with project_store.file_lock(data):
            pass

    assert mkdirs == [data.parent]
    assert data.parent.is_dir()
    assert (tmp_path / "agent" / "projects.json.lock").is_file()


def test_directory_removed_behind_the_cache_is_recreated(tmp_path, mkdirs):
    data = tmp_path / "agent" / "projects.json"
    with project_store.file_lock(data):
        pass
    shutil.rmtree(data.parent)

    with project_store.file_lock(data):
        assert data.parent.is_dir()

    assert mkdirs.count(data.parent) == 2


def test_concurrent_first_locks_agree_on_the_directory(tmp_path):
    data = tmp_path / "agent" / "projects.json"
    order: list[str] = []
    errors: list[BaseException] = []

    def hold(name: str) -> None:
        try:
            with project_store.file_lock(data):
                order.append(name)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=hold, args=(f"t{index}",)) for index in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert sorted(order) == ["t0", "t1", "t2", "t3"]
