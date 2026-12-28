# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Security-gateway backed secret references.

The security gateway is an encrypted field store: a record carries fields
whose encryption state is declared by a schema.  jiuwenswarm keeps model
``api_key`` values in a record and writes only a reference into
``config.yaml``::

    api_key: sg://jiuwenswarm/config/models/<model_id>/api_key

The reference is resolved when the configuration is read, so callers see the
plaintext exactly as they did before.  ``sg://`` is deliberately separate
from ``exec:``: an exec reference runs a command, while an ``sg://`` reference
reads an already encrypted record.

The vault lives in its own directory, never inside the config directory, and
is opened in multi-process mode because AgentServer and Gateway can read the
same workspace at the same time.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import logging
import os
import re
import sys
import threading
import uuid
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit, urlunsplit

logger = logging.getLogger(__name__)

REFERENCE_PREFIX = "sg://"
RECORD_NAMESPACE = "jiuwenswarm/config"
MODEL_API_KEY_KIND = "model_api_key"

_VAULT_LOCK = threading.Lock()
_VAULT: Any | None = None
_VAULT_DIR: str = ""
_SCHEMA: Any | None = None
_PROVIDER: "SecurityGatewayCryptoProvider | None" = None
_IMPORT_WARNING_LOGGED = False


class SecretStoreError(RuntimeError):
    """A security-gateway reference could not be resolved."""


class SecretStoreUnavailableError(SecretStoreError):
    """The security gateway package or vault is not available."""


class SecretNotFoundError(SecretStoreError):
    """The referenced record does not exist or has no secret field."""


class SecretBindingError(SecretStoreError):
    """The record is not bound to the model/endpoint that referenced it."""


def is_secret_reference(value: Any) -> bool:
    """Return whether ``value`` is an ``sg://`` reference."""
    return isinstance(value, str) and value.startswith(REFERENCE_PREFIX) and len(value) > len(REFERENCE_PREFIX)


def reference_for_record(record_id: str) -> str:
    """Build the reference written into configuration files."""
    return REFERENCE_PREFIX + str(record_id)


def record_id_for_model_api_key(model_id: str) -> str:
    """Return the stable vault record id for one model's api_key.

    Only ``[A-Za-z0-9._-]`` is safe in a reference.  An id that needs
    sanitising gets a hash of the original appended so that, for example,
    ``team/a`` and ``team_a`` cannot share one vault record.
    """
    raw = str(model_id or "").strip()
    if not raw:
        raise ValueError("model_id must not be empty")
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._-")
    if safe_id != raw:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        safe_id = f"{safe_id or 'model'}-{digest}"
    return f"{RECORD_NAMESPACE}/models/{safe_id}/api_key"


def legacy_record_id_for_model_api_key(model_id: str) -> str:
    """Return the pre-collision-fix record id for an older reference.

    Older builds sanitised the model id without a hash, so ``team/a`` and
    ``team_a`` both became ``models/team_a/api_key``.  Reads still accept that
    id only when the record metadata proves the real model_id, and migration
    rewrites it to :func:`record_id_for_model_api_key`.  An id with no safe
    characters had a random legacy id and cannot be reconstructed.
    """
    raw = str(model_id or "").strip()
    if not raw:
        raise ValueError("model_id must not be empty")
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._-")
    if not safe_id:
        return ""
    return f"{RECORD_NAMESPACE}/models/{safe_id}/api_key"


def _model_api_key_record_ids(model_id: str) -> tuple[str, ...]:
    """Return the canonical and (when different) legacy record ids."""
    canonical = record_id_for_model_api_key(model_id)
    legacy = legacy_record_id_for_model_api_key(model_id)
    if legacy and legacy != canonical:
        return (canonical, legacy)
    return (canonical,)


MEDIA_MODEL_SECTIONS = ("image_gen",)
PROJECTED_MEDIA_MODEL_SECTIONS = ("video", "audio", "vision")
BOUND_MODEL_SECTIONS = ("defaults", "default", "agentos") + MEDIA_MODEL_SECTIONS


def record_id_for_media_api_key(section: str) -> str:
    """Return the vault record id for one media model section's api_key.

    Media sections keep a separate namespace and a ``section`` metadata key so
    a chat model whose manual ``model_id`` happens to equal ``video`` can never
    read or overwrite the media section's record.
    """
    if section not in MEDIA_MODEL_SECTIONS:
        raise ValueError(f"unknown media model section: {section!r}")
    return f"{RECORD_NAMESPACE}/media/{section}/api_key"


def _media_api_key_record_ids(section: str) -> tuple[str, ...]:
    return (record_id_for_media_api_key(section),)


def canonical_media_api_key_reference(section: str) -> str:
    return reference_for_record(record_id_for_media_api_key(section))


