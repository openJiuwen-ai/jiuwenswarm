"""Native package integrity/platform checks fail closed before subprocess startup."""

import hashlib
import json
from pathlib import Path
import runpy
import struct
import sys
from types import ModuleType
from unittest.mock import Mock

import pytest

from jiuwenswarm.server.runtime import runtime_guard_bundle as bundle


def test_checked_in_windows_guard_matches_its_manifest():
    native = Path(__file__).resolve().parents[3] / "jiuwenbox/src/jiuwenbox/native"
    dll = native / "jiuwen_runtime_guard.dll"
    assert bundle.validate_guard_bundle(dll, require_behavior=True) == dll


def test_runtime_validation_caches_success_but_rechecks_both_artifacts(tmp_path, monkeypatch):
    binary = bytearray(256)
    binary[:2], binary[128:132] = b"MZ", b"PE\0\0"
    struct.pack_into("<I", binary, 0x3C, 128)
    struct.pack_into("<H", binary, 132, 0x8664)
    dll = tmp_path / "guard.dll"
    dll.write_bytes(binary)
    manifest = bundle.guard_manifest_path(dll)
    data = {"protocol": 6, "architecture": "x64", "sha256": hashlib.sha256(binary).hexdigest()}
    manifest.write_text(json.dumps(data))
    monkeypatch.setattr(bundle, "locate_guard_dll", lambda: dll)
    monkeypatch.setattr(bundle.sys, "platform", "win32")
    validate = Mock(wraps=bundle.validate_guard_bundle)
    monkeypatch.setattr(bundle, "validate_guard_bundle", validate)
    for _ in range(10):
        assert bundle.validate_guard_platform() == dll
    validate.assert_called_once_with(dll, require_behavior=False)
    with pytest.raises(RuntimeError, match="CP5"):
        bundle.validate_guard_platform(require_behavior=True)
    # A modified manifest cannot reuse the old success.
    manifest.write_text(json.dumps({**data, "protocol": 99}))
    with pytest.raises(RuntimeError):
        bundle.validate_guard_platform()
    manifest.write_text(json.dumps(data))
    assert bundle.validate_guard_platform() == dll
    dll.write_bytes(bytes(binary) + b"modified")
    with pytest.raises(RuntimeError):
        bundle.validate_guard_platform()
    dll.write_bytes(binary)
    assert bundle.validate_guard_platform() == dll
    manifest.unlink()
    with pytest.raises(RuntimeError):
        bundle.validate_guard_platform()


@pytest.mark.parametrize("change", [
    "none", "missing_dll", "missing_manifest", "checksum", "protocol",
    "manifest_architecture", "pe_architecture", "pe_signature", "truncated", "invalid_json", "missing_cp5",
])
def test_packaging_validates_prebuilt_artifacts_before_collection(tmp_path, monkeypatch, change):
    """Run the actual spec until collection; no compiler or application imports are needed."""
    root = Path(__file__).resolve().parents[3]
    package = tmp_path / "jiuwenbox/src/jiuwenbox"
    native = package / "native"
    native.mkdir(parents=True)
    (package / "__init__.py").touch()
    validator = tmp_path / "jiuwenswarm/server/runtime/runtime_guard_bundle.py"
    validator.parent.mkdir(parents=True)
    validator.write_bytes(Path(bundle.__file__).read_bytes())

    binary = bytearray(256)
    binary[:2], binary[128:132] = b"MZ", b"PE\0\0"
    struct.pack_into("<I", binary, 0x3C, 128)
    struct.pack_into("<H", binary, 132, 0x14C if change == "pe_architecture" else 0x8664)
    if change == "pe_signature":
        binary[128:132] = b"BAD!"
    if change == "truncated":
        binary = binary[:8]
    dll = native / "jiuwen_runtime_guard.dll"
    if change != "missing_dll":
        dll.write_bytes(binary)
    manifest = {
        "protocol": 4 if change == "protocol" else 6,
        "behavior_events": 0 if change == "missing_cp5" else 1,
        "architecture": "arm64" if change == "manifest_architecture" else "x64",
        "sha256": "wrong" if change == "checksum" else hashlib.sha256(binary).hexdigest(),
    }
    manifest_path = bundle.guard_manifest_path(dll)
    if change != "missing_manifest":
        manifest_path.write_text("{" if change == "invalid_json" else json.dumps(manifest), encoding="utf-8-sig")
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in native.iterdir()}

    class CollectionReached(BaseException):
        """Stop before PyInstaller's expensive dependency collection."""

    def collect(*_args, **_kwargs):
        raise CollectionReached

    hooks = ModuleType("PyInstaller.utils.hooks")
    for name in ("collect_all", "collect_data_files", "collect_submodules", "copy_metadata"):
        setattr(hooks, name, collect)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "path", sys.path[:])
    monkeypatch.setenv("PATH", "")  # Neither MSVC nor Zig is available to packaging.
    expected = CollectionReached if change == "none" else SystemExit
    with pytest.raises(expected) as error:
        runpy.run_path(str(root / "scripts/jiuwenswarm.spec"), init_globals={
            "SPECPATH": str(tmp_path / "scripts"),
        })
    if change != "none":
        assert "Invalid prebuilt DLL Guard bundle" in str(error.value)
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in native.iterdir()} == before


