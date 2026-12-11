"""Resolve the independent DLL from installed package resources."""

from pathlib import Path
from functools import lru_cache
import hashlib
import json
import struct
import sys


def locate_guard_dll() -> Path:
    """Use the native resource directory shared with the independent soft-delete DLL."""
    name = "jiuwen_runtime_guard.dll"
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        root = Path(meipass)
        candidates = [root / "jiuwenbox_native" / "native" / name,
                      root / "jiuwenbox_legacy_overlay" / "native" / name]
        return next((path for path in candidates if path.is_file()), candidates[0])
    import jiuwenbox

    package_file = getattr(jiuwenbox, "__file__", None)
    if package_file:
        return Path(package_file).resolve().parent / "native" / name
    # Running from the repository root can expose the outer src-layout folder
    # as a namespace package before the host inserts jiuwenbox/src on sys.path.
    for location in getattr(jiuwenbox, "__path__", ()):
        source = Path(location) / "src" / "jiuwenbox"
        if (source / "__init__.py").is_file():
            return source / "native" / name
    raise RuntimeError("Cannot locate the shared jiuwenbox native resource directory")


def guard_manifest_path(dll: Path) -> Path:
    """Keep the integrity manifest specific to this DLL in the shared native directory."""
    return dll.with_suffix(".manifest.json")


def validate_guard_platform(*, require_behavior=False) -> Path:
    if sys.platform != "win32" or struct.calcsize("P") != 8:
        raise RuntimeError("sandbox.startup_mode=dll requires Windows x64")
    path = locate_guard_dll()
    return _validate_guard_cached(path, _bundle_identity(path), require_behavior)


def _bundle_identity(path: Path):
    try:
        return tuple((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                     for info in (path.stat(), guard_manifest_path(path).stat()))
    except OSError as exc:
        raise RuntimeError(f"DLL Guard bundle is missing or unreadable: {path}") from exc


@lru_cache(maxsize=16)
def _validate_guard_cached(path: Path, identity, require_behavior=False) -> Path:
    validate_guard_bundle(path, require_behavior=require_behavior)
    if identity != _bundle_identity(path):
        raise RuntimeError("DLL Guard bundle changed during validation")
    return path


def validate_guard_bundle(path: Path, *, require_behavior=False) -> Path:
    """Validate an explicit prebuilt artifact without importing the host or loading the DLL.

    Packaging and runtime share the protocol, architecture and checksum checks.
    This function never compiles the DLL or rewrites its manifest.
    """
    if not path.is_file():
        raise RuntimeError(f"DLL Guard is not installed: {path}")
    try:
        manifest = json.loads(guard_manifest_path(path).read_text(encoding="utf-8-sig"))
        binary = path.read_bytes()
        pe = struct.unpack_from("<I", binary, 0x3C)[0]
        valid = (manifest.get("protocol") == 5 and manifest.get("architecture") == "x64"
                 and manifest.get("sha256") == hashlib.sha256(binary).hexdigest()
                 and binary[:2] == b"MZ" and binary[pe:pe + 4] == b"PE\0\0"
                 and struct.unpack_from("<H", binary, pe + 4)[0] == 0x8664)
    except (OSError, ValueError, TypeError, AttributeError, struct.error) as exc:
        raise RuntimeError("DLL Guard bundle is incomplete or invalid") from exc
    if not valid:
        raise RuntimeError("DLL Guard bundle protocol, architecture or checksum mismatch")
    if require_behavior and manifest.get("behavior_events") != 1:
        raise RuntimeError("DLL Guard bundle does not support CP5 behavior events")
    return path