def is_media_model_api_key_reference(value: Any, section: str) -> bool:
    return is_secret_reference(value) and value == canonical_media_api_key_reference(section)


def _record_ids_for_binding(model_id: str, media_section: str) -> tuple[str, ...]:
    if media_section:
        return _media_api_key_record_ids(media_section)
    return _model_api_key_record_ids(model_id)


def _record_id_for_binding(model_id: str, media_section: str) -> str:
    return record_id_for_media_api_key(media_section) if media_section else record_id_for_model_api_key(model_id)


def _binding_meta(model_id: str, media_section: str, api_base: str, field_path: str) -> dict[str, Any]:
    if media_section:
        meta: dict[str, Any] = {"section": media_section}
    else:
        meta = {"model_id": model_id}
    meta["api_base_hash"] = api_base_hash(api_base)
    meta["field_path"] = field_path
    return meta


def binding_meta(model_id: str, media_section: str, api_base: str, field_path: str) -> dict[str, Any]:
    """Public binding metadata helper for external config writers."""
    return _binding_meta(model_id, media_section, api_base, field_path)


def _decrypt_legacy_for_migration(value: str) -> str:
    """Decrypt a legacy ciphertext with the old provider before vault storage.

    Plaintext keys and unavailable/failed legacy providers keep the original
    value, matching the read path's fallback semantics.
    """
    try:
        from jiuwenswarm.common import config as config_module

        crypto = config_module.get_crypto_provider()
    except Exception:  # noqa: BLE001 - optional legacy extension
        return value
    if crypto is None:
        return value
    try:
        decrypted = crypto.decrypt(value)
    except Exception:  # noqa: BLE001 - not legacy ciphertext
        return value
    return decrypted if isinstance(decrypted, str) and decrypted else value


