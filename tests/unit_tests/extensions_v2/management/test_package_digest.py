# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Installing unchanged bytes again is not a content conflict (#8446)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from jiuwenswarm.extensions_v2.management.package_digest import (
    SymlinkInPackage,
    digest_of,
    normalized_manifest_bytes,
)

MANIFEST = {"id": "demo.plugin", "version": "0.1.0", "kind": "plugin"}


def _package(root: Path, *, manifest: dict | None = None, source: str = "VALUE = 1\n") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.json").write_text(json.dumps(manifest or MANIFEST, indent=2), encoding="utf-8")
    (root / "extension.py").write_text(source, encoding="utf-8")
    return root


def _legacy_digest(root: Path) -> str:
    """The pre-#8446 fingerprint: raw manifest bytes, formatting included."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path.name != "manifest.json" and path.suffix != ".py":
            continue
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\x00")
        digest.update(path.read_bytes())
        digest.update(b"\x00")
    return digest.hexdigest()


def test_installed_copy_with_the_loading_flag_hashes_like_its_source(tmp_path: Path) -> None:
    source = _package(tmp_path / "source")
    installed = _package(tmp_path / "installed", manifest={**MANIFEST, "enable": False})

    assert digest_of(installed) == digest_of(source)
    # The old comparison is what rejected the reinstall: keep the regression visible.
    assert _legacy_digest(installed) != _legacy_digest(source)


def test_real_content_changes_still_differ(tmp_path: Path) -> None:
    source = _package(tmp_path / "source")
    baseline = digest_of(source)

    changed_code = _package(tmp_path / "code", source="VALUE = 2\n")
    changed_manifest = _package(tmp_path / "manifest", manifest={**MANIFEST, "version": "0.1.1"})

    assert digest_of(changed_code) != baseline
    assert digest_of(changed_manifest) != baseline


def test_non_content_files_and_formatting_are_ignored(tmp_path: Path) -> None:
    source = _package(tmp_path / "source")
    reformatted = tmp_path / "reformatted"
    reformatted.mkdir()
    (reformatted / "manifest.json").write_text(json.dumps(MANIFEST, separators=(",", ":")), encoding="utf-8")
    (reformatted / "extension.py").write_text("VALUE = 1\n", encoding="utf-8")
    (reformatted / "README.md").write_text("documentation is not package content", encoding="utf-8")

    assert digest_of(reformatted) == digest_of(source)


def test_normalizer_drops_only_installer_owned_keys() -> None:
    raw = b'{"id": "x", "enable": false, "version": "1.0.0"}'

    assert json.loads(normalized_manifest_bytes(raw)) == {"id": "x", "version": "1.0.0"}


def test_unparseable_manifest_is_hashed_verbatim() -> None:
    """The install path raises its own manifest error; hashing must not mask it."""
    assert normalized_manifest_bytes(b"not json") == b"not json"


def test_symlink_in_a_package_is_rejected(tmp_path: Path) -> None:
    package = _package(tmp_path / "package")
    link = package / "linked.py"
    try:
        link.symlink_to(package / "extension.py")
    except OSError:
        pytest.skip("symlinks are not permitted on this platform")

    with pytest.raises(SymlinkInPackage) as error:
        digest_of(package)

    assert Path(error.value.path).name == "linked.py"