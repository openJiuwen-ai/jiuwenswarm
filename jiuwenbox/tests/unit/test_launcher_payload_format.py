# pylint: disable=protected-access
"""Compact Landlock launcher payload format tests."""

from __future__ import annotations

import binascii
import subprocess
import sys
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
