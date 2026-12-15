# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Content fingerprints for extension packages.

The installed copy is not byte-identical to the uploaded source: ``_write_enable_flag``
rewrites ``manifest.json`` to carry the installer's loading flag. Fingerprinting that raw
manifest made a reinstall of unchanged bytes look like "different content" (#8446), so
installer-owned keys are stripped before hashing on both sides of the comparison.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

#: Manifest keys the installer writes into the installed copy; never content.
INSTALLER_OWNED_MANIFEST_KEYS = frozenset({"enable"})


class SymlinkInPackage(ValueError):
    """A package tree contains a symbolic link, which an install must never copy."""

    def __init__(self, path: Path):
        super().__init__(str(path))
        self.path = Path(path)


def normalized_manifest_bytes(raw: bytes) -> bytes:
    """Canonicalize a manifest so an installed copy hashes like its source.

    Installer-owned keys are dropped and the document is re-serialized, so neither the
    loading flag nor formatting-only differences count as content. A manifest that
    cannot be parsed is hashed verbatim: the install path rejects it later with a
    manifest error, and silently rewriting it here would hide that.
    """
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return raw
    if not isinstance(document, dict):
        return raw
    kept = {key: value for key, value in document.items() if key not in INSTALLER_OWNED_MANIFEST_KEYS}
    return json.dumps(kept, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def digest_of(root: Path) -> str:
    """Fingerprint a package's manifest and Python sources for identity checks."""
    digest = hashlib.sha256()
    root = Path(root)
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise SymlinkInPackage(path)
        if not path.is_file():
            continue
        if path.name != "manifest.json" and path.suffix != ".py":
            continue
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\x00")
        raw = path.read_bytes()
        if path.name == "manifest.json":
            raw = normalized_manifest_bytes(raw)
        digest.update(raw)
        digest.update(b"\x00")
    return digest.hexdigest()
