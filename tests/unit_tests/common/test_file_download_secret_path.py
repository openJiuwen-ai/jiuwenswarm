# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests locking the download-secret path resolution matrix.

Fixes #7732: the secret file must follow the standard config-dir resolution
(``JIUWENSWARM_DATA_DIR`` isolation, default home instance, package-internal
fallback forced back to the writable data root) and must never read the
deprecated ``JIUWENSWARM_WORKSPACE`` variable. The vite dev-proxy candidate
ordering contract (legacy lookup strictly last) is locked by a source test so
the proxy cannot shadow the standard path for deployments that still carry an
old workspace secret.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from jiuwenswarm.common import file_download_token as fdt
from jiuwenswarm.common import paths as paths_module

_REPO_ROOT = Path(__file__).resolve().parents[3]
_VITE_CONFIG = _REPO_ROOT / "jiuwenswarm" / "channels" / "web" / "frontend" / "vite.config.ts"


@pytest.fixture()
def reset_path_caches(monkeypatch):
    """Clear every paths.py cache so env changes take effect per test."""

    def reset(data_root: Path | None) -> None:
        monkeypatch.setattr(paths_module, "_user_home", None)
        monkeypatch.setattr(paths_module, "_workspace_base_dir", None)
        monkeypatch.setattr(paths_module, "_initialized", False)
        monkeypatch.setattr(paths_module, "_config_dir", None)
        monkeypatch.setattr(paths_module, "_workspace_dir", None)
        monkeypatch.setattr(paths_module, "_root_dir", None)
        if data_root is None:
            monkeypatch.delenv("JIUWENSWARM_DATA_DIR", raising=False)
        else:
            monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(data_root))

    return reset


def test_data_dir_isolated_instance_uses_data_config(tmp_path, monkeypatch, reset_path_caches):
    data = tmp_path / "data"
    (data / "config").mkdir(parents=True)
    reset_path_caches(data)

    assert fdt._get_secret_file_path() == data / "config" / fdt._SECRET_FILE_NAME


def test_default_home_instance_uses_home_config(monkeypatch, reset_path_caches):
    reset_path_caches(None)
    home = Path(os.environ.get("JIUWENSWARM_HOME") or Path.home())

    assert fdt._get_secret_file_path() == home / ".jiuwenswarm" / "config" / fdt._SECRET_FILE_NAME


def test_uninitialized_data_root_forces_data_config(tmp_path, monkeypatch, reset_path_caches):
    """Package-internal fallback (no data config yet) must not leak the secret there."""
    data = tmp_path / "data"
    reset_path_caches(data)

    fallback_config = paths_module.get_config_dir()
    assert fallback_config != data / "config"  # package fallback is active
    assert fdt._get_secret_file_path() == data / "config" / fdt._SECRET_FILE_NAME


def test_deprecated_workspace_env_is_ignored(tmp_path, monkeypatch, reset_path_caches):
    data = tmp_path / "data"
    (data / "config").mkdir(parents=True)
    reset_path_caches(data)
    monkeypatch.setenv("JIUWENSWARM_WORKSPACE", str(tmp_path / "legacy"))

    assert fdt._get_secret_file_path() == data / "config" / fdt._SECRET_FILE_NAME
    assert fdt._SECRET_FILE_NAME not in str(tmp_path / "legacy")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file mode")
def test_created_secret_lands_in_data_root_with_0600(tmp_path, monkeypatch, reset_path_caches):
    data = tmp_path / "data"
    reset_path_caches(data)
    monkeypatch.delenv(fdt._SECRET_ENV_KEY, raising=False)

    secret = fdt._load_or_create_secret()

    secret_file = data / "config" / fdt._SECRET_FILE_NAME
    assert secret_file.is_file()
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600
    assert secret == secret_file.read_text(encoding="utf-8").strip()
    assert len(secret) >= 32


def test_vite_proxy_candidates_keep_legacy_lookup_last():
    """The dev proxy must try the standard paths before the legacy workspace."""
    source = _VITE_CONFIG.read_text(encoding="utf-8")
    start = source.index("function resolveFileDownloadSecret")
    end = source.index("for (const secretPath of candidates)", start)
    block = source[start:end]

    data_line = block.index("path.join(dataDir")
    home_line = block.index("path.join(home,")
    legacy_line = block.index("path.join(legacyWorkspace")
    assert data_line < home_line < legacy_line