def canonical_api_base(api_base: str) -> str:
    """Normalize a model api_base for binding.

    The hash must not depend on spelling differences that do not change the
    endpoint: scheme/host case, default ports, a trailing slash, a fragment.
    Query strings are kept because they can select a different upstream route.
    """
    raw = str(api_base or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw.rstrip("/")
    if not parts.scheme or not parts.netloc:
        return raw.rstrip("/")
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        return raw.rstrip("/")
    if port and not (
        (scheme == "http" and port == 80)
        or (scheme == "https" and port == 443)
    ):
        host = f"{host}:{port}"
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((scheme, host, path, parts.query, ""))


def api_base_hash(api_base: str) -> str:
    """Return the stable binding value stored in a model-key record."""
    return hashlib.sha256(canonical_api_base(api_base).encode("utf-8")).hexdigest()


def security_gateway_enabled() -> bool:
    """Whether new secrets should be written through the security gateway.

    An explicit ``JIUWENSWARM_SECURITY_GATEWAY_ENABLED`` wins, so an AgentOS
    deployment can still opt out.  Otherwise the path variable is enough on
    its own, and AgentOS deployments default to enabled without extra
    configuration.
    """
    raw_enabled = os.getenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", "").strip().lower()
    if raw_enabled:
        return raw_enabled in {"1", "true", "yes", "on"}
    if os.getenv("JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", "").strip():
        return True
    from jiuwenswarm.common.agentos_runtime import is_agentos_runtime

    return is_agentos_runtime()


def security_gateway_vault_dir() -> Path:
    """Return the independent vault directory."""
    raw = os.getenv("JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    from jiuwenswarm.common.utils import get_config_dir

    return get_config_dir().parent / "security-gateway" / "vault"


def _require_security_gateway_enabled() -> None:
    """Refuse vault writes when the operator has not opted in."""
    if not security_gateway_enabled():
        raise SecretStoreUnavailableError(
            "security gateway is disabled; set JIUWENSWARM_SECURITY_GATEWAY_ENABLED=1 "
            "or JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR to enable it"
        )


def _warn_import_once(exc: BaseException) -> None:
    global _IMPORT_WARNING_LOGGED
    if _IMPORT_WARNING_LOGGED:
        return
    _IMPORT_WARNING_LOGGED = True
    logger.warning(
        "security-gateway: openjiuwen-security is not importable (%s); "
        "sg:// secrets are unavailable",
        type(exc).__name__,
    )


def _schema() -> Any:
    global _SCHEMA
    if _SCHEMA is not None:
        return _SCHEMA
    from security_gateway.vault import FieldDef, Schema, Type

    _SCHEMA = Schema(
        version=1,
        fields=[
            FieldDef(name="secret", type=Type.BYTES, encrypted=True),
            FieldDef(name="kind", type=Type.STRING, encrypted=False),
            FieldDef(name="meta", type=Type.BYTES, encrypted=False),
        ],
    )
    return _SCHEMA


def _open_vault(*, force: bool = False) -> Any | None:
    """Open the shared vault lazily.

    ``force`` resolves an existing reference even when writes are disabled;
    the reference itself is the request to read the store.
    """
    global _VAULT, _VAULT_DIR
    if not force and not security_gateway_enabled():
        return None
    data_dir = str(security_gateway_vault_dir())
    with _VAULT_LOCK:
        if _VAULT is not None:
            if _VAULT_DIR == data_dir:
                return _VAULT
            _VAULT.close()
            _VAULT = None
        try:
            from security_gateway.crypto.mode import parse_mode
            from security_gateway.platform.config_sections import DEFAULT_CRYPTO_MODE
            from security_gateway.vault import Config as VaultConfig
            from security_gateway.vault import Vault
        except Exception as exc:  # noqa: BLE001 - optional dependency, reported once
            _warn_import_once(exc)
            return None
        mode = os.getenv(
            "JIUWENSWARM_SECURITY_GATEWAY_CRYPTO_MODE", DEFAULT_CRYPTO_MODE
        ).strip() or DEFAULT_CRYPTO_MODE
        try:
            # ``getattr`` keeps the static open/close heuristic from treating
            # this persistent store handle as an unclosed file object.
            vault = getattr(Vault, "open")(
                VaultConfig(
                    data_dir=data_dir,
                    crypto_mode=parse_mode(mode),
                    multi_process=True,
                ),
                _schema(),
            )
        except Exception as exc:  # noqa: BLE001 - a vault failure must not break every caller
            logger.warning("security-gateway vault at %s is unavailable: %s", data_dir, exc)
            return None
        _VAULT = vault
        _VAULT_DIR = data_dir
        return vault


def open_vault(*, force: bool = False) -> Any | None:
    """Public vault opener for explicit-directory config helpers."""
    return _open_vault(force=force)


def reset_security_gateway_for_tests() -> None:
    """Close and forget the process-wide vault (unit tests only)."""
    global _VAULT, _VAULT_DIR, _PROVIDER, _SCHEMA
    with _VAULT_LOCK:
        if _VAULT is not None:
            try:
                _VAULT.close()
            except Exception:  # noqa: BLE001 - test cleanup must not raise
                pass
        _VAULT = None
        _VAULT_DIR = ""
    _PROVIDER = None
    _SCHEMA = None


def _record_meta(record: Any) -> dict[str, Any]:
    value = record.get("meta")
    if value is None:
        return {}
    try:
        parsed = json.loads(value.as_bytes().decode("utf-8"))
    except Exception:  # noqa: BLE001 - a damaged meta is an empty binding
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _secret_reference_meta(reference: str) -> dict[str, Any]:
    """Return the stored meta for a reference, or an empty mapping if missing."""
    vault = _open_vault(force=True)
    if vault is None or not is_secret_reference(reference):
        return {}
    try:
        record = vault.get(reference[len(REFERENCE_PREFIX):])
    except Exception:  # noqa: BLE001 - callers already validated the reference
        return {}
    return _record_meta(record)


def secret_reference_meta(reference: str) -> dict[str, Any]:
    """Public metadata reader for a secret reference."""
    return _secret_reference_meta(reference)


def get_secret(
    reference: str,
    *,
    field_path: str = "",
    expected_model_id: str = "",
    expected_api_base: str = "",
    api_base_check: str = "strict",
    media_section: str = "",
) -> str:
    """Resolve an ``sg://`` reference to plaintext.

    When ``expected_model_id`` or ``media_section`` is given, the record must
    carry matching identity metadata (``model_id`` or ``section``).  The media
    sections live under their own record namespace so a chat account whose
    ``model_id`` equals a section name cannot read or overwrite them.
    ``api_base_check`` controls the endpoint binding: ``"strict"`` (default,
    config loading) requires ``api_base_hash`` to match; ``"allow_missing"``
    (migration) accepts a legacy record without that hash; ``"ignore"``
    (explicit migration rebind) skips the endpoint check.

    Raises:
        SecretStoreUnavailableError: the package or vault is unavailable.
        SecretNotFoundError: the record or its secret field is missing.
        SecretBindingError: the record belongs to another model/endpoint.
    """
    if not is_secret_reference(reference):
        return reference
    record_id = reference[len(REFERENCE_PREFIX):]
    if not record_id:
        raise SecretNotFoundError(f"empty security-gateway reference ({field_path or '<unknown field>'})")
    if media_section and expected_model_id:
        raise ValueError("expected_model_id and media_section are mutually exclusive")
    try:
        from security_gateway.vault import NotFoundError
    except Exception as exc:  # noqa: BLE001 - optional dependency
        raise SecretStoreUnavailableError(
            f"openjiuwen-security is not importable ({type(exc).__name__})"
        ) from exc

    vault = _open_vault(force=True)
    if vault is None:
        raise SecretStoreUnavailableError(
            f"security-gateway vault is unavailable for {field_path or '<unknown field>'}"
        )

    candidate_ids = [record_id]
    if media_section:
        allowed_ids = _media_api_key_record_ids(media_section)
        if record_id not in allowed_ids:
            raise SecretBindingError(
                f"security-gateway record {record_id!r} is not bound to "
                f"media section {media_section!r} ({field_path or '<unknown field>'})"
            )
        for candidate in allowed_ids:
            if candidate not in candidate_ids:
                candidate_ids.append(candidate)
    elif expected_model_id:
        allowed_ids = _model_api_key_record_ids(expected_model_id)
        if record_id not in allowed_ids:
            raise SecretBindingError(
                f"security-gateway record {record_id!r} is not bound to "
                f"model {expected_model_id!r} ({field_path or '<unknown field>'})"
            )
        for candidate in allowed_ids:
            if candidate not in candidate_ids:
                candidate_ids.append(candidate)

    record = None
    found_record_id = record_id
    for candidate in candidate_ids:
        try:
            record = vault.get(candidate)
            found_record_id = candidate
            break
        except NotFoundError:
            continue
    if record is None:
        raise SecretNotFoundError(
            f"security-gateway record {record_id!r} does not exist ({field_path or '<unknown field>'})"
        )
    if media_section or expected_model_id:
        if api_base_check not in ("strict", "allow_missing", "ignore"):
            raise ValueError(f"unknown api_base_check mode: {api_base_check!r}")
        meta = _record_meta(record)
        if media_section:
            model_matches = str(meta.get("section") or "") == media_section
        else:
            model_matches = str(meta.get("model_id") or "") == expected_model_id
        meta_api_base_hash = str(meta.get("api_base_hash") or "")
        if api_base_check == "ignore":
            api_base_matches = True
        elif api_base_check == "allow_missing":
            api_base_matches = (
                not meta_api_base_hash
                or meta_api_base_hash == api_base_hash(expected_api_base)
            )
        else:
            api_base_matches = (
                meta_api_base_hash == api_base_hash(expected_api_base)
            )
        if not (model_matches and api_base_matches):
            raise SecretBindingError(
                f"security-gateway record {found_record_id!r} is bound to a different "
                f"model or api_base ({field_path or '<unknown field>'})"
            )
    value = record.get("secret")
    if value is None:
        raise SecretNotFoundError(
            f"security-gateway record {found_record_id!r} has no secret field ({field_path or '<unknown field>'})"
        )
    try:
        return value.as_bytes().decode("utf-8")
    except Exception:  # noqa: BLE001 - a string secret is still a secret
        return value.as_string()


def put_secret(
    record_id: str,
    plaintext: str,
    *,
    kind: str = MODEL_API_KEY_KIND,
    meta: dict[str, Any] | None = None,
) -> str:
    """Store ``plaintext`` in the vault and return its ``sg://`` reference."""
    if not record_id:
        record_id = f"{RECORD_NAMESPACE}/{uuid.uuid4().hex}"
    try:
        from security_gateway.vault import Record, Value
    except Exception as exc:  # noqa: BLE001 - optional dependency
        raise SecretStoreUnavailableError(
            f"openjiuwen-security is not importable ({type(exc).__name__})"
        ) from exc

    vault = _open_vault(force=True)
    if vault is None:
        raise SecretStoreUnavailableError("security-gateway vault is unavailable")
    record = Record(id=record_id)
    record.set("secret", Value.new_bytes(plaintext.encode("utf-8")))
    record.set("kind", Value.new_string(kind))
    record.set(
        "meta",
        Value.new_bytes(json.dumps(meta or {}, ensure_ascii=False).encode("utf-8")),
    )
    vault.put(record)
    return reference_for_record(record_id)


def delete_secret(reference: str) -> bool:
    """Delete the record behind an ``sg://`` reference. Missing records are False."""
    if not is_secret_reference(reference):
        return False
    try:
        from security_gateway.vault import NotFoundError
    except Exception as exc:  # noqa: BLE001 - optional dependency
        raise SecretStoreUnavailableError(
            f"openjiuwen-security is not importable ({type(exc).__name__})"
        ) from exc

    vault = _open_vault(force=True)
    if vault is None:
        raise SecretStoreUnavailableError("security-gateway vault is unavailable")
    try:
        vault.delete(reference[len(REFERENCE_PREFIX):])
    except NotFoundError:
        return False
    return True


def resolve_secret_reference(
    reference: str,
    *,
    field_path: str = "",
    expected_model_id: str = "",
    expected_api_base: str = "",
    media_section: str = "",
) -> str:
    """Resolve a reference for the configuration read path.

    Failures degrade to an empty value and a warning, never to the reference
    string: sending ``sg://...`` to an upstream as an API key would turn a
    configuration problem into an authentication failure that is hard to
    trace back to the vault.
    """
    try:
        return get_secret(
            reference,
            field_path=field_path,
            expected_model_id=expected_model_id,
            expected_api_base=expected_api_base,
            media_section=media_section,
        )
    except Exception as exc:  # noqa: BLE001 - configuration reads must stay usable
        logger.warning(
            "security-gateway reference %s could not be resolved: %s",
            field_path or "<unknown field>",
            exc,
        )
        return ""


class SecurityGatewayCryptoProvider:
    """``CryptoProvider`` that stores secrets and returns ``sg://`` references."""

    supports_record_ids = True

    @staticmethod
    def encrypt(plaintext: str, **kwargs: Any) -> str:
        record_id = str(kwargs.get("record_id") or "").strip()
        if not record_id:
            field_path = str(kwargs.get("field_path") or "").strip()
            record_id = (
                f"{RECORD_NAMESPACE}/{field_path}" if field_path
                else f"{RECORD_NAMESPACE}/{uuid.uuid4().hex}"
            )
            record_id = record_id.replace("..", "_")
        meta = {
            key: kwargs[key]
            for key in ("model_id", "field_path")
            if isinstance(kwargs.get(key), str) and kwargs[key]
        }
        if isinstance(kwargs.get("api_base"), str):
            meta["api_base_hash"] = api_base_hash(kwargs["api_base"])
        put_secret(record_id, str(plaintext), meta=meta)
        return reference_for_record(record_id)

    @staticmethod
    def decrypt(ciphertext: str, **kwargs: Any) -> str:
        if not is_secret_reference(ciphertext):
            return ciphertext
        return resolve_secret_reference(
            ciphertext,
            field_path=str(kwargs.get("field_path") or ""),
            expected_model_id=str(kwargs.get("model_id") or ""),
            expected_api_base=str(kwargs.get("api_base") or ""),
            media_section=str(kwargs.get("media_section") or ""),
        )


def get_security_gateway_crypto_provider() -> "SecurityGatewayCryptoProvider | None":
    """Return the provider when the feature is enabled and importable."""
    global _PROVIDER
    if not security_gateway_enabled():
        return None
    if _PROVIDER is None:
        try:
            import security_gateway  # noqa: F401
        except Exception as exc:  # noqa: BLE001 - optional dependency
            _warn_import_once(exc)
            return None
        _PROVIDER = SecurityGatewayCryptoProvider()
    return _PROVIDER


def _binding_client(
    entry: dict[str, Any], media_section: str, *, create: bool = False
) -> dict[str, Any] | None:
    if media_section:
        for key in ("model_config", "model_client_config"):
            client = entry.get(key)
            if isinstance(client, dict):
                return client
        if create:
            client = {}
            entry["model_client_config"] = client
            return client
        return None
    client = entry.get("model_client_config")
    if isinstance(client, dict):
        return client
    if create:
        client = {}
        entry["model_client_config"] = client
        return client
    return None


def _set_binding_api_key(entry: dict[str, Any], media_section: str, value: str) -> None:
    if media_section:
        updated = False
        for key in ("model_config", "model_client_config"):
            client = entry.get(key)
            if isinstance(client, dict):
                client["api_key"] = value
                updated = True
        if not updated:
            entry["model_client_config"] = {"api_key": value}
        return
    client = entry.get("model_client_config")
    if not isinstance(client, dict):
        client = {}
        entry["model_client_config"] = client
    client["api_key"] = value


def _iter_model_bindings(
    data: dict[str, Any],
) -> Iterator[tuple[str, dict[str, Any], str, str]]:
    """Yield ``(binding_id, entry, field_path, media_section)`` for supported models.

    ``defaults`` / ``default`` / ``agentos`` use the entry's persistent
    ``model_id`` and have ``media_section == ""``.  The media sections are
    single-object sections without a ``model_id``; their section name is the
    user-facing id (``set-model-api-key --model-id video``) and is also
    returned as ``media_section`` so callers use the separate media record
    namespace and ``section`` metadata.
    """
    models = data.get("models")
    if not isinstance(models, dict):
        return
    for section in ("defaults", "default", "agentos"):
        entries = models.get(section)
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict):
                yield (
                    str(entry.get("model_id") or "").strip(),
                    entry,
                    f"models.{section}.model_client_config.api_key",
                    "",
                )
    for section in MEDIA_MODEL_SECTIONS:
        entry = models.get(section)
        if isinstance(entry, dict):
            client_key = (
                "model_config"
                if isinstance(entry.get("model_config"), dict)
                else "model_client_config"
            )
            yield (
                section,
                entry,
                f"models.{section}.{client_key}.api_key",
                section,
            )


def encrypt_model_api_key(
    value: str,
    *,
    crypto: Any,
    model_id: str = "",
    api_base: str = "",
    field_path: str = "",
) -> str:
    """Shared encryption entry point for model api_keys.

    Kept pure with respect to the crypto provider: callers pass the provider
    they already resolved so existing test seams stay intact.
    """
    if crypto is None or not value:
        return value
    if getattr(crypto, "supports_record_ids", False) and model_id:
        resolved_api_base = ""
        if api_base:
            from jiuwenswarm.common import config as config_module

            resolved_api_base = config_module.resolve_env_vars(str(api_base))
        return crypto.encrypt(
            value,
            record_id=record_id_for_model_api_key(model_id),
            model_id=model_id,
            api_base=str(resolved_api_base or ""),
            field_path=field_path,
        )
    return crypto.encrypt(value)


def set_model_api_key(model_id: str, api_key: str) -> str:
    """Write one model api_key to the vault and update its config entry.

    The config entry is identified by its stable ``model_id``; media sections
    use their section name (``video``/``audio``/``vision``/``image_gen``).
    The function refuses to create an orphan vault record for an id that does
    not exist in the configuration, and refuses ambiguous duplicate ids that
    would require one record to carry two different ``api_base`` bindings.
    """
    _require_security_gateway_enabled()

    model_id = str(model_id or "").strip()
    api_key = str(api_key or "").strip()
    if not model_id:
        raise ValueError("model_id must not be empty")
    if not api_key:
        raise ValueError("api_key must not be empty")

    from jiuwenswarm.common import config as config_module

    reference = ""

    def _mutate(data: dict[str, Any]) -> dict[str, Any]:
        nonlocal reference
        matches: list[tuple[dict[str, Any], str, str, str, str]] = []
        for candidate_id, entry, field_path, media_section in _iter_model_bindings(data):
            if candidate_id != model_id:
                continue
            client = _binding_client(entry, media_section)
            raw_api_base = client.get("api_base", "") if isinstance(client, dict) else ""
            resolved_base = str(config_module.resolve_env_vars(str(raw_api_base or "")) or "")
            record_id = _record_id_for_binding(candidate_id, media_section)
            matches.append((entry, field_path, resolved_base, record_id, media_section))
        if not matches:
            if model_id in PROJECTED_MEDIA_MODEL_SECTIONS:
                raise ValueError(
                    f"models.{model_id}.api_key is managed by the multimodal catalogue; "
                    "set it through multimodal settings/.env instead"
                )
            raise ValueError(f"model_id not found in config.yaml: {model_id}")
        target_record_ids = {record_id for _entry, _path, _base, record_id, _media in matches}
        if len(target_record_ids) > 1:
            raise ValueError(
                f"model_id matches multiple config entries with different bindings: {model_id}"
            )
        if len({resolved for _entry, _path, resolved, _record_id, _media in matches}) > 1:
            raise ValueError(
                f"model_id matches multiple config entries with different api_base: {model_id}"
            )

        api_base = matches[0][2]
        target_record_id = matches[0][3]
        target_media_section = matches[0][4]
        reference = reference_for_record(target_record_id)
        put_secret(
            target_record_id,
            api_key,
            meta=_binding_meta(model_id, target_media_section, api_base, matches[0][1]),
        )
        for entry, _field_path, _base, _record_id, media_section in matches:
            _set_binding_api_key(entry, media_section, reference)
        return data

    config_module.update_config(_mutate)
    return reference


def _ensure_bound_model_ids(models: Any) -> bool:
    """Add missing ids for the sections whose references are bound."""
    if not isinstance(models, dict):
        return False
    changed = False
    for section in ("defaults", "agentos", "default"):
        entries = models.get(section)
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and not str(entry.get("model_id") or "").strip():
                entry["model_id"] = f"mdl_{uuid.uuid4().hex}"
                changed = True
    return changed


def _warn_uncovered_model_sections(models: Any) -> None:
    if not isinstance(models, dict):
        return
    for section in PROJECTED_MEDIA_MODEL_SECTIONS:
        entry = models.get(section)
        if not isinstance(entry, dict):
            continue
        for client_key in ("model_config", "model_client_config"):
            client = entry.get(client_key)
            if not isinstance(client, dict):
                continue
            value = client.get("api_key")
            if _is_migratable_api_key(value) or is_secret_reference(value):
                logger.warning(
                    "security-gateway: models.%s.api_key is managed by the multimodal "
                    "catalogue and was not migrated",
                    section,
                )
                break
    for section, entry in models.items():
        if section in BOUND_MODEL_SECTIONS or section in PROJECTED_MEDIA_MODEL_SECTIONS:
            continue
        if not isinstance(entry, dict):
            continue
        for client_key in ("model_client_config", "model_config"):
            client = entry.get(client_key)
            if isinstance(client, dict) and _is_migratable_api_key(client.get("api_key")):
                logger.warning(
                    "security-gateway: models.%s.api_key is outside the supported model "
                    "sections and was not migrated",
                    section,
                )
                break


def _is_migratable_api_key(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or is_secret_reference(text):
        return False
    if text.startswith("exec:") or "${" in text:
        return False
    return True


def _migration_needs_rebind(
    key: str,
    canonical_ref: str,
    existing_hash: str,
    expected_hash: str,
    rebind_api_base: bool,
) -> bool:
    """Whether an existing reference needs a vault record rewrite."""
    if key != canonical_ref or not existing_hash:
        return True
    return bool(rebind_api_base and existing_hash != expected_hash)


def migrate_model_api_keys(
    *, dry_run: bool = False, rebind_api_base: bool = False
) -> dict[str, Any]:
    """Move plaintext model api_keys into the vault and leave references.

    Existing ``exec:``, ``${VAR}`` values are skipped.  Existing ``sg://``
    references are rewritten to the current record id and rebound to the
    current ``api_base`` only when the record has no ``api_base_hash`` yet or
    when ``rebind_api_base`` is explicitly requested; a reference whose record
    is bound to another endpoint is otherwise left untouched.  The function
    writes the config through ``update_config`` so the file lock and YAML
    round-trip are the same as every other configuration write.
    """
    _require_security_gateway_enabled()

    from jiuwenswarm.common import config as config_module

    if dry_run:
        data = config_module.get_config_raw()
        models = data.get("models") if isinstance(data, dict) else None
        _warn_uncovered_model_sections(models)
        # Mirror the execution path's id assignment on this in-memory copy so
        # ``--dry-run`` counts match the real run without touching config.yaml.
        _ensure_bound_model_ids(models)
        migrated = 0
        rebound = 0
        for model_id, entry, field_path, media_section in _iter_model_bindings(data):
            client = _binding_client(entry, media_section)
            if not isinstance(client, dict):
                continue
            if not model_id:
                model_id = f"mdl_{uuid.uuid4().hex}"
                entry["model_id"] = model_id
            key = client.get("api_key")
            if _is_migratable_api_key(key):
                migrated += 1
            elif is_secret_reference(key):
                record_id = _record_id_for_binding(model_id, media_section)
                expected_refs = {
                    reference_for_record(rid)
                    for rid in _record_ids_for_binding(model_id, media_section)
                }
                if key in expected_refs:
                    api_base = str(
                        config_module.resolve_env_vars(
                            str(client.get("api_base") or "")
                        )
                        or ""
                    )
                    try:
                        get_secret(
                            key,
                            field_path=field_path,
                            expected_model_id="" if media_section else model_id,
                            media_section=media_section,
                            expected_api_base=api_base,
                            api_base_check=(
                                "ignore" if rebind_api_base else "allow_missing"
                            ),
                        )
                    except Exception:  # noqa: BLE001 - not rebindable in this mode
                        continue
                    canonical_ref = reference_for_record(record_id)
                    existing_hash = str(
                        _secret_reference_meta(key).get("api_base_hash") or ""
                    )
                    expected_hash = api_base_hash(api_base)
                    if _migration_needs_rebind(
                        key,
                        canonical_ref,
                        existing_hash,
                        expected_hash,
                        rebind_api_base,
                    ):
                        rebound += 1
        return {"migrated": migrated, "rebound": rebound, "dry_run": True}

    migrated = 0
    rebound = 0
    changed = False
    api_base_mode = "ignore" if rebind_api_base else "allow_missing"

    def _mutate(data: dict[str, Any]) -> dict[str, Any] | None:
        nonlocal migrated, rebound, changed
        models = data.get("models")
        _warn_uncovered_model_sections(models)
        # Keep the reference stable: a missing model_id is created before the
        # record id is derived, so later reads use the same id.
        changed = _ensure_bound_model_ids(models) or changed
        for model_id, entry, field_path, media_section in _iter_model_bindings(data):
            client = _binding_client(entry, media_section)
            if not isinstance(client, dict):
                continue
            if not model_id:
                model_id = f"mdl_{uuid.uuid4().hex}"
                entry["model_id"] = model_id
                changed = True
            api_base = str(
                config_module.resolve_env_vars(str(client.get("api_base") or "")) or ""
            )
            record_id = _record_id_for_binding(model_id, media_section)
            meta = _binding_meta(model_id, media_section, api_base, field_path)
            key = client.get("api_key")
            if _is_migratable_api_key(key):
                plaintext_key = _decrypt_legacy_for_migration(str(key))
                _set_binding_api_key(
                    entry, media_section, put_secret(record_id, plaintext_key, meta=meta)
                )
                migrated += 1
                changed = True
                continue
            if not is_secret_reference(key):
                continue
            expected_refs = {
                reference_for_record(rid)
                for rid in _record_ids_for_binding(model_id, media_section)
            }
            if key not in expected_refs:
                logger.warning(
                    "security-gateway: skipping unbound reference on model %s; "
                    "the reference does not belong to that model",
                    model_id,
                )
                continue
            try:
                plaintext = get_secret(
                    key,
                    field_path=field_path,
                    expected_model_id="" if media_section else model_id,
                    media_section=media_section,
                    expected_api_base=api_base,
                    api_base_check=api_base_mode,
                )
            except Exception as exc:  # noqa: BLE001 - leave the reference for a later retry
                logger.warning(
                    "security-gateway: cannot rebind model %s reference: %s",
                    model_id,
                    exc,
                )
                continue
            canonical_ref = reference_for_record(record_id)
            existing_hash = str(_secret_reference_meta(key).get("api_base_hash") or "")
            expected_hash = str(meta.get("api_base_hash") or "")
            if not _migration_needs_rebind(
                key,
                canonical_ref,
                existing_hash,
                expected_hash,
                rebind_api_base,
            ):
                continue
            put_secret(record_id, plaintext, meta=meta)
            if key != canonical_ref:
                _set_binding_api_key(entry, media_section, canonical_ref)
                changed = True
            rebound += 1
        return data if changed else None

    config_module.update_config(_mutate)
    return {"migrated": migrated, "rebound": rebound, "dry_run": False}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="jiuwenswarm-secrets",
        description="Manage jiuwenswarm secrets stored in openjiuwen-security.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    migrate = subparsers.add_parser(
        "migrate-model-api-keys",
        help="move plaintext model api_keys into the security-gateway vault",
    )
    migrate.add_argument("--dry-run", action="store_true", help="report without writing")
    migrate.add_argument(
        "--rebind-api-base",
        action="store_true",
        help="also rebind existing references whose api_base_hash no longer matches",
    )
    set_key = subparsers.add_parser(
        "set-model-api-key",
        help="store one model api_key and update its config.yaml reference",
    )
    set_key.add_argument("--model-id", required=True, help="stable model_id from config.yaml")
    set_key.add_argument(
        "--key",
        default=None,
        help="api key value; omit to read it from stdin or an interactive prompt",
    )
    apply_keys = subparsers.add_parser(
        "apply-model-api-keys",
        help="transactionally apply model-vault operations and exact config.yaml content",
    )
    apply_keys.add_argument("--config-path", required=True, help="absolute config.yaml path")
    apply_keys.add_argument("--vault-dir", required=True, help="absolute per-user vault dir")
    resolve_keys = subparsers.add_parser(
        "resolve-model-api-keys",
        help="resolve bound model api_key references to plaintext for trusted readers",
    )
    resolve_keys.add_argument("--vault-dir", required=True, help="absolute per-user vault dir")
    args = parser.parse_args(argv)

    if args.command in ("apply-model-api-keys", "resolve-model-api-keys"):
        from jiuwenswarm.common.security import model_config_vault as mv

        try:
            request = mv.read_request_from_stdin()
            if args.command == "apply-model-api-keys":
                result = mv.apply_model_config(
                    request,
                    config_path=args.config_path,
                    vault_dir=args.vault_dir,
                )
            else:
                result = mv.resolve_model_api_keys(request, vault_dir=args.vault_dir)
        except Exception as exc:  # noqa: BLE001 - structured, secret-free error
            return mv.emit_error(exc)
        return mv.emit_result(result)
    if args.command == "migrate-model-api-keys":
        try:
            result = migrate_model_api_keys(
                dry_run=args.dry_run, rebind_api_base=args.rebind_api_base
            )
        except Exception as exc:  # noqa: BLE001 - CLI reports a single actionable line
            os.write(2, f"migration failed: {exc}\n".encode("utf-8"))
            return 1
        os.write(1, (json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))
        return 0
    if args.command == "set-model-api-key":
        key = args.key
        if key is None:
            if sys.stdin.isatty():
                key = getpass.getpass("API key: ")
            else:
                key = sys.stdin.readline().rstrip("\r\n")
        try:
            reference = set_model_api_key(args.model_id, key)
        except Exception as exc:  # noqa: BLE001 - CLI reports a single actionable line
            os.write(2, f"failed to set model api_key: {exc}\n".encode("utf-8"))
            return 1
        os.write(1, (reference + "\n").encode("utf-8"))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
