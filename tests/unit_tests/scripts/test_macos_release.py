"""Exercise the macOS resource signing and notarization gates."""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from wheel.wheelfile import WheelFile

from scripts.sign_transcription import sign_transcription


def test_sign_transcription_updates_only_bundled_wheel(tmp_path, monkeypatch):
    folder = tmp_path / "bilibili-transcription"
    folder.mkdir()
    wheel = folder / "pywhispercpp-1.5.1-cp311-cp311-macosx_11_0_arm64.whl"
    with WheelFile(wheel, "w") as archive:
        archive.writestr("engine.so", b"extension")
        archive.writestr("pkg/.dylibs/lib.dylib", b"library")
        archive.writestr("pkg/module.py", b"")
    manifest = tmp_path / "bilibili-transcription.json"
    other = {"filename": "other.whl", "sha256": "unchanged"}
    artifact = {"filename": wheel.name, "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()}
    manifest.write_text(json.dumps({"runtimes": [other, artifact]}), encoding="utf-8")

    def codesign(args, check):
        assert check and args[0] == tmp_path / "codesign"
        binary = Path(args[-1])
        if args[1] == "--verify":
            assert binary.read_bytes().endswith(b"-signed")
        else:
            assert args[1:-1] == ["--force", "--timestamp", "--sign", "Developer ID"]
            binary.write_bytes(binary.read_bytes() + b"-signed")

    monkeypatch.setattr(shutil, "which", lambda name: str(tmp_path / name))
    monkeypatch.setattr(subprocess, "run", codesign)
    sign_transcription(tmp_path, "Developer ID")
    with WheelFile(wheel) as archive:
        assert archive.read("engine.so") == b"extension-signed"
        assert archive.read("pkg/.dylibs/lib.dylib") == b"library-signed"
        assert archive.read("pkg/module.py") == b""
        assert archive.namelist().count(archive.record_path) == 1
    updated = json.loads(manifest.read_text(encoding="utf-8"))["runtimes"]
    assert updated[0] == other
    assert updated[1]["sha256"] == hashlib.sha256(wheel.read_bytes()).hexdigest()
    assert updated[1]["size"] == wheel.stat().st_size
    wheel.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="checksum"):
        sign_transcription(tmp_path, "Developer ID")


@pytest.mark.skipif(sys.platform != "darwin", reason="uses macOS plutil")
@pytest.mark.parametrize("status", ["Accepted", "Invalid"])
def test_notary_status_controls_stapling(status):
    helper = Path(__file__).resolve().parents[3] / "scripts/macos-notary.sh"
    script = """
    set -eu
    source "$1"
    reply="$2"
    xcrun() {
        if [ "$2" = submit ]; then echo "$reply"; else echo "$@"; fi
    }
    submit_for_notarization app.zip profile
    echo staple
    """
    report = json.dumps({"id": "abc", "status": status})
    run = subprocess.run(["bash", "-c", script, "test", str(helper), report], check=False, capture_output=True, text=True)
    if status == "Accepted":
        assert run.returncode == 0 and "staple" in run.stdout
    else:
        assert run.returncode != 0 and "staple" not in run.stdout
        assert "notarytool log abc --keychain-profile profile" in run.stderr


@pytest.mark.parametrize("script_name", ["build-macos.sh", "build-electron-exe.sh"])
@pytest.mark.parametrize("notarize", ["0", "1"])
def test_gatekeeper_rejection_blocks_notarized_release(script_name, notarize):
    script = (Path(__file__).resolve().parents[3] / "scripts" / script_name).read_text(encoding="utf-8")
    start = script.index('submit_for_notarization "$DMG_PATH"')
    start = script.rindex('if [ "$DO_NOTARIZE" = "1" ]; then', 0, start)
    section = script[start:].split("\n\n", 1)[0]
    harness = """
    set -eu
    DO_NOTARIZE=$1 DO_SIGN=1 DMG_PATH=test.dmg NOTARY_PROFILE=test
    submit_for_notarization() { return 0; }
    xcrun() { return 0; }
    spctl() { echo rejected; return 3; }
    """
    proc = subprocess.run(["bash", "-c", harness + section, "test", notarize],
                          check=False, capture_output=True, text=True)
    assert "rejected" in proc.stdout
    assert proc.returncode == (3 if notarize == "1" else 0)
