"""File-identity caches for read-only host configuration snapshots (no TTL)."""

import os
import threading


def file_identity(path):
    """Detect replacement, edits and deletion; unreadable files never hit a cache."""
    if path is None:
        return None
    try:
        info = path.stat()
    except FileNotFoundError:
        return str(path), None
    except OSError:
        return object()
    return str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class ConfigurationSnapshotCache:
    """One cached value per owner. Returned values must not be mutated by callers."""

    def __init__(self):
        self._key = None
        self._value = None
        self._lock = threading.RLock()

    def read(self, loader, *, paths=(), context=()):
        with self._lock:
            return self._read(loader, paths, context)

    def _read(self, loader, paths, context):
        from jiuwenswarm.common.utils import get_config_file

        files = (get_config_file(), *paths)
        key = (tuple(file_identity(path) for path in files), tuple(os.environ.items()), context)
        if key != self._key:
            value = loader()
            # Do not cache a snapshot assembled across a concurrent file edit.
            after = (tuple(file_identity(path) for path in files), tuple(os.environ.items()), context)
            self._key = key if key == after else None
            self._value = value
        return self._value

    def config(self):
        from jiuwenswarm.common.config import get_config

        return self.read(get_config, context=get_config)
