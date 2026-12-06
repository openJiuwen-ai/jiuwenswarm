# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``file_lock`` must not keep a lock on an inode the path no longer points to."""

from __future__ import annotations

import os

from jiuwenswarm.server.runtime.session import project_store


def test_file_lock_reopens_after_lock_file_inode_changed(tmp_path, monkeypatch):
    """A waiter that opened the lock file before GC unlinked it must retry.

    GC (``_remove_lock_under_probe``) unlinks the orphan lock while holding
    the flock. A process already blocked in ``_acquire`` still holds the old
    fd; without the inode check it would enter the critical section on the
    unlinked inode while a new opener locks the new one.
    """
    data_path = tmp_path / "resource.json"
    lock_path = data_path.with_suffix(data_path.suffix + ".lock")
    real_stat = os.stat
    fake_returns = []

    def fake_stat(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if (
            not fake_returns
            and os.fspath(path) == os.fspath(lock_path)
        ):
            fake_returns.append(True)
            return os.stat_result(
                (
                    result.st_mode,
                    result.st_ino + 1,
                    result.st_dev,
                    result.st_nlink,
                    result.st_uid,
                    result.st_gid,
                    result.st_size,
                    result.st_atime,
                    result.st_mtime,
                    result.st_ctime,
                )
            )
        return result

    monkeypatch.setattr(project_store.os, "name", "posix")
    monkeypatch.setattr(project_store.os, "stat", fake_stat)

    entered = []
    with project_store.file_lock(data_path):
        entered.append(True)

    assert entered == [True]
    assert fake_returns == [True]
