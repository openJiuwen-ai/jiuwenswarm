"""Sign the optional offline transcription wheel before sealing the desktop app."""

import argparse
import hashlib
import json
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

from wheel.wheelfile import WheelFile

LOGGER = logging.getLogger(__name__)
WINDOWS_BINARIES = {".pyd", ".dll", ".exe"}


def stage_windows(wheel: Path, staging: Path) -> None:
    # Flat names avoid archive paths and collisions between equal DLL basenames.
    with WheelFile(wheel) as source:
        for index, entry in enumerate(source.infolist()):
            suffix = Path(entry.filename).suffix.lower()
            if suffix in WINDOWS_BINARIES:
                (staging / f"{index}{suffix}").write_bytes(source.read(entry))
    if not any(staging.iterdir()):
        raise ValueError(f"No native Windows files in {wheel.name}")


def rebuild_wheel(wheel: Path, identity: str | None, staging: Path | None) -> None:
    # Keep the download cache untouched. WheelFile regenerates RECORD on close.
    with tempfile.TemporaryDirectory(dir=wheel.parent) as directory:
        output = Path(directory) / wheel.name
        with WheelFile(wheel) as source, WheelFile(output, "w") as target:
            for index, entry in enumerate(source.infolist()):
                if entry.is_dir() or entry.filename == source.record_path:
                    continue
                content = source.read(entry)
                suffix = Path(entry.filename).suffix.lower()
                if staging is not None and suffix in WINDOWS_BINARIES:
                    content = (staging / f"{index}{suffix}").read_bytes()
                elif identity and suffix in {".so", ".dylib"}:
                    tool = shutil.which("codesign")
                    if tool is None:
                        raise FileNotFoundError("codesign not found on PATH")
                    codesign = Path(tool).absolute()
                    binary = Path(directory) / Path(entry.filename).name
                    binary.write_bytes(content)
                    subprocess.run(
                        [codesign, "--force", "--timestamp", "--sign", identity, str(binary)],
                        check=True,
                    )
                    subprocess.run([codesign, "--verify", "--strict", str(binary)], check=True)
                    content = binary.read_bytes()
                target.writestr(entry, content)
        output.replace(wheel)


def sign_transcription(
    resources: Path,
    identity: str | None = None,
    *,
    stage: Path | None = None,
    repack: Path | None = None,
) -> None:
    folder = resources / "bilibili-transcription"
    wheels = sorted(folder.glob("pywhispercpp-*.whl"))
    if not wheels:
        LOGGER.warning("No pywhispercpp wheel in %s, skipping transcription signing", folder)
        return
    if len(wheels) > 1:
        names = ", ".join(path.name for path in wheels)
        raise ValueError(f"Multiple transcription wheels in {folder}: {names}")
    wheel = wheels[0]
    manifest = resources / "bilibili-transcription.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    artifact = next((item for item in data["runtimes"] if item["filename"] == wheel.name), None)
    if artifact is None:
        raise ValueError(f"No entry for {wheel.name} in {manifest}")
    if hashlib.sha256(wheel.read_bytes()).hexdigest() != artifact["sha256"]:
        raise ValueError(f"Unexpected transcription wheel checksum: {wheel.name}")

    if stage is not None:
        stage_windows(wheel, stage)
        return
    rebuild_wheel(wheel, identity, repack)
    artifact.update(size=wheel.stat().st_size, sha256=hashlib.sha256(wheel.read_bytes()).hexdigest())
    manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("resources", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--identity")
    action.add_argument("--stage", type=Path)
    action.add_argument("--repack", type=Path)
    sign_transcription(**vars(parser.parse_args()))
