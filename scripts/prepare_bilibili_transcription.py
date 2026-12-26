"""Prepare the pinned CPU wheel for desktop builds without bundling the model."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import urllib.request

from packaging.tags import sys_tags
from packaging.utils import parse_wheel_filename


def prepare(project_root: Path) -> Path:
    """Fetch a compatible, verified wheel, preferring the domestic PyPI mirror."""
    manifest_path = project_root / "jiuwenswarm/resources/bilibili-transcription.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    tags = {tag: rank for rank, tag in enumerate(sys_tags())}
    compatible = []
    for artifact in manifest["runtimes"]:
        ranks = [tags[tag] for tag in parse_wheel_filename(artifact["filename"])[3] if tag in tags]
        if ranks:
            compatible.append((min(ranks), artifact))
    if not compatible:
        raise ValueError("No prebuilt Bilibili transcription runtime for this interpreter")
    artifact = min(compatible, key=lambda item: item[0])[1]
    target = project_root / "build/bilibili-transcription" / artifact["filename"]
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == artifact["sha256"]:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".part")
    for url in artifact["urls"]:
        try:
            digest, size = hashlib.sha256(), 0
            with urllib.request.urlopen(url, timeout=20) as response, temporary.open("wb") as output:
                for block in iter(lambda: response.read(256 * 1024), b""):
                    size += len(block)
                    if size > artifact["size"]:
                        raise ValueError("Runtime exceeds the pinned size")
                    output.write(block)
                    digest.update(block)
            if size != artifact["size"] or digest.hexdigest() != artifact["sha256"]:
                raise ValueError("Runtime checksum mismatch")
            temporary.replace(target)
            return target
        except (OSError, ValueError):
            temporary.unlink(missing_ok=True)
    raise OSError("Bilibili transcription runtime could not be prepared")


if __name__ == "__main__":
    prepare(Path(__file__).resolve().parents[1])
