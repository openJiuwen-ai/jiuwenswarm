# pylint: disable=protected-access
"""Compact Landlock launcher payload format tests."""

from __future__ import annotations

import binascii
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from jiuwenbox.models.policy import SecurityPolicy
from jiuwenbox.supervisor.landlock import (
    encode_landlock_launcher_payload,
    encode_landlock_payload,
)
from jiuwenbox.supervisor.landlock_launcher import _b64decode, _decode_payload

_SRC_ROOT = Path(__file__).resolve().parents[2] / "src"


def test_compact_launcher_payload_round_trips() -> None:
    policy = SecurityPolicy.model_validate({
        "landlock": {"compatibility": "best_effort"},
        "filesystem_policy": {
            "read_only": ["/usr", "/opt/with space"],
            "read_write": ["/tmp", "/home/user/数据"],
        },
    })
    decoded = _decode_payload(encode_landlock_launcher_payload(policy))
    legacy = _decode_payload(encode_landlock_payload(policy))
    assert decoded == legacy


def test_compact_launcher_payload_matches_json_semantics_for_default_policy() -> None:
    policy = SecurityPolicy()
    assert _decode_payload(encode_landlock_launcher_payload(policy)) == _decode_payload(
        encode_landlock_payload(policy),
    )


def test_compact_launcher_payload_rejects_truncated_or_trailing_bytes() -> None:
    payload = encode_landlock_launcher_payload(SecurityPolicy())
    raw = _b64decode(payload)

    truncated = binascii.b2a_base64(raw[:-1], newline=False).decode("ascii")
    with pytest.raises(ValueError):
        _decode_payload(truncated)

    trailing = binascii.b2a_base64(raw + b"x", newline=False).decode("ascii")
    with pytest.raises(ValueError):
        _decode_payload(trailing)


def test_compact_launcher_payload_accepts_legacy_json_base64() -> None:
    policy = SecurityPolicy()
    legacy = encode_landlock_payload(policy)
    assert _decode_payload(legacy) == _decode_payload(encode_landlock_launcher_payload(policy))


def test_runtime_landlock_payload_uses_the_compact_wire_format() -> None:
    from jiuwenbox.server.runtime.process import ProcessRuntime

    runtime = ProcessRuntime()
    policy = SecurityPolicy()
    payload = runtime._ensure_landlock_payload("sb-compact", policy)
    assert _b64decode(payload).startswith(b"JWL1")
    assert _decode_payload(payload) == _decode_payload(encode_landlock_payload(policy))


def test_compact_payload_decode_does_not_import_json() -> None:
    encoded = encode_landlock_launcher_payload(SecurityPolicy())
    script = f"""
import sys
sys.path.insert(0, {str(_SRC_ROOT)!r})
from jiuwenbox.supervisor.landlock_launcher import _decode_payload
payload = _decode_payload({encoded!r})
assert "/proc" in payload["read_only"]
assert "json" not in sys.modules
assert "base64" not in sys.modules
print("ok")
"""
    result = subprocess.run(
        [sys.executable, "-S", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.mark.skipif(sys.platform != "linux", reason="Landlock is Linux-only")
def test_process_launcher_file_rule_does_not_widen_to_parent() -> None:
    """A file-granularity rule must only authorize the declared file itself."""
    base = Path("/var/tmp")
    if not base.is_dir() or not os.access(base, os.W_OK):
        pytest.skip("no writable /var/tmp for non-/tmp confinement probe")
    root = Path(tempfile.mkdtemp(prefix="jiuwenbox-launcher-file-rule-", dir=base))
    allowed, sibling = root / "allowed.txt", root / "sibling.txt"
    allowed.write_text("original", encoding="utf-8")
    sibling.write_text("original", encoding="utf-8")
    policy = SecurityPolicy.model_validate({
        "landlock": {"compatibility": "best_effort"},
        "filesystem_policy": {"files": [str(allowed)]},
    })
    encoded = encode_landlock_launcher_payload(policy)
    decoded = _decode_payload(encoded)
    assert str(allowed) in decoded["read_write"]
    script = r"""
import sys
sys.path.insert(0, sys.argv[1])
from jiuwenbox.supervisor.landlock import detect_landlock_abi
from jiuwenbox.supervisor.landlock_launcher import _decode_payload, apply_landlock
if detect_landlock_abi() <= 0:
    sys.exit(77)
allowed, sibling = sys.argv[3], sys.argv[4]
payload = _decode_payload(sys.argv[2])
apply_landlock(payload)
with open(allowed, "w") as handle:
    handle.write("updated")
try:
    with open(sibling, "w") as handle:
        handle.write("changed")
except PermissionError:
    pass
else:
    raise AssertionError("file rule widened write access to its parent directory")
"""
    try:
        result = subprocess.run(
            [sys.executable, "-c", script, str(_SRC_ROOT), encoded, str(allowed), str(sibling)],
            capture_output=True, text=True, timeout=20, check=False,
        )
        if result.returncode == 77:
            pytest.skip("Landlock is unavailable on this kernel")
        assert result.returncode == 0, result.stdout + result.stderr
        assert allowed.read_text(encoding="utf-8") == "updated"
        assert sibling.read_text(encoding="utf-8") == "original"
    finally:
        shutil.rmtree(root, ignore_errors=True)
