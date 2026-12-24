# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Behavior tests for PTC artifact generation, release verification and preseed."""

import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from packaging.tags import Tag

from scripts import ptc_v8_release as release


def _write_wheel(directory: Path, platform: str, *, metadata_version: str = "0.1.0") -> Path:
    filename = f"jiuwenswarm_ptc_v8-0.1.0-cp311-abi3-{platform}.whl"
    wheel = directory / filename
    with ZipFile(wheel, "w") as archive:
        archive.writestr(
            "jiuwenswarm_ptc_v8-0.1.0.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: jiuwenswarm-ptc-v8\nVersion: {metadata_version}\n",
        )
        archive.writestr(
            "jiuwenswarm_ptc_v8-0.1.0.dist-info/WHEEL",
            f"Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: cp311-abi3-{platform}\n",
        )
        archive.writestr("jiuwenswarm_ptc_v8/__init__.py", "")
    return wheel


def _write_manifest(directory: Path) -> Path:
    path = directory / "manifest.json"
    data = release.generate_manifest(directory, "0.1.0", ["https://example.com/ptc-v8/0.1.0"])
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_manifest_uses_the_exact_native_wheel_artifact_identity(tmp_path):
    windows = _write_wheel(tmp_path, "win_amd64")
    linux = _write_wheel(tmp_path, "manylinux_2_28_x86_64")
    data = release.generate_manifest(tmp_path, "0.1.0", [
        "https://obs.example.com/ptc-v8/0.1.0/",
        "https://mirror.example.com/ptc/v8/0.1.0",
    ])
    artifacts = {entry["filename"]: entry for entry in data["artifacts"]}
    assert data["schema_version"] == 1
    assert data["native_version"] == "0.1.0"
    assert set(artifacts) == {windows.name, linux.name}
    for wheel in [windows, linux]:
        entry = artifacts[wheel.name]
        assert entry["size"] == wheel.stat().st_size
        assert entry["sha256"] == hashlib.sha256(wheel.read_bytes()).hexdigest()
        assert entry["urls"] == [
            f"https://obs.example.com/ptc-v8/0.1.0/{wheel.name}",
            f"https://mirror.example.com/ptc/v8/0.1.0/{wheel.name}",
        ]


def test_manifest_rejects_incorrect_wheel_metadata(tmp_path):
    _write_wheel(tmp_path, "win_amd64", metadata_version="9.0.0")
    with pytest.raises(ValueError, match="metadata"):
        release.generate_manifest(tmp_path, "0.1.0", ["https://example.com/ptc-v8/0.1.0"])


@pytest.mark.parametrize("url", [
    "http://example.com/v8",
    "https://user@example.com/v8",
    "https://example.com/v8?credential=secret",
])
def test_manifest_rejects_unsafe_download_base(tmp_path, url):
    _write_wheel(tmp_path, "win_amd64")
    with pytest.raises(ValueError, match="HTTPS"):
        release.generate_manifest(tmp_path, "0.1.0", [url])


def test_stage_manifest_copies_validated_release_data_and_removes_stale_build_copy(tmp_path, monkeypatch):
    _write_wheel(tmp_path, "win_amd64")
    manifest = _write_manifest(tmp_path)
    destination = tmp_path / "build_lib" / "resources" / "ptc-v8-manifest.json"
    monkeypatch.setenv(release.MANIFEST_ENV, str(manifest))
    release.stage_manifest(destination)
    assert json.loads(destination.read_text(encoding="utf-8")) == json.loads(
        manifest.read_text(encoding="utf-8")
    )

    monkeypatch.delenv(release.MANIFEST_ENV)
    release.stage_manifest(destination)
    assert manifest.exists()
    assert not destination.exists()


def test_stage_manifest_rejects_invalid_release_manifest(tmp_path, monkeypatch):
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"schema_version": 99}', encoding="utf-8")
    monkeypatch.setenv(release.MANIFEST_ENV, str(manifest))
    destination = tmp_path / "build_lib" / "resources" / "ptc-v8-manifest.json"
    with pytest.raises(ValueError, match="schema"):
        release.stage_manifest(destination)
    assert not destination.exists()


