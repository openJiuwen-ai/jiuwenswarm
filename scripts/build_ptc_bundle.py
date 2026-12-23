# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Cross-build four PTC wheels on Apple Silicon and bundle a supplied WorkSwarm wheel."""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import tomllib
from datetime import date
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "packages" / "ptc-v8-native"
TARGETS = {
    "aarch64-apple-darwin": "macosx_11_0_arm64",
    "aarch64-unknown-linux-gnu": "manylinux_2_28_aarch64",
    "x86_64-unknown-linux-gnu": "manylinux_2_28_x86_64",
    "x86_64-pc-windows-msvc": "win_amd64",
}


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_wheel(path: Path, name: str, tag: str) -> str:
    with ZipFile(path) as wheel:
        (metadata,) = [
            entry for entry in wheel.namelist() if entry.endswith(".dist-info/METADATA")
        ]
        fields = BytesParser().parsebytes(wheel.read(metadata))
        version = fields["Version"]
        expected = f"{name.replace('-', '_')}-{version}-{tag}.whl"
        tags = BytesParser().parsebytes(
            wheel.read(metadata.removesuffix("METADATA") + "WHEEL")
        )
        if (
            fields["Name"] != name
            or path.name != expected
            or tag not in tags.get_all("Tag", [])
        ):
            raise ValueError(
                f"Expected {expected} with matching metadata, got {path.name}"
            )
        if wheel.testzip() is not None:
            raise ValueError(f"Corrupt wheel: {path}")
        return version


def build_native(target: str, stage: Path, python_lib: Path) -> Path:
    env = dict(os.environ, PYO3_PYTHON=sys.executable)
    flags = []
    if "linux" in target:
        flags = ["--zig", "--compatibility", "manylinux_2_28"]
    elif "windows" in target:
        env.update(
            XWIN_ARCH="x86_64",
            PYO3_CROSS_LIB_DIR=str(python_lib),
            PYO3_CROSS_PYTHON_VERSION="3.11",
        )
        # Rust's lld-link shim already selects the COFF driver. Invoke rust-lld
        # directly so rustc's explicit "-flavor link" is applied only once.
        sysroot = subprocess.check_output(
            ["rustc", "--print", "sysroot"], text=True
        ).strip()
        linker = Path(sysroot) / "lib/rustlib/aarch64-apple-darwin/bin/rust-lld"
        wrapper = stage / "lld-link"
        wrapper.write_text(
            '#!/bin/sh\nif [ "$1" = "-flavor" ] && [ "$2" = "link" ]; then shift 2; fi\n'
            'exec "$PTC_RUST_LLD" -flavor link "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o700)
        env.update(PTC_RUST_LLD=str(linker), PATH=f"{stage}{os.pathsep}{env['PATH']}")
    else:
        env["MACOSX_DEPLOYMENT_TARGET"] = "11.0"
    dest = stage / target
    subprocess.run(
        [
            "maturin",
            "build",
            "--release",
            "--locked",
            "--manifest-path",
            str(NATIVE / "Cargo.toml"),
            "--target",
            target,
            "--out",
            str(dest),
            *flags,
        ],
        env=env,
        check=True,
    )
    (wheel,) = dest.glob("*.whl")
    return wheel


def bundle(main: Path, python_lib: Path, output: Path, stage: Path) -> None:
    version = check_wheel(main, "workswarm", "py3-none-any")
    native_version = tomllib.loads(
        (NATIVE / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]["version"]
    files = [main]
    for target, platform_tag in TARGETS.items():
        wheel = build_native(target, stage, python_lib)
        if (
            check_wheel(wheel, "jiuwenswarm-ptc-v8", f"cp311-abi3-{platform_tag}")
            != native_version
        ):
            raise ValueError(f"Unexpected PTC version in {wheel}")
        files.append(wheel)
    hashes = {wheel.name: digest(wheel) for wheel in files}
    info = {
        "version": version,
        "ptc_version": native_version,
        "ptc_platforms": list(TARGETS.values()),
        "wheel_sha256": hashes[main.name],
        "sha256": hashes,
    }
    with ZipFile(main) as wheel:
        identity = "jiuwenswarm/_worker_build_identity.json"
        if identity in wheel.namelist():
            info["swarm_commit"] = json.loads(wheel.read(identity))["source_commit"]
    readme = (
        "Use a fresh CPython 3.11 environment with network access and Git.\n"
        f"python -m pip install ./{main.name}\n"
        f"python -m pip install --no-index --find-links=. jiuwenswarm-ptc-v8=={native_version}\n"
        "python -m pip check\n"
        "Run jiuwenswarm-init for first use, then jiuwenswarm-start after setting the environment.\n"
        "Set JIUWENSWARM_PTC_ENABLED=true before starting WorkSwarm.\n"
        "Linux requires glibc 2.28 or newer. Install only the matching native wheel.\n"
    )
    prefix = date.today().strftime("%Y%m%d/")
    archive = stage / "bundle.zip"
    with ZipFile(archive, "w") as package:
        for wheel in files:
            package.write(wheel, prefix + wheel.name)
        package.writestr(prefix + "README.txt", readme)
        package.writestr(prefix + "build-info.json", json.dumps(info, indent=2) + "\n")
        package.writestr(
            prefix + "SHA256SUMS", "".join(f"{h}  {n}\n" for n, h in hashes.items())
        )
    with ZipFile(archive) as package:
        for name, expected in hashes.items():
            with package.open(prefix + name) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise ValueError(f"Checksum mismatch for {name}")
    archive.replace(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument(
        "--python-lib",
        type=Path,
        required=True,
        help="Directory containing Windows x64 python3.lib",
    )
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "whl-bundle.zip")
    args = parser.parse_args()
    if sys.platform != "darwin" or platform.machine() != "arm64":
        parser.error("Run this cross-build on an Apple Silicon Mac")
    if not (args.python_lib / "python3.lib").is_file():
        parser.error("Missing Windows x64 python3.lib")
    if args.output.suffix != ".zip":
        parser.error("Output must be a .zip file")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        bundle(args.wheel, args.python_lib.resolve(), args.output, Path(tmp).resolve())
    print(args.output)


if __name__ == "__main__":
    main()
