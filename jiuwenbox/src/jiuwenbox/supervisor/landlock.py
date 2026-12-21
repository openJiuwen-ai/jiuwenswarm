# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Landlock policy helpers shared by the supervisor and launcher."""

from __future__ import annotations

import base64
import binascii
import ctypes
import json

from jiuwenbox.models.policy import SecurityPolicy

LANDLOCK_CREATE_RULESET = 444
LANDLOCK_ADD_RULE = 445
LANDLOCK_RESTRICT_SELF = 446
LANDLOCK_RULE_PATH_BENEATH = 1


def _syscall(nr: int, *args: int) -> int:
    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    fn = libc.syscall
    fn.restype = ctypes.c_long
    return fn(nr, *[ctypes.c_long(a) for a in args])


def detect_landlock_abi() -> int:
    """Return the supported Landlock ABI version, or 0 when unavailable."""
    try:
        result = _syscall(LANDLOCK_CREATE_RULESET, 0, 0, 1)
    except OSError:
        return 0
    return max(result, 0)


def _collect_landlock_payload(policy: SecurityPolicy) -> dict[str, object]:
    """Collect the Landlock allowlist for ``policy`` before wire encoding."""
    read_only = list(policy.filesystem_policy.read_only)
    read_write = list(policy.filesystem_policy.read_write)
    for directory in policy.filesystem_policy.directories:
        if isinstance(directory, str):
            read_write.append(directory)
        else:
            read_write.append(directory.path)
    for file in policy.filesystem_policy.files:
        if isinstance(file, str):
            read_write.append(file)
        else:
            read_write.append(file.path)
    for mount in policy.filesystem_policy.bind_mounts:
        if mount.mode == "ro":
            read_only.append(mount.sandbox_path)
        else:
            read_write.append(mount.sandbox_path)
    for device in policy.filesystem_policy.device:
        read_write.append(device.sandbox_path)
    # These pseudo-filesystems are created by bwrap and are needed by common runtimes.
    read_only.append("/proc")
    read_write.append("/dev")
    # ``/jiuwenbox`` is intentionally NOT added here. The runtime mounts
    # the Landlock launcher and the in-sandbox daemon script under that
    # reserved subtree, and the Python interpreter only needs to read
    # them *before* Landlock is active:
    #   * the launcher script is loaded by ``python3`` before any user
    #     code in this process runs, so ``/jiuwenbox`` is still openable
    #     at that point;
    #   * the daemon script is read into memory by the launcher in the
    #     same window and then ``compile``/``exec``ed in-process - no
    #     further on-disk access is required after Landlock applies.
    # Keeping ``/jiuwenbox`` outside the allowlist guarantees that user
    # code spawned by the daemon cannot read the launcher or daemon
    # scripts (and therefore cannot inspect or replace them), which is
    # what ``test_landlock_rules_allow_policy_paths_and_deny_other_mounted_paths``
    # and the ``/jiuwenbox`` runtime-script integrity tests pin.
    # ``PolicyEngine._RESERVED_SANDBOX_PATHS`` is the policy-validation
    # mirror of this invariant: any user policy that tries to add
    # ``/jiuwenbox`` (or anything under it) to ``read_only`` /
    # ``read_write`` / ``directories`` / ``files`` / ``bind_mounts`` /
    # ``device`` is rejected at sandbox creation time so the allowlist
    # below cannot be widened from the outside.

    return {
        "compatibility": policy.landlock.compatibility,
        "read_only": _dedupe(read_only),
        "read_write": _dedupe(read_write),
    }


# Compact cold-path wire format. The launcher parses this with the builtin
# ``binascii`` helper without importing json/base64 (and through json, re)
# before its ready marker is written. Old launchers only ever saw the JSON
# base64 form below, so the public helpers retain that format.
_LAUNCHER_PAYLOAD_MAGIC = b"JWL1"


def _pack_payload_string(value: str) -> bytes:
    encoded = value.encode("utf-8", "surrogateescape")
    return len(encoded).to_bytes(4, "big") + encoded


def encode_landlock_launcher_payload(policy: SecurityPolicy) -> str:
    """Encode the launcher argument in the compact binary wire format."""
    payload = _collect_landlock_payload(policy)
    read_only = list(payload["read_only"])
    read_write = list(payload["read_write"])
    compatibility = str(payload["compatibility"])
    raw = bytearray(_LAUNCHER_PAYLOAD_MAGIC)
    raw.extend(_pack_payload_string(compatibility))
    raw.extend(len(read_only).to_bytes(4, "big"))
    for path in read_only:
        raw.extend(_pack_payload_string(str(path)))
    raw.extend(len(read_write).to_bytes(4, "big"))
    for path in read_write:
        raw.extend(_pack_payload_string(str(path)))
    return binascii.b2a_base64(bytes(raw), newline=False).decode("ascii")


def encode_landlock_payload(policy: SecurityPolicy) -> str:
    """Build the JSON/base64 payload consumed by the in-sandbox launcher."""
    payload = _collect_landlock_payload(policy)
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode()


def extend_landlock_payload(payload: str, mounts: list[dict]) -> str:
    """Add checkout mounts to a payload already encoded for the parked template.

    ``mounts`` are ``{"dst", "ro"}`` specs. The template rules stay in place;
    only the new sandbox paths are appended.
    """
    raw = json.loads(base64.urlsafe_b64decode(payload.encode()))
    read_only = list(raw.get("read_only") or [])
    read_write = list(raw.get("read_write") or [])
    for item in mounts:
        if item["ro"]:
            read_only.append(item["dst"])
        else:
            read_write.append(item["dst"])
    raw["read_only"] = _dedupe(read_only)
    raw["read_write"] = _dedupe(read_write)
    encoded = json.dumps(raw, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(encoded).decode()


def _dedupe(values: list[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        if value not in result:
            result.append(value)
    return result
