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
