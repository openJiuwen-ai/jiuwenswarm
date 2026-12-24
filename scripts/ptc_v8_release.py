# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Build, describe, verify and preseed versioned PTC native wheel artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from packaging.tags import platform_tags, sys_tags
from packaging.utils import parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from jiuwenswarm.common.ptc_native_manifest import (
    Artifact, parse_manifest, select_compatible_artifact, verify_wheel_metadata,
)

MANIFEST_ENV = "JIUWENSWARM_PTC_V8_MANIFEST"
NATIVE_ROOT = ROOT / "packages" / "ptc-v8-native"
NATIVE_DIST = ROOT / "dist" / "ptc-v8-native"
BLOCK_SIZE = 1024 * 1024

TARGETS = {
    "macos-arm64": ("aarch64-apple-darwin", r"macosx_\d+_\d+_arm64"),
    "linux-arm64": ("aarch64-unknown-linux-gnu", r"(?:manylinux[\d_]+|linux)_aarch64"),
    "linux-x64": ("x86_64-unknown-linux-gnu", r"(?:manylinux[\d_]+|linux)_x86_64"),
    "windows-x64": ("x86_64-pc-windows-msvc", "win_amd64"),
}

NATIVE_SMOKE_TEST = """
import asyncio
import jiuwenswarm_ptc_v8

async def main():
    native = jiuwenswarm_ptc_v8.NativeV8Session(memory_limit_mb=64, oom_headroom_mb=8)
    try:
        async def double(args):
            return args["value"] * 2

        native.register_tool("double", double)
        loop = asyncio.get_running_loop()
        done = loop.create_future()
        native.start(loop, "return await tools.double({value: 21});", "[]", done.set_result)
        outcome = await asyncio.wait_for(done, timeout=30)
        if not outcome.ok or outcome.return_value_json != "42":
            raise RuntimeError(f"PTC native smoke test failed: {outcome.error_message}")
    finally:
        native.terminate("smoke-test-end")
        await asyncio.to_thread(native.close)

asyncio.run(main())
"""


def _read_manifest(path: Path) -> tuple[Artifact, ...]:
    return parse_manifest(json.loads(path.read_text(encoding="utf-8")))


def stage_manifest(destination: Path) -> None:
    """Stage the supplied release manifest in build_lib without modifying source."""
    source = os.environ.get(MANIFEST_ENV)
    if not source:
        destination.unlink(missing_ok=True)
        return
    data = json.loads(Path(source).read_text(encoding="utf-8"))
    parse_manifest(data)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _file_identity(path: Path) -> tuple[int, str]:
    with path.open("rb") as source:
        return path.stat().st_size, hashlib.file_digest(source, "sha256").hexdigest()


def _download_base_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("PTC artifact download base must be an HTTPS URL without credentials, query or fragment")
    return value.rstrip("/")


def _describe_wheel(wheel: Path, base_urls: list[str]) -> dict:
    size, digest = _file_identity(wheel)
    return {
        "filename": wheel.name,
        "size": size,
        "sha256": digest,
        "urls": [f"{base}/{wheel.name}" for base in base_urls],
    }


def generate_manifest(
    wheel_dir: Path, native_version: str, base_urls: list[str],
) -> dict:
    """Describe the exact, independently built native artifacts."""
    bases = [_download_base_url(url) for url in base_urls]
    artifacts = [_describe_wheel(wheel, bases) for wheel in sorted(wheel_dir.glob("*.whl"))]
    data = {"schema_version": 1, "native_version": native_version, "artifacts": artifacts}
    for artifact in parse_manifest(data):
        verify_wheel_metadata(wheel_dir / artifact.filename, artifact)
    return data


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Match the runtime: only the immutable URLs in the trusted manifest work.
        return None


def verify_remote(manifest_path: Path) -> None:
    """Check user-facing URLs after upload against the approved wheel identities."""
    opener = urllib.request.build_opener(_NoRedirectHandler())
    for artifact in _read_manifest(manifest_path):
        if not artifact.urls:
            raise ValueError(f"Missing HTTPS release URL: {artifact.filename}")
        for url in artifact.urls:
            length = 0
            digest = hashlib.sha256()
            request = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
            with opener.open(request, timeout=30) as response:
                chunk = response.read(BLOCK_SIZE)
                while chunk:
                    length += len(chunk)
                    if length > artifact.size:
                        raise ValueError(f"Remote artifact is larger than expected: {artifact.filename}")
                    digest.update(chunk)
                    chunk = response.read(BLOCK_SIZE)
            if length != artifact.size or digest.hexdigest() != artifact.sha256:
                raise ValueError(f"Remote artifact identity mismatch: {artifact.filename}")


def _verify_artifact_file(wheel: Path, artifact: Artifact) -> None:
    if _file_identity(wheel) != (artifact.size, artifact.sha256):
        raise ValueError(f"Artifact identity mismatch: {artifact.filename}")


def preseed(manifest_path: Path, wheel_dir: Path, data_root: Path) -> Path:
    """Copy the best compatible verified wheel into the machine's offline cache."""
    artifact = select_compatible_artifact(_read_manifest(manifest_path), sys_tags())
    if artifact is None:
        raise ValueError("No compatible PTC wheel for the deployment interpreter")
    source = wheel_dir / artifact.filename
    _verify_artifact_file(source, artifact)
    verify_wheel_metadata(source, artifact)
    cache = data_root / "cache" / "ptc-v8" / "wheels"
    cache.mkdir(parents=True, exist_ok=True)
    destination = cache / artifact.filename
    if destination.is_file() and _file_identity(destination) == (artifact.size, artifact.sha256):
        return destination
    with tempfile.TemporaryDirectory(dir=cache, prefix=".preseed-") as temporary:
        staged = Path(temporary) / artifact.filename
        shutil.copyfile(source, staged)
        _verify_artifact_file(staged, artifact)
        staged.replace(destination)
    return destination


