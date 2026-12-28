# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Atomic model-credential transactions for external config writers.

Platform/Manager write a user's ``.jiuwenswarm/config/config.yaml`` while the
jiuwenswarm runtime may also be editing it.  This module is the narrow helper
contract used by those writers:

* acquire the same ``config.lock`` used by ``config.update_config``;
* verify the caller's exact expected config digest (compare-and-swap);
* apply vault record changes with the existing ``sg://`` model-key contract;
* write the caller-provided exact YAML text (preserving comments/order) with
  0600 permissions and its previous owner;
* restore every touched vault record if any vault operation or the config
  write fails.

Plaintext credentials only travel over the stdin/stdout pipe of the helper
process; they are never placed in argv, files, or log messages.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from jiuwenswarm.common.security import security_gateway as sg

MODEL_RECORD_PREFIX = f"{sg.RECORD_NAMESPACE}/models/"
DEFAULT_LOCK_TIMEOUT = 10.0
_MAX_REQUEST_BYTES = 16 * 1024 * 1024


class HelperError(RuntimeError):
    """Structured helper failure; message never contains credential values."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code


@contextmanager
def _vault_environment(vault_dir: str) -> Iterator[None]:
    """Bind the vault to the explicit directory for this helper call only."""
    keys = (
        "JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR",
        "JIUWENSWARM_SECURITY_GATEWAY_ENABLED",
    )
    saved = {key: os.environ.get(key) for key in keys}
    os.environ["JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR"] = str(vault_dir)
    os.environ["JIUWENSWARM_SECURITY_GATEWAY_ENABLED"] = "1"
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _config_lock_path(config_path: Path) -> Path:
    # Keep the exact same path as jiuwenswarm.common.config._config_lock_path.
    return config_path.with_name(f"{config_path.stem}.lock")


@contextmanager
def _config_write_lock(
    config_path: Path, *, timeout: float = DEFAULT_LOCK_TIMEOUT
) -> Iterator[None]:
    """Cross-process lock shared with jiuwenswarm ``config.write_lock``.

    jiuwenswarm uses portalocker on POSIX; use the same primitive/backend so
    the two processes actually exclude each other (flock and lockf are
    independent locks on Linux).
    """
    try:
        import portalocker
    except Exception as exc:  # noqa: BLE001
        raise HelperError(
            "CONFIG_LOCK_UNAVAILABLE", f"portalocker unavailable: {type(exc).__name__}"
        ) from exc
    lock_path = _config_lock_path(config_path)
    try:
        lock = portalocker.Lock(str(lock_path), timeout=timeout)
        lock.acquire()
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, (TimeoutError,)) or "tim" in str(exc).lower():
            raise HelperError("CONFIG_LOCK_TIMEOUT", "config lock timed out") from exc
        raise HelperError(
            "CONFIG_LOCK_UNAVAILABLE", f"config lock failed: {type(exc).__name__}"
        ) from exc
    try:
        yield
    finally:
        try:
            lock.release()
        except Exception:  # noqa: BLE001 - release failure must not mask outcome
            pass


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_config_for_cas(
    config_path: Path, expected_sha256: str | None
) -> bytes | None:
    if config_path.is_symlink():
        raise HelperError("CONFIG_SYMLINK", "config path must not be a symlink")
    try:
        exists = config_path.exists()
    except OSError as exc:
        raise HelperError("CONFIG_IO_ERROR", f"cannot stat config: {type(exc).__name__}") from exc
    if not exists:
        if expected_sha256 is not None:
            raise HelperError("CONFIG_CHANGED", "expected config file is missing")
        return None
    if not config_path.is_file():
        raise HelperError("CONFIG_IO_ERROR", "config path is not a regular file")
    try:
        raw = config_path.read_bytes()
    except OSError as exc:
        raise HelperError("CONFIG_IO_ERROR", f"cannot read config: {type(exc).__name__}") from exc
    if expected_sha256 is None:
        raise HelperError("CONFIG_CHANGED", "config file appeared after read")
    if _sha256_bytes(raw) != expected_sha256:
        raise HelperError("CONFIG_CHANGED", "config content changed since caller read it")
    return raw


def _write_config_atomic(
    config_path: Path,
    content: str,
    *,
    owner_uid: int | None = None,
    owner_gid: int | None = None,
) -> None:
    if config_path.is_symlink():
        raise HelperError("CONFIG_SYMLINK", "config path must not be a symlink")
    try:
        previous = config_path.stat() if config_path.exists() else None
    except OSError as exc:
        raise HelperError("CONFIG_IO_ERROR", f"cannot stat config: {type(exc).__name__}") from exc
    parent = config_path.parent
    if not parent.is_dir():
        raise HelperError("CONFIG_IO_ERROR", "config directory is unavailable")
    fd = -1
    tmp_path = ""
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".atomic-", dir=str(parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            fd = -1
            handle.write(content)
            os.fchmod(handle.fileno(), 0o600)
            if hasattr(os, "fchown"):
                uid = previous.st_uid if previous is not None else owner_uid
                gid = previous.st_gid if previous is not None else owner_gid
                if uid is not None and gid is not None:
                    os.fchown(handle.fileno(), int(uid), int(gid))
            os.fsync(handle.fileno())
        os.replace(tmp_path, config_path)
        tmp_path = ""
        if os.name == "posix":
            dir_fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    except HelperError:
        raise
    except OSError as exc:
        raise HelperError(
            "CONFIG_WRITE_FAILED", f"cannot publish config: {type(exc).__name__}"
        ) from exc
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _validate_fingerprint(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.startswith("sha256:"):
        raise HelperError("INVALID_REQUEST", "expected_fingerprint must be sha256:<12 hex>")
    return value


def _fingerprint(secret: str) -> str:
    return "sha256:" + hashlib.sha256(secret.encode("utf-8")).hexdigest()[:12]


def _check_fingerprint(secret: str, expected: str | None) -> None:
    if expected is not None and _fingerprint(secret) != expected:
        raise HelperError("FINGERPRINT_MISMATCH", "secret fingerprint differs from expected")


def _model_record_id(model_id: Any) -> str:
    if not isinstance(model_id, str) or not model_id.strip():
        raise HelperError("INVALID_REQUEST", "model_id must be non-empty")
    try:
        return sg.record_id_for_model_api_key(model_id.strip())
    except ValueError as exc:
        raise HelperError("INVALID_REQUEST", str(exc)) from exc


def _reference_record_id(reference: Any) -> str:
    if not sg.is_secret_reference(reference):
        raise HelperError("INVALID_REFERENCE", "expected an sg:// reference")
    record_id = str(reference)[len(sg.REFERENCE_PREFIX):]
    if not record_id.startswith(MODEL_RECORD_PREFIX):
        raise HelperError("INVALID_REFERENCE", "reference is outside the model-key namespace")
    return record_id


def _binding_meta(model_id: str, api_base: str, field_path: str) -> dict[str, Any]:
    return sg._binding_meta(model_id, "", str(api_base or ""), str(field_path or ""))


def _snapshot_record(record_id: str) -> tuple[str, dict[str, Any]] | None:
    reference = sg.reference_for_record(record_id)
    try:
        secret = sg.get_secret(reference)
    except sg.SecretNotFoundError:
        return None
    except Exception as exc:  # noqa: BLE001 - damaged record blocks the transaction
        raise HelperError(
            "VAULT_UNAVAILABLE", f"cannot read vault record: {type(exc).__name__}"
        ) from exc
    meta = sg._secret_reference_meta(reference)
    return secret, meta if isinstance(meta, dict) else {}


def _restore_snapshots(snapshots: dict[str, tuple[str, dict[str, Any]] | None]) -> None:
    for record_id, snapshot in snapshots.items():
        try:
            if snapshot is None:
                sg.delete_secret(sg.reference_for_record(record_id))
            else:
                secret, meta = snapshot
                sg.put_secret(record_id, secret, meta=meta)
        except Exception:  # noqa: BLE001 - best-effort rollback; never expose values
            # The primary exception is reported; a rollback failure is logged
            # without any credential material.
            import logging

            logging.getLogger(__name__).warning(
                "security-gateway: failed to roll back vault record %s", record_id
            )


def _apply_one_operation(
    operation: dict[str, Any],
) -> tuple[str, Any, str | None]:
    """Apply one op and return (kind, result, touched_record_id)."""
    if not isinstance(operation, dict):
        raise HelperError("INVALID_REQUEST", "operation must be an object")
    op_type = operation.get("type")
    api_base = str(operation.get("api_base") or "")
    field_path = str(operation.get("field_path") or "models.agentos")
    expected = _validate_fingerprint(operation.get("expected_fingerprint"))
    if op_type == "set":
        model_id = str(operation.get("model_id") or "").strip()
        record_id = _model_record_id(model_id)
        secret = operation.get("api_key")
        if not isinstance(secret, str) or not secret or secret.startswith(sg.REFERENCE_PREFIX):
            raise HelperError("INVALID_REQUEST", "set requires a plaintext non-empty api_key")
        _check_fingerprint(secret, expected)
        reference = sg.put_secret(
            record_id,
            secret,
            meta=_binding_meta(model_id, api_base, field_path),
        )
        return "reference", reference, record_id
    if op_type == "rebind":
        model_id = str(operation.get("model_id") or "").strip()
        record_id = _model_record_id(model_id)
        snapshot = _snapshot_record(record_id)
        if snapshot is None:
            raise HelperError("SECRET_NOT_FOUND", "model key record does not exist")
        secret, _meta = snapshot
        _check_fingerprint(secret, expected)
        reference = sg.put_secret(
            record_id,
            secret,
            meta=_binding_meta(model_id, api_base, field_path),
        )
        return "reference", reference, record_id
    if op_type == "copy":
        model_id = str(operation.get("model_id") or "").strip()
        record_id = _model_record_id(model_id)
        source_reference = operation.get("source_reference")
        _reference_record_id(source_reference)
        try:
            secret = sg.get_secret(str(source_reference))
        except sg.SecretNotFoundError as exc:
            raise HelperError("SECRET_NOT_FOUND", "source model key record does not exist") from exc
        except Exception as exc:  # noqa: BLE001
            raise HelperError(
                "VAULT_UNAVAILABLE", f"cannot read source record: {type(exc).__name__}"
            ) from exc
        _check_fingerprint(secret, expected)
        # A copy must not change the source record's metadata.
        reference = sg.put_secret(
            record_id,
            secret,
            meta=_binding_meta(model_id, api_base, field_path),
        )
        return "reference", reference, record_id
    if op_type == "verify":
        model_id = str(operation.get("model_id") or "").strip()
        record_id = _model_record_id(model_id)
        canonical = sg.reference_for_record(record_id)
        reference = operation.get("reference") or canonical
        if not isinstance(reference, str) or reference != canonical:
            raise HelperError(
                "INVALID_REFERENCE", "verify reference must be the model reference"
            )
        _reference_record_id(reference)
        try:
            secret = sg.get_secret(
                reference,
                field_path=field_path,
                expected_model_id=model_id,
                expected_api_base=api_base,
            )
        except sg.SecretNotFoundError as exc:
            raise HelperError("SECRET_NOT_FOUND", "model key record does not exist") from exc
        except sg.SecretBindingError as exc:
            raise HelperError("SECRET_BINDING_MISMATCH", "model key binding mismatch") from exc
        except sg.SecretStoreUnavailableError as exc:
            raise HelperError("VAULT_UNAVAILABLE", "security-gateway vault is unavailable") from exc
        except Exception as exc:  # noqa: BLE001 - never expose credential material
            raise HelperError(
                "VAULT_UNAVAILABLE", f"secret verification failed: {type(exc).__name__}"
            ) from exc
        _check_fingerprint(secret, expected)
        return "verified", True, record_id
    if op_type == "delete":
        reference = operation.get("reference")
        record_id = _reference_record_id(reference)
        deleted = sg.delete_secret(str(reference))
        return "deleted", deleted, record_id
    raise HelperError("INVALID_REQUEST", f"unknown operation type: {op_type!r}")


def apply_model_config(
    request: dict[str, Any],
    *,
    config_path: str | Path,
    vault_dir: str | Path,
    lock_timeout: float = DEFAULT_LOCK_TIMEOUT,
) -> dict[str, Any]:
    """Apply vault operations and publish exact YAML under config.lock."""
    if not isinstance(request, dict):
        raise HelperError("INVALID_REQUEST", "request must be a JSON object")
    config = Path(str(config_path))
    if not config.is_absolute():
        raise HelperError("INVALID_REQUEST", "config_path must be absolute")
    if not Path(str(vault_dir)).is_absolute():
        raise HelperError("INVALID_REQUEST", "vault_dir must be absolute")
    content = request.get("config_content")
    if not isinstance(content, str):
        raise HelperError("INVALID_REQUEST", "config_content must be a string")
    expected_sha = request.get("expected_config_sha256")
    if expected_sha is not None and (
        not isinstance(expected_sha, str) or len(expected_sha) != 64
    ):
        raise HelperError("INVALID_REQUEST", "expected_config_sha256 must be 64 hex chars")
    operations = request.get("operations")
    if not isinstance(operations, list) or len(operations) > 4096:
        raise HelperError("INVALID_REQUEST", "operations must be a bounded list")
    owner_uid = request.get("owner_uid")
    owner_gid = request.get("owner_gid")
    for name, value in (("owner_uid", owner_uid), ("owner_gid", owner_gid)):
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            raise HelperError("INVALID_REQUEST", f"{name} must be an integer")

    with _vault_environment(str(vault_dir)):
        # Force a fresh handle for this explicit directory within the helper.
        vault = sg._open_vault(force=True)
        if vault is None:
            raise HelperError("VAULT_UNAVAILABLE", "security-gateway vault is unavailable")
        with _config_write_lock(config, timeout=lock_timeout):
            _read_config_for_cas(config, expected_sha)

            snapshots: dict[str, tuple[str, dict[str, Any]] | None] = {}
            results: list[dict[str, Any]] = []
            try:
                for operation in operations:
                    # Snapshot every record before its first mutation so a
                    # failing later operation restores the original state.
                    op_type = operation.get("type") if isinstance(operation, dict) else None
                    record_id: str | None = None
                    if isinstance(operation, dict):
                        if op_type in ("set", "rebind", "copy"):
                            record_id = _model_record_id(operation.get("model_id"))
                        elif op_type == "delete":
                            record_id = _reference_record_id(operation.get("reference"))
                    if record_id is not None and record_id not in snapshots:
                        snapshots[record_id] = _snapshot_record(record_id)
                    kind, value, _touched_id = _apply_one_operation(operation)
                    result: dict[str, Any] = {"type": op_type, kind: value}
                    results.append(result)
                _write_config_atomic(
                    config,
                    content,
                    owner_uid=owner_uid,
                    owner_gid=owner_gid,
                )
            except HelperError:
                _restore_snapshots(snapshots)
                raise
            except Exception as exc:  # noqa: BLE001
                _restore_snapshots(snapshots)
                raise HelperError(
                    "VAULT_UNAVAILABLE", f"transaction failed: {type(exc).__name__}"
                ) from exc
            return {"ok": True, "results": results}


def resolve_model_api_keys(
    request: dict[str, Any], *, vault_dir: str | Path
) -> dict[str, Any]:
    """Resolve bound model references for trusted platform readers."""
    if not Path(str(vault_dir)).is_absolute():
        raise HelperError("INVALID_REQUEST", "vault_dir must be absolute")
    if not isinstance(request, dict):
        raise HelperError("INVALID_REQUEST", "request must be a JSON object")
    items = request.get("items")
    if not isinstance(items, list) or len(items) > 4096:
        raise HelperError("INVALID_REQUEST", "items must be a bounded list")
    secrets: list[str] = []
    with _vault_environment(str(vault_dir)):
        if sg._open_vault(force=True) is None:
            raise HelperError("VAULT_UNAVAILABLE", "security-gateway vault is unavailable")
        for item in items:
            if not isinstance(item, dict):
                raise HelperError("INVALID_REQUEST", "item must be an object")
            reference = item.get("reference")
            if not sg.is_secret_reference(reference):
                raise HelperError("INVALID_REFERENCE", "item reference must be sg://")
            _reference_record_id(reference)
            try:
                secret = sg.get_secret(
                    str(reference),
                    field_path=str(item.get("field_path") or ""),
                    expected_model_id=str(item.get("model_id") or ""),
                    expected_api_base=str(item.get("api_base") or ""),
                )
            except sg.SecretNotFoundError as exc:
                raise HelperError("SECRET_NOT_FOUND", "model key record does not exist") from exc
            except sg.SecretBindingError as exc:
                raise HelperError("SECRET_BINDING_MISMATCH", "model key binding mismatch") from exc
            except sg.SecretStoreUnavailableError as exc:
                raise HelperError("VAULT_UNAVAILABLE", "security-gateway vault is unavailable") from exc
            except Exception as exc:  # noqa: BLE001
                raise HelperError(
                    "VAULT_UNAVAILABLE", f"secret resolution failed: {type(exc).__name__}"
                ) from exc
            secrets.append(secret)
    return {"ok": True, "secrets": secrets}


def read_request_from_stdin() -> dict[str, Any]:
    try:
        raw = __import__("sys").stdin.buffer.read(_MAX_REQUEST_BYTES + 1)
    except Exception as exc:  # noqa: BLE001
        raise HelperError("INVALID_REQUEST", "cannot read stdin") from exc
    if len(raw) > _MAX_REQUEST_BYTES:
        raise HelperError("INVALID_REQUEST", "request is too large")
    if not raw:
        raise HelperError("INVALID_REQUEST", "empty request")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise HelperError("INVALID_REQUEST", "request is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise HelperError("INVALID_REQUEST", "request must be a JSON object")
    return parsed


def emit_result(result: dict[str, Any], *, code: int = 0) -> int:
    data = json.dumps(result, ensure_ascii=False)
    os.write(1, (data + "\n").encode("utf-8"))
    return code


def emit_error(exc: BaseException) -> int:
    if isinstance(exc, HelperError):
        code, message = exc.code, exc.message
    else:
        code, message = "INTERNAL_ERROR", type(exc).__name__
    data = json.dumps({"ok": False, "error": {"code": code, "message": message}})
    os.write(1, (data + "\n").encode("utf-8"))
    return 1


def format_plain_error(exc: BaseException) -> str:
    if isinstance(exc, HelperError):
        return exc.code
    return type(exc).__name__