def test_preseed_installs_only_the_best_compatible_wheel(tmp_path, monkeypatch):
    windows = _write_wheel(tmp_path, "win_amd64")
    _write_wheel(tmp_path, "manylinux_2_28_x86_64")
    manifest = _write_manifest(tmp_path)
    monkeypatch.setattr(release, "sys_tags", lambda: iter([Tag("cp311", "abi3", "win_amd64")]))

    destination = release.preseed(manifest, tmp_path, tmp_path / "system-root")

    assert destination == tmp_path / "system-root" / "cache" / "ptc-v8" / "wheels" / windows.name
    assert destination.read_bytes() == windows.read_bytes()
    assert list(destination.parent.iterdir()) == [destination]

    # A corrupt later copy must never replace a previously verified preseed.
    original = destination.read_bytes()
    windows.write_bytes(b"bad wheel")
    with pytest.raises(ValueError, match="identity"):
        release.preseed(manifest, tmp_path, tmp_path / "system-root")
    assert destination.read_bytes() == original


def test_verify_remote_requests_all_declared_mirrors_and_rejects_corruption(tmp_path, monkeypatch):
    wheel = _write_wheel(tmp_path, "win_amd64")
    data = release.generate_manifest(tmp_path, "0.1.0", [
        "https://obs.example.com/ptc-v8/0.1.0", "https://mirror.example.com/0.1.0",
    ])
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    requested = []

    class FakeOpener:
        def open(self, request, timeout):
            requested.append(request.full_url)
            return io.BytesIO(wheel.read_bytes())

    monkeypatch.setattr(release.urllib.request, "build_opener", lambda handler: FakeOpener())
    release.verify_remote(manifest)
    assert requested == data["artifacts"][0]["urls"]

    wheel.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="identity mismatch"):
        release.verify_remote(manifest)


def _capture_build(monkeypatch, platform):
    commands = []

    def build(command, *, cwd, env, check):
        commands.append((command, env))
        _write_wheel(Path(command[command.index("--out") + 1]), platform)

    monkeypatch.setattr(release, "platform_tags", lambda: iter(["macosx_11_0_arm64"]))
    monkeypatch.setattr(release.subprocess, "run", build)
    return commands


@pytest.mark.parametrize("target", [None, "macos-arm64"])
def test_native_build_smokes_staged_wheel_before_delivery(tmp_path, monkeypatch, target):
    commands = _capture_build(monkeypatch, "macosx_11_0_arm64")
    tested = []

    def smoke(wheel, python):
        assert wheel.is_file()
        assert not (tmp_path / wheel.name).exists()
        tested.append((wheel.name, python))

    monkeypatch.setattr(release, "_smoke_test", smoke)
    result = release.build_native(tmp_path, "3.11", None, target)
    assert tested == [(result.name, "3.11")]
    command, _ = commands[0]
    assert ("--target" in command) == bool(target)
    assert "--zig" not in command


@pytest.mark.parametrize(("target", "arch"), [("linux-arm64", "aarch64"), ("linux-x64", "x86_64")])
def test_cross_build_linux_uses_zig_without_host_install(tmp_path, monkeypatch, target, arch):
    commands = _capture_build(monkeypatch, f"manylinux_2_28_{arch}")
    wheel = release.build_native(tmp_path, "3.11", "manylinux_2_28", target)
    assert wheel.is_file()
    command, _ = commands[0]
    assert command[command.index("--target") + 1] == f"{arch}-unknown-linux-gnu"
    assert "--zig" in command
    assert command[command.index("--compatibility") + 1] == "manylinux_2_28"


def test_windows_cross_build_requires_python_import_library(tmp_path, monkeypatch):
    commands = _capture_build(monkeypatch, "win_amd64")
    monkeypatch.setenv("PYO3_CROSS_LIB_DIR", str(tmp_path))
    with pytest.raises(ValueError, match="python3.lib"):
        release.build_native(tmp_path, "3.11", None, "windows-x64")
    assert not commands

    (tmp_path / "python3.lib").touch()
    release.build_native(tmp_path, "3.11", None, "windows-x64")
    command, env = commands[0]
    assert "x86_64-pc-windows-msvc" in command
    assert env["XWIN_ARCH"] == "x86_64"
    assert env["PYO3_CROSS_PYTHON_VERSION"] == "3.11"


def test_cross_build_rejects_wrong_architecture_before_delivery(tmp_path, monkeypatch):
    _capture_build(monkeypatch, "manylinux_2_28_x86_64")
    with pytest.raises(ValueError, match="Unexpected wheel platform"):
        release.build_native(tmp_path, "3.11", None, "linux-arm64")
    assert not list(tmp_path.iterdir())
