# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Content-addressed local inputs for explicitly replaying a selected Designer clip."""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import tempfile
from pathlib import Path


def _save(directory: Path, data: bytes, suffix: str) -> str:
    key = hashlib.sha256(data).hexdigest()
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / (key + suffix)
    if not dest.exists():
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
            name = temp.name
            try:
                temp.write(data)
            finally:
                temp.close()
        try:
            os.replace(name, dest)
        finally:
            Path(name).unlink(missing_ok=True)
    return dest.name


def _retain_image(directory: Path, uri: str) -> str | None:
    head, sep, payload = uri.partition(";base64,")
    if not sep or not head.startswith("data:image/"):
        return None
    extension = mimetypes.guess_extension(head[5:]) or ".png"
    return _save(directory, base64.b64decode(payload, validate=True), extension)


def snapshot(directory: Path, evidence: dict, refs: tuple[str, ...], frame: str | None, file: str | None) -> str:
    root = directory / ".designer-requests"
    media = [_retain_image(root, uri) for uri in refs]
    first = _retain_image(root, frame) if frame else None
    saved_file = None
    if file and "://" not in file:
        path = Path(file)
        if path.is_file():
            saved_file = _save(root, path.read_bytes(), path.suffix.lower())
    record = {"evidence": evidence, "images": media, "first_frame": first, "file": saved_file,
              "replayable": all(media) and (not frame or bool(first)) and (not file or bool(saved_file))}
    return _save(root, json.dumps(record, sort_keys=True, ensure_ascii=False).encode(), ".json")[:-5]


def restore(directory: Path, request_id: str, endpoint_id: str, model: str, backend: str) -> dict:
    def valid_digest(value: str) -> bool:
        return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)

    if not valid_digest(request_id):
        raise ValueError("No immutable request snapshot for the selected clip version.")
    root = directory / ".designer-requests"

    def checked(name: str) -> Path:
        digest, dot, suffix = name.partition(".")
        if not valid_digest(digest) or (dot and not (suffix.isascii() and suffix.isalnum() and suffix == suffix.lower())):
            raise ValueError("Invalid snapshot asset identifier.")
        path = root / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != name[:64]:
            raise ValueError("Original snapshot asset is missing or changed.")
        return path

    record = json.loads(checked(request_id + ".json").read_bytes())
    evidence = record["evidence"]
    if not record["replayable"]:
        raise ValueError("This version used an external reference whose original bytes are unavailable.")
    if (endpoint_id, model, backend) != (evidence["endpoint_id"], evidence["model"], evidence["backend"]):
        raise ValueError("The active video model or endpoint differs from this clip version.")
    return {"prompt": evidence["prompt"], "aspect_ratio": evidence["ratio"], "resolution": evidence["resolution"],
            "duration": evidence["duration"], "audio": evidence["generate_audio"],
            "reference_mode": evidence["reference_mode"], "model": model, "capture_request": True,
            "reference_images": tuple(str(checked(name)) for name in record["images"]),
            "first_frame": str(checked(record["first_frame"])) if record["first_frame"] else None,
            "reference_file": str(checked(record["file"])) if record["file"] else None}