def _smoke_test(wheel: Path, python: str) -> None:
    with tempfile.TemporaryDirectory() as temporary:
        environment = Path(temporary) / "venv"
        subprocess.run(["uv", "venv", "--python", python, str(environment)], check=True)
        interpreter = (
            environment / "Scripts" / "python.exe" if os.name == "nt"
            else environment / "bin" / "python"
        )
        subprocess.run([
            "uv", "pip", "install", "--python", str(interpreter), "--no-index", "--no-deps",
            str(wheel),
        ], check=True)
        subprocess.run([str(interpreter), "-I", "-c", NATIVE_SMOKE_TEST], check=True, timeout=120)


def build_native(output_dir: Path, python: str, compatibility: str | None, target: str | None = None) -> Path:
    """Build one wheel and run the isolated smoke test on native builds."""
    cross = False
    environment = os.environ.copy()
    maturin = "maturin"
    options = []
    if target:
        triple, pattern = TARGETS[target]
        cross = not any(re.fullmatch(pattern, tag) for tag in platform_tags())
        options.extend(["--target", triple])
    if cross and target in ("linux-arm64", "linux-x64"):
        maturin = "maturin[zig]"
        options.append("--zig")
        compatibility = compatibility or "manylinux_2_28"
    if cross and target == "windows-x64":
        lib_dir = environment.get("PYO3_CROSS_LIB_DIR")
        if not lib_dir or not (Path(lib_dir) / "python3.lib").is_file():
            raise ValueError("Set PYO3_CROSS_LIB_DIR to the directory containing Windows python3.lib")
        environment.update(
            XWIN_ARCH="x86_64",
            PYO3_CROSS_LIB_DIR=str(Path(lib_dir).resolve()),
            PYO3_CROSS_PYTHON_VERSION="3.11",
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    output_dir = output_dir.resolve()
    with tempfile.TemporaryDirectory(dir=output_dir, prefix=".build-") as temporary:
        staging = Path(temporary)
        command = [
            "uv", "run", "--no-project", "--python", python, "--with", f"{maturin}>=1.7,<2.0",
            "maturin", "build", "--release", "--locked",
            "--manifest-path", str(NATIVE_ROOT / "Cargo.toml"), "--out", str(staging), *options,
        ]
        if compatibility:
            command.extend(["--compatibility", compatibility])
        subprocess.run(command, cwd=ROOT, env=environment, check=True)
        wheels = list(staging.glob("*.whl"))
        if len(wheels) != 1:
            raise ValueError("Expected exactly one wheel from the current PTC build")
        wheel = wheels[0]
        data = {
            "schema_version": 1,
            "native_version": str(parse_wheel_filename(wheel.name)[1]),
            "artifacts": [_describe_wheel(wheel, [])],
        }
        artifact, = parse_manifest(data)
        verify_wheel_metadata(wheel, artifact)

        if target and any(not re.fullmatch(pattern, tag.platform) for tag in artifact.tags):
            raise ValueError(f"Unexpected wheel platform for {target}: {wheel.name}")
        if cross:
            print(f"Cross-built wheel requires a smoke test on {target}", file=sys.stderr)
        else:
            _smoke_test(wheel, python)

        destination = output_dir / wheel.name
        if destination.exists():
            if _file_identity(destination) != _file_identity(wheel):
                raise ValueError(f"An immutable PTC artifact already exists: {destination.name}")
        else:
            wheel.replace(destination)
        return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    build = actions.add_parser("build", help="Build one platform wheel and smoke-test native builds")
    build.add_argument("--target", choices=TARGETS, help="Defaults to the current platform")
    build.add_argument("--out-dir", type=Path, default=NATIVE_DIST)
    build.add_argument("--python", default="3.11")
    build.add_argument("--compatibility", help="Maturin platform compatibility policy for the current runner")
    smoke = actions.add_parser("smoke", help="Install and exercise a trusted wheel on its target runner")
    smoke.add_argument("--wheel", type=Path, required=True)
    smoke.add_argument("--python", default="3.11")
    manifest = actions.add_parser("manifest", help="Generate a manifest from approved platform wheels")
    manifest.add_argument("--wheel-dir", type=Path, required=True)
    manifest.add_argument("--native-version", default=tomllib.loads(
        (NATIVE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]["version"])
    manifest.add_argument("--base-url", action="append", required=True, help="Immutable versioned HTTPS directory")
    manifest.add_argument("--output", type=Path, required=True)
    verify = actions.add_parser("verify-remote", help="Validate the uploaded wheels from their download URLs")
    verify.add_argument("--manifest", type=Path, required=True)
    offline = actions.add_parser("preseed", help="Prepare offline deployment with a compatible verified wheel")
    offline.add_argument("--manifest", type=Path, required=True)
    offline.add_argument("--wheel-dir", type=Path, required=True)
    offline.add_argument("--data-root", type=Path)

    args = parser.parse_args()
    if args.action == "build":
        print(build_native(args.out_dir, args.python, args.compatibility, args.target))
    elif args.action == "smoke":
        _smoke_test(args.wheel.resolve(), args.python)
    elif args.action == "manifest":
        data = generate_manifest(args.wheel_dir, args.native_version, args.base_url)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    elif args.action == "verify-remote":
        verify_remote(args.manifest)
    elif args.action == "preseed":
        from jiuwenswarm.common.paths import get_root_dir
        print(preseed(args.manifest, args.wheel_dir, args.data_root or get_root_dir()))


if __name__ == "__main__":
    main()
