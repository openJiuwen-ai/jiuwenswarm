# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared release and runtime validation of the PTC native artifact manifest."""

from dataclasses import dataclass
from email.parser import BytesParser
from pathlib import Path
from collections.abc import Iterable
import zipfile
import re
from urllib.parse import urlsplit

from packaging.tags import Tag, parse_tag
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

NATIVE_DISTRIBUTION = "jiuwenswarm-ptc-v8"
MANIFEST_FILENAME = "ptc-v8-manifest.json"


@dataclass(frozen=True)
class Artifact:
    filename: str
    size: int
    sha256: str
    urls: tuple[str, ...]
    version: Version
    tags: frozenset[Tag]


def _https_url(value: str) -> bool:
    if not isinstance(value, str) or "\\" in value or any(char.isspace() for char in value):
        return False
    parsed = urlsplit(value)
    port = parsed.port  # Reject malformed or out-of-range ports.
    return bool(parsed.scheme == "https" and parsed.hostname and not parsed.username
                and not parsed.password and not parsed.fragment and not parsed.query
                and (port is None or port > 0))


def parse_manifest(data: dict) -> tuple[Artifact, ...]:
    """Validate the entire embedded manifest before choosing a compatible wheel."""
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("Unsupported PTC artifact manifest schema")
    version = Version(data["native_version"])
    entries = data["artifacts"]
    if not isinstance(entries, list) or not entries:
        raise ValueError("PTC artifact manifest is empty")
    artifacts = []
    filenames = set()
    for entry in entries:
        filename = entry["filename"]
        if not isinstance(filename, str) or not re.fullmatch(r"[A-Za-z0-9_.+-]+\.whl", filename):
            raise ValueError("Invalid PTC wheel filename")
        name, wheel_version, _, tags = parse_wheel_filename(filename)
        if name != canonicalize_name(NATIVE_DISTRIBUTION) or wheel_version != version:
            raise ValueError("PTC wheel distribution or version mismatch")
        if any(tag.interpreter != "cp311" or tag.abi != "abi3" or tag.platform == "any" for tag in tags):
            raise ValueError("PTC wheel requires a platform-specific cp311-abi3 tag")
        size, digest, urls = entry["size"], entry["sha256"], entry["urls"]
        if type(size) is not int or size <= 0 or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid PTC artifact size or SHA-256")
        if not isinstance(urls, list) or not all(_https_url(url) for url in urls):
            raise ValueError("PTC artifact URLs must be HTTPS")
        if filename in filenames:
            raise ValueError("Duplicate PTC wheel filename")
        filenames.add(filename)
        artifacts.append(Artifact(filename, size, digest, tuple(urls), version, tags))
    return tuple(artifacts)


def select_compatible_artifact(artifacts: Iterable[Artifact], supported_tags: Iterable[Tag]) -> Artifact | None:
    ranks = {tag: rank for rank, tag in enumerate(supported_tags)}
    candidates = [(min(ranks[tag] for tag in artifact.tags if tag in ranks), artifact)
                  for artifact in artifacts if artifact.tags.intersection(ranks)]
    return min(candidates, key=lambda candidate: candidate[0])[1] if candidates else None


def verify_wheel_metadata(path: Path, artifact: Artifact) -> None:
    """Verify distribution, version and declared platform tags inside the wheel."""
    with zipfile.ZipFile(path) as archive:
        metadata_paths = [name for name in archive.namelist()
                          if name.count("/") == 1 and name.endswith(".dist-info/METADATA")]
        if len(metadata_paths) != 1:
            raise ValueError("Invalid PTC wheel metadata layout")
        metadata_path = metadata_paths[0]
        metadata = BytesParser().parsebytes(archive.read(metadata_path))
        wheel = BytesParser().parsebytes(archive.read(metadata_path.removesuffix("METADATA") + "WHEEL"))
        if (canonicalize_name(metadata.get("Name", "")) != NATIVE_DISTRIBUTION
                or Version(metadata.get("Version", "")) != artifact.version):
            raise ValueError("PTC wheel metadata distribution or version mismatch")
        tags = frozenset(tag for value in wheel.get_all("Tag", []) for tag in parse_tag(value))
        if tags != artifact.tags or str(wheel["Root-Is-Purelib"]).lower() != "false":
            raise ValueError("PTC wheel metadata tags or platform mismatch")
