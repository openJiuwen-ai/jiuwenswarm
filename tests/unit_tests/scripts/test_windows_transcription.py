"""Windows transcription signing round-trip in the assembled Electron payload."""

import hashlib
import json

import pytest
from wheel.wheelfile import WheelFile

from scripts.sign_transcription import sign_transcription


def test_windows_wheel_preserves_paths_and_updates_record_after_signing(tmp_path):
    folder = tmp_path / "bilibili-transcription"
    folder.mkdir()
    wheel = folder / "pywhispercpp-1.5.1-cp311-cp311-win_amd64.whl"
    with WheelFile(wheel, "w") as archive:
        archive.writestr("engine.pyd", b"engine")
        archive.writestr("a/lib.dll", b"vendor")
        archive.writestr("b/lib.dll", b"library")
        archive.writestr("module.py", b"")
    manifest = tmp_path / "bilibili-transcription.json"
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    manifest.write_text(json.dumps({"runtimes": [{"filename": wheel.name, "sha256": digest}]}))

    stage = tmp_path / "stage"
    stage.mkdir()
    sign_transcription(tmp_path, stage=stage)
    assert len(list(stage.iterdir())) == 3
    for binary in stage.iterdir():
        content = binary.read_bytes()
        if content != b"vendor":
            binary.write_bytes(content + b"-signed")

    sign_transcription(tmp_path, repack=stage)
    with WheelFile(wheel) as archive:
        assert archive.read("engine.pyd") == b"engine-signed"
        assert archive.read("a/lib.dll") == b"vendor"
        assert archive.read("b/lib.dll") == b"library-signed"
        assert archive.read("module.py") == b""
        assert archive.namelist().count(archive.record_path) == 1
    artifact, = json.loads(manifest.read_text())["runtimes"]
    assert artifact["sha256"] == hashlib.sha256(wheel.read_bytes()).hexdigest()
    assert artifact["size"] == wheel.stat().st_size

    missing = tmp_path / "missing"
    with pytest.raises(FileNotFoundError):
        sign_transcription(tmp_path, repack=missing)
    assert artifact["sha256"] == hashlib.sha256(wheel.read_bytes()).hexdigest()


def test_missing_optional_wheel_logs_skipped_directory(tmp_path, caplog):
    sign_transcription(tmp_path, stage=tmp_path)
    assert str(tmp_path / "bilibili-transcription") in caplog.text
    assert "skipping transcription signing" in caplog.text


def test_ambiguous_wheels_report_both_candidates(tmp_path):
    folder = tmp_path / "bilibili-transcription"
    folder.mkdir()
    first = folder / "pywhispercpp-one.whl"
    second = folder / "pywhispercpp-two.whl"
    first.touch()
    second.touch()
    with pytest.raises(ValueError, match="Multiple transcription wheels") as error:
        sign_transcription(tmp_path, stage=tmp_path)
    assert first.name in str(error.value) and second.name in str(error.value)


def test_unlisted_wheel_reports_filename_and_manifest(tmp_path):
    folder = tmp_path / "bilibili-transcription"
    folder.mkdir()
    wheel = folder / "pywhispercpp-unlisted.whl"
    wheel.touch()
    manifest = tmp_path / "bilibili-transcription.json"
    manifest.write_text('{"runtimes": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="No entry") as error:
        sign_transcription(tmp_path, stage=tmp_path)
    assert wheel.name in str(error.value) and str(manifest) in str(error.value)