def test_collection_injection_exclusions_match_soft_delete(tmp_path):
    from jiuwenswarm.server.runtime.win_guard import skip_behavior_injection

    assert skip_behavior_injection(tmp_path / "explorer.exe")
    assert skip_behavior_injection(tmp_path / "conhost.exe")
    assert not skip_behavior_injection(tmp_path / "python.exe")
    (tmp_path / "msys-2.0.dll").touch()
    assert skip_behavior_injection(tmp_path / "bash.exe")
    assert not skip_behavior_injection(tmp_path / "rm.exe")
    (tmp_path / "libwinpthread-1.dll").touch()
    assert skip_behavior_injection(tmp_path / "git.exe")


@pytest.mark.parametrize("change", ["none", "checksum", "architecture", "protocol", "legacy_protocol", "missing", "platform"])
def test_bundle_validation(tmp_path, monkeypatch, change):
    binary = bytearray(256)
    binary[:2], binary[128:132] = b"MZ", b"PE\0\0"
    struct.pack_into("<I", binary, 0x3C, 128)
    struct.pack_into("<H", binary, 132, 0x8664 if change != "architecture" else 0x14C)
    path = tmp_path / "jiuwen_runtime_guard.dll"
    path.write_bytes(binary)
    manifest = {"protocol": 4 if change == "protocol" else 5 if change == "legacy_protocol" else 6,
                "architecture": "x64",
                "sha256": hashlib.sha256(binary).hexdigest() if change != "checksum" else "wrong"}
    if change != "missing":
        bundle.guard_manifest_path(path).write_text(json.dumps(manifest))
    monkeypatch.setattr(bundle, "locate_guard_dll", lambda: path)
    monkeypatch.setattr(bundle.sys, "platform", "linux" if change == "platform" else "win32")
    if change == "none":
        assert bundle.validate_guard_platform() == path
    else:
        with pytest.raises(RuntimeError):
            bundle.validate_guard_platform()


@pytest.mark.parametrize("layout", ["source", "frozen", "legacy", "missing"])
def test_guard_uses_softdelete_native_layout(tmp_path, monkeypatch, layout):
    import jiuwenbox

    package = tmp_path / "package" / "jiuwenbox"
    monkeypatch.setattr(jiuwenbox, "__file__", str(package / "__init__.py"))
    source = package / "native" / "jiuwen_runtime_guard.dll"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"source")
    if layout == "source":
        monkeypatch.delattr(bundle.sys, "_MEIPASS", raising=False)
        expected = source
    else:
        frozen = tmp_path / "frozen"
        monkeypatch.setattr(bundle.sys, "_MEIPASS", str(frozen), raising=False)
        container = "jiuwenbox_legacy_overlay" if layout == "legacy" else "jiuwenbox_native"
        expected = frozen / container / "native" / "jiuwen_runtime_guard.dll"
        if layout != "missing":
            expected.parent.mkdir(parents=True)
            expected.write_bytes(b"frozen")
    assert bundle.locate_guard_dll() == expected
    assert bundle.guard_manifest_path(expected).name == "jiuwen_runtime_guard.manifest.json"
    # A frozen install never silently loads a developer checkout's DLL.
    if layout == "missing":
        assert not bundle.locate_guard_dll().exists()


def test_repository_namespace_uses_existing_src_layout(tmp_path, monkeypatch):
    import jiuwenbox

    source = tmp_path / "jiuwenbox" / "src" / "jiuwenbox"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.delattr(bundle.sys, "_MEIPASS", raising=False)
    monkeypatch.setattr(jiuwenbox, "__file__", None)
    monkeypatch.setattr(jiuwenbox, "__path__", [str(source.parents[1])])
    assert bundle.locate_guard_dll() == source / "native" / "jiuwen_runtime_guard.dll"
