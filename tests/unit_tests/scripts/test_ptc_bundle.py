"""Cross-platform PTC wheel bundle regression tests."""

import hashlib
import json
from zipfile import ZipFile

import pytest

from scripts import build_ptc_bundle as builder


def make_wheel(directory, name, version, tag):
    stem = f"{name.replace('-', '_')}-{version}"
    path = directory / f"{stem}-{tag}.whl"
    with ZipFile(path, "w") as wheel:
        wheel.writestr(
            f"{stem}.dist-info/METADATA", f"Name: {name}\nVersion: {version}\n"
        )
        wheel.writestr(f"{stem}.dist-info/WHEEL", f"Tag: {tag}\n")
    return path


def test_bundle_contains_only_matching_wheels_and_checksums(tmp_path, monkeypatch):
    main = make_wheel(tmp_path, "workswarm", "1.2.3", "py3-none-any")
    output = tmp_path / "dist.zip"
    version = builder.tomllib.loads((builder.NATIVE / "pyproject.toml").read_text())[
        "project"
    ]["version"]

    def build(target, stage, python_lib):
        return make_wheel(
            stage,
            "jiuwenswarm-ptc-v8",
            version,
            "cp311-abi3-" + builder.TARGETS[target],
        )

    monkeypatch.setattr(builder, "build_native", build)
    builder.bundle(main, tmp_path, output, tmp_path)
    with ZipFile(output) as package:
        prefix = package.namelist()[0].split("/")[0] + "/"
        info = json.loads(package.read(prefix + "build-info.json"))
        assert info["version"] == "1.2.3"
        assert len(info["sha256"]) == 5
        for name, checksum in info["sha256"].items():
            assert hashlib.sha256(package.read(prefix + name)).hexdigest() == checksum


def test_wrong_architecture_preserves_previous_bundle(tmp_path, monkeypatch):
    main = make_wheel(tmp_path, "workswarm", "1.2.3", "py3-none-any")
    output = tmp_path / "dist.zip"
    output.write_bytes(b"previous")
    wrong = make_wheel(tmp_path, "jiuwenswarm-ptc-v8", "0.1.0", "cp311-abi3-win_amd64")
    monkeypatch.setattr(builder, "build_native", lambda *args: wrong)
    with pytest.raises(ValueError, match="macosx_11_0_arm64"):
        builder.bundle(main, tmp_path, output, tmp_path)
    assert output.read_bytes() == b"previous"


@pytest.mark.parametrize("include_mac", [False, True])
def test_windows_builds_three_targets_and_can_reuse_mac(tmp_path, monkeypatch, include_mac, capsys):
    main = make_wheel(tmp_path, "workswarm", "1.2.3", "py3-none-any")
    output = tmp_path / "windows.zip"
    version = builder.tomllib.loads((builder.NATIVE / "pyproject.toml").read_text())[
        "project"
    ]["version"]
    args = ["build_ptc_bundle.py", str(main), "--output", str(output)]
    expected = {
        "x86_64-pc-windows-msvc": "win_amd64",
        "x86_64-unknown-linux-gnu": "manylinux_2_28_x86_64",
        "aarch64-unknown-linux-gnu": "manylinux_2_28_aarch64",
    }
    platforms = set(expected.values())
    if include_mac:
        mac = make_wheel(tmp_path, "jiuwenswarm-ptc-v8", version, "cp311-abi3-macosx_11_0_arm64")
        args.extend(["--macos-wheel", str(mac)])
        platforms.add("macosx_11_0_arm64")
    calls = []

    def run(command, *, env, check):
        assert command[0] == str(tmp_path / "maturin")
        target = command[command.index("--target") + 1]
        calls.append(target)
        assert check and "--locked" in command
        assert ("--zig" in command) == ("linux" in target)
        if "linux" in target:
            assert command[command.index("--compatibility") + 1] == "manylinux_2_28"
        assert "PTC_RUST_LLD" not in env and "PYO3_CROSS_LIB_DIR" not in env
        dest = tmp_path / command[command.index("--out") + 1]
        dest.mkdir()
        make_wheel(dest, "jiuwenswarm-ptc-v8", version, "cp311-abi3-" + expected[target])

    monkeypatch.setattr(builder.sys, "argv", args)
    monkeypatch.setattr(builder.sys, "platform", "win32")
    monkeypatch.setattr(builder.platform, "machine", lambda: "AMD64")
    monkeypatch.delenv("PYO3_CROSS_LIB_DIR", raising=False)
    monkeypatch.delenv("PTC_RUST_LLD", raising=False)
    monkeypatch.setattr(builder.shutil, "which", lambda name: str(tmp_path / name))
    monkeypatch.setattr(builder.subprocess, "run", run)
    builder.main()
    assert capsys.readouterr().out == f"{output}\n"
    assert sorted(calls) == sorted(expected)
    with ZipFile(output) as package:
        prefix = package.namelist()[0].split("/")[0] + "/"
        info = json.loads(package.read(prefix + "build-info.json"))
        assert set(info["ptc_platforms"]) == platforms
        assert len(info["sha256"]) == len(platforms) + 1
        if include_mac:
            assert package.read(prefix + mac.name) == mac.read_bytes()


def test_windows_rejects_mismatched_mac_version_before_build(tmp_path, monkeypatch):
    main = make_wheel(tmp_path, "workswarm", "1.2.3", "py3-none-any")
    mac = make_wheel(tmp_path, "jiuwenswarm-ptc-v8", "999.0", "cp311-abi3-macosx_11_0_arm64")
    monkeypatch.setattr(builder, "build_native", lambda *args: pytest.fail("unexpected build"))
    with pytest.raises(ValueError, match="Unexpected PTC version"):
        builder.bundle(main, None, tmp_path / "windows.zip", tmp_path, mac)
