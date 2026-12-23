"""Sign the optional offline transcription wheel before sealing the macOS app."""

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from wheel.wheelfile import WheelFile


def sign_wheel(wheel: Path, identity: str) -> None:
    # Keep the download cache untouched. WheelFile regenerates RECORD on close.
    with tempfile.TemporaryDirectory(dir=wheel.parent) as directory:
        output = Path(directory) / wheel.name
        with WheelFile(wheel) as source, WheelFile(output, "w") as target:
            for entry in source.infolist():
                if entry.is_dir() or entry.filename == source.record_path:
                    continue
                content = source.read(entry)
                if entry.filename.endswith((".so", ".dylib")):
                    binary = Path(directory) / Path(entry.filename).name
                    binary.write_bytes(content)
                    subprocess.run(
                        ["codesign", "--force", "--timestamp", "--sign", identity, str(binary)],
                        check=True,
                    )
                    subprocess.run(["codesign", "--verify", "--strict", str(binary)], check=True)
                    content = binary.read_bytes()
                target.writestr(entry, content)
        output.replace(wheel)


def sign_transcription(resources: Path, identity: str) -> None:
    wheels = list((resources / "bilibili-transcription").glob("pywhispercpp-*.whl"))
    if not wheels:
        return
    wheel, = wheels
    manifest = resources / "bilibili-transcription.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    artifact = next(item for item in data["runtimes"] if item["filename"] == wheel.name)
    if hashlib.sha256(wheel.read_bytes()).hexdigest() != artifact["sha256"]:
        raise ValueError(f"Unexpected transcription wheel checksum: {wheel.name}")

    sign_wheel(wheel, identity)
    artifact.update(size=wheel.stat().st_size, sha256=hashlib.sha256(wheel.read_bytes()).hexdigest())
    manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sign_transcription(Path(sys.argv[1]), sys.argv[2])
