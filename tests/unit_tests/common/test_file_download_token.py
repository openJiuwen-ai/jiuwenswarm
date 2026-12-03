# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for the cross-process download-secret creation race (#7733).

Locks in the semantics fixed by ``_load_or_create_secret``: concurrent first
boot across AgentServer/Gateway/app_web must converge on ONE persisted secret
(portalocker serialises read-check-write, lock-failure falls back to a
lock-free re-read of the shared secret), stale ``*.tmp`` siblings are cleaned
under the lock, and the secret is private (0600) from birth.
"""

import os
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

import jiuwenswarm.common.file_download_token as fdt


@pytest.fixture()
def secret_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate the secret file under tmp_path (both config-dir styles)."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    secret_file = config_dir / fdt._SECRET_FILE_NAME
    monkeypatch.setattr(fdt, "_get_secret_file_path", lambda: secret_file)
    return secret_file


def test_concurrent_first_boot_converges_on_one_secret(secret_env: Path) -> None:
    """8 threads racing _load_or_create_secret must all read the same key."""
    n = 8
    barrier = threading.Barrier(n)
    results: list[str] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=30)
            results.append(fdt._load_or_create_secret())
        except BaseException as exc:  # pragma: no cover - diagnostics only
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert not errors, errors
    assert len(results) == n
    assert len(set(results)) == 1, f"diverged: {set(results)}"
    assert secret_env.read_text(encoding="utf-8").strip() == results[0]
    assert not list(secret_env.parent.glob("*.tmp")), "tmp leaked"


def test_lock_failure_falls_back_to_disk_secret(secret_env: Path) -> None:
    """When the portalocker lock cannot be acquired, the disk secret wins."""
    secret_env.write_text("preexisting-shared-secret-value-0123456789abcdef", encoding="utf-8")

    class Boom:
        def __init__(self, *args, **kwargs) -> None:
            raise OSError("lock unavailable")

    with patch.object(fdt.portalocker, "Lock", Boom):
        assert fdt._load_or_create_secret() == "preexisting-shared-secret-value-0123456789abcdef"
    # The failing writer must not have replaced the shared secret.
    assert secret_env.read_text(encoding="utf-8") == "preexisting-shared-secret-value-0123456789abcdef"


def test_lock_failure_without_disk_secret_degrades_to_memory_secret(secret_env: Path) -> None:
    """No lock and no disk secret: each caller degrades to its own in-memory
    secret instead of crashing (availability-first fallback)."""
    class Boom:
        def __init__(self, *args, **kwargs) -> None:
            raise OSError("lock unavailable")

    with patch.object(fdt.portalocker, "Lock", Boom):
        first = fdt._load_or_create_secret()
        second = fdt._load_or_create_secret()
    assert len(first) >= 32 and len(second) >= 32
    assert not secret_env.exists()


def test_stale_tmp_siblings_cleaned_under_lock(secret_env: Path) -> None:
    """A >1h-old leftover .tmp (writer killed before replace) is removed."""
    stale = secret_env.parent / (secret_env.name + ".999999.tmp")
    stale.write_text("plaintext-leftover", encoding="utf-8")
    old = time.time() - 7200
    os.utime(stale, (old, old))

    # Force the regeneration path (cleanup runs only when creating).
    secret_env.unlink(missing_ok=True)
    fdt._load_or_create_secret()
    assert not stale.exists()


def test_inflight_tmp_survives_cleanup(secret_env: Path) -> None:
    """A freshly-written .tmp (a concurrent writer mid-replace) is kept."""
    fresh = secret_env.parent / (secret_env.name + ".888888.tmp")
    fresh.write_text("in-flight", encoding="utf-8")

    secret_env.unlink(missing_ok=True)
    fdt._load_or_create_secret()
    assert fresh.exists()
    fresh.unlink()


def test_secret_file_private_from_birth(secret_env: Path) -> None:
    """On POSIX the persisted secret is 0600 (Windows ACLs differ)."""
    secret = fdt._load_or_create_secret()
    assert secret == secret_env.read_text(encoding="utf-8").strip()
    if os.name == "posix":
        assert secret_env.stat().st_mode & 0o777 == 0o600
