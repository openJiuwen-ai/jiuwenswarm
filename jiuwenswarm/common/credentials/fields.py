# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Credential field classification, display projection and write actions.

Single source of truth shared by every config/model read exit and write
path (control plane ``server/control/config_service``, exec-plane
``config_set_handlers``, TUI ``tui_models_handlers`` and Web RPC
``models_handlers``):

* which config-panel fields carry credential semantics (``*_api_key`` /
  ``*_token`` slots) and which are business identifiers that stay plaintext
  (``video_vendor_key`` / ``audio_vendor_key`` / ``vision_vendor_key`` /
  ``agent_key``);
* the external display projection: a configured credential is always shown
  as the fixed ``****`` mask, an unconfigured one as the empty string, plus
  ``*_credential_configured`` / ``*_credential_is_reference`` status fields.
  Projection never decrypts ciphertext and never runs an ``exec:`` command;
* the field-level ``<field>_action`` write protocol (keep / replace / clear)
  with old-client compatibility rules: a missing action combined with a
  missing / empty / mask value, or a value that exactly matches the stored
  declaration, keeps the stored value.

This module must stay importable by the Front control-plane process
(``server/control/config_service.py`` never imports ``common.config``), so
it depends on nothing beyond the standard library and lazy stdlib-adjacent
imports.
"""

from __future__ import annotations

import re
from typing import Any

# Fixed external placeholder for a configured credential. Never contains the
# first/last characters, ciphertext, an environment variable expression, a
# command reference or a nested auth header value.
CREDENTIAL_MASK = "****"

# Masks previously shown by older exits. A write carrying one of these exact
# values (never "contains an asterisk") means "unchanged" for old clients.
LEGACY_CREDENTIAL_MASKS = frozenset({"****", "******"})

# Config-panel param keys with credential semantics. Keys outside this set
# are never projected and never batch-encrypted by name heuristics.
CONFIG_CREDENTIAL_FIELDS = frozenset(
    {
        "api_key",
        "video_api_key",
        "video_gen_api_key",
        "visual_gen_api_key",
        "music_gen_api_key",
        "audio_api_key",
        "vision_api_key",
        "asr_api_key",
        "embed_api_key",
        "jina_api_key",
        "bocha_api_key",
        "serper_api_key",
        "perplexity_api_key",
        "email_token",
        "github_token",
        "teamskills_user_token",
        "teamskills_system_token",
        "jev_openrouter_api_key",
        "jev_typesafe_api_key",
        "jev_custom_api_key",
        "auto_harness_gitcode_access_token",
    }
)

# Business identifiers that are NOT credentials and always stay plaintext.
CONFIG_BUSINESS_IDENTIFIER_FIELDS = frozenset(
    {
        "video_vendor_key",
        "audio_vendor_key",
        "vision_vendor_key",
        "agent_key",
    }
)

# Model-entry fields with credential semantics (``model_client_config`` level).
MODEL_CREDENTIAL_FIELDS = frozenset({"api_key"})

# ``custom_headers`` names whose values are credentials regardless of how
# they are stored (matched case-insensitively).
CREDENTIAL_HEADER_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api-key",
        "x-auth-token",
        "x-access-token",
        "x-goog-api-key",
        "cookie",
        "token",
    }
)

CREDENTIAL_ACTIONS = frozenset({"keep", "replace", "clear"})
ACTION_FIELD_SUFFIX = "_action"

# Field-name hint for keys that look credential-like but are not classified.
# Unclassified keys never enter a public response (fail closed).
_CREDENTIAL_HINT_RE = re.compile(r"api_key|token", re.IGNORECASE)


class CredentialFieldError(ValueError):
    """Field-level credential write error carrying a localizable detail key.

    ``detail_key`` is a frontend i18n key (zh+en); ``detail_params`` carries
    interpolation values for diagnostics only and must never embed the
    credential value itself.
    """

    def __init__(
        self,
        message: str,
        *,
        field: str,
        detail_key: str,
        detail_params: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.field = field
        self.detail_key = detail_key
        self.detail_params = dict(detail_params or {})


def credential_error_payload(exc: Exception) -> dict[str, Any] | None:
    """RPC error payload carrying ``detail_key`` / ``detail_params``, or None."""
    if isinstance(exc, CredentialFieldError):
        return {
            "detail_key": exc.detail_key,
            "detail_params": dict(exc.detail_params),
        }
    return None


def is_credential_config_field(key: str) -> bool:
    """Whether the config-panel param key has credential semantics."""
    return str(key) in CONFIG_CREDENTIAL_FIELDS


def is_credential_param_key(key: str) -> bool:
    """Whether the key is a credential field or its ``<field>_action`` pair."""
    text = str(key)
    if is_credential_config_field(text):
        return True
    return text.endswith(ACTION_FIELD_SUFFIX) and is_credential_config_field(
        text[: -len(ACTION_FIELD_SUFFIX)]
    )


def is_business_identifier_field(key: str) -> bool:
    """Whether the key is a business identifier that always stays plaintext."""
    return str(key) in CONFIG_BUSINESS_IDENTIFIER_FIELDS


def is_unclassified_credential_field(key: str) -> bool:
    """Whether the key hints at a credential but is not classified.

    Unclassified credential-like keys must never be echoed to a caller.
    """
    text = str(key)
    if text.endswith("_context_window_tokens"):
        # Numeric context-window business fields (audio/video/vision/...);
        # mirrors the write-path exclusion in encrypt_config_params.
        return False
    return (
        not is_credential_config_field(text)
        and not is_business_identifier_field(text)
        and bool(_CREDENTIAL_HINT_RE.search(text))
    )


def is_credential_header_name(name: str) -> bool:
    """Whether a ``custom_headers`` name carries a credential value."""
    return str(name).strip().lower() in CREDENTIAL_HEADER_NAMES


def credential_configured(raw: Any) -> bool:
    """Whether a stored credential declaration exists (never validates it)."""
    return bool(str(raw or "").strip())


def credential_is_reference(raw: Any) -> bool:
    """Whether the stored declaration is an ``exec:`` command reference."""
    from jiuwenswarm.common.credentials.resolver import is_reference

    return is_reference(str(raw or ""))


def project_credential(raw: Any) -> dict[str, Any]:
    """External display projection of one stored credential declaration.

    Returns ``{"value", "configured", "is_reference", "available"}``:
    ``value`` is ``""`` (unconfigured) or the fixed mask; ``configured``
    reports the saved declaration (not a successful validation);
    ``is_reference`` reports an ``exec:`` declaration. The projection never
    decrypts ciphertext and never runs an external command. ``available`` is
    False only when the projection itself failed — callers must omit the
    value and mark the status unavailable instead of falling back to raw
    data.
    """
    text = str(raw or "")
    configured = bool(text.strip())
    is_reference = False
    available = True
    if configured:
        try:
            is_reference = credential_is_reference(text)
        except Exception:  # noqa: BLE001
            available = False
    return {
        "value": CREDENTIAL_MASK if configured and available else "",
        "configured": configured and available,
        "is_reference": is_reference and available,
        "available": available,
    }


def project_custom_headers(
    headers: dict[str, Any],
    *,
    reference_names: set[str] | None = None,
) -> dict[str, str]:
    """Mask credential values inside a resolved ``custom_headers`` mapping.

    A header value is masked when its name is an ``exec:`` reference name or
    a known credential header name; other custom headers keep their resolved
    display value. Returns a plain JSON-safe dict (never the internal object).
    """
    refs = reference_names or set()
    projected: dict[str, str] = {}
    for name, value in headers.items():
        if not isinstance(name, str):
            continue
        if name in refs or is_credential_header_name(name):
            projected[name] = CREDENTIAL_MASK if credential_configured(value) else ""
        else:
            projected[name] = str(value if value is not None else "")
    return projected


def apply_config_panel_projection(payload: dict[str, Any]) -> None:
    """Mask credential fields of a config-panel payload, in place.

    Classified credential fields get the masked display value plus
    ``<field>_credential_configured`` / ``<field>_credential_is_reference``
    status keys. Business identifiers stay plaintext. Unclassified
    credential-like keys are dropped (fail closed). On a projection failure
    the value is omitted and the status is marked unavailable — never a
    fallback to the raw value.
    """
    for key in list(payload.keys()):
        if is_business_identifier_field(key):
            continue
        if not is_credential_config_field(key):
            if is_unclassified_credential_field(key):
                payload.pop(key)
            continue
        projection = project_credential(payload.get(key))
        if not projection["available"]:
            payload.pop(key)
            payload[f"{key}_credential_configured"] = "false"
            payload[f"{key}_credential_is_reference"] = "false"
            payload[f"{key}_credential_available"] = "false"
            continue
        payload[key] = projection["value"]
        payload[f"{key}_credential_configured"] = (
            "true" if projection["configured"] else "false"
        )
        payload[f"{key}_credential_is_reference"] = (
            "true" if projection["is_reference"] else "false"
        )


def normalize_credential_action(raw: Any, *, field: str) -> str:
    """Validate a ``<field>_action`` value and return the canonical action."""
    action = str(raw or "").strip().lower()
    if action not in CREDENTIAL_ACTIONS:
        raise CredentialFieldError(
            f"{field}_action must be one of: {sorted(CREDENTIAL_ACTIONS)}",
            field=field,
            detail_key="config.errors.credentialActionInvalid",
            detail_params={"field": field, "action": str(raw)},
        )
    return action


def resolve_credential_param_writes(
    params: dict[str, Any],
    stored_values: dict[str, str],
    *,
    stored_matches: Any,
) -> dict[str, Any]:
    """Consume field-level credential actions from a flat config payload.

    ``params`` maps config-panel param keys to submitted values;
    ``stored_values`` maps the same keys to their currently stored raw
    declarations; ``stored_matches(stored, incoming)`` decides whether an
    incoming value exactly re-states the stored declaration (including its
    in-process identity form, e.g. ciphertext echoed back as decrypted
    plaintext by older TUI surfaces).

    Returns the filtered params ready for the generic write path:
    ``keep`` drops the field, ``clear`` rewrites it as an empty string (the
    generic path persists an empty value as a cleared declaration),
    ``replace`` keeps the non-empty new value, and action fields themselves
    never survive. Old clients without actions keep their declaration when
    the value is missing / empty / a mask / an exact stored match, and
    replace it otherwise.
    """
    remaining = dict(params)
    cleared: set[str] = set()
    for key in list(remaining.keys()):
        if not (
            key.endswith(ACTION_FIELD_SUFFIX)
            and is_credential_config_field(key[: -len(ACTION_FIELD_SUFFIX)])
        ):
            continue
        field = key[: -len(ACTION_FIELD_SUFFIX)]
        action = normalize_credential_action(remaining[key], field=field)
        del remaining[key]
        value = remaining.get(field)
        text = "" if value is None else str(value).strip()
        if action == "keep":
            if text and text not in LEGACY_CREDENTIAL_MASKS:
                raise CredentialFieldError(
                    f"{field}_action is 'keep' but a new value was provided",
                    field=field,
                    detail_key="config.errors.credentialActionValueConflict",
                    detail_params={"field": field},
                )
            remaining.pop(field, None)
        elif action == "replace":
            if not text or text in LEGACY_CREDENTIAL_MASKS:
                raise CredentialFieldError(
                    f"{field}_action is 'replace' but no new credential value was provided",
                    field=field,
                    detail_key="config.errors.credentialRequired",
                    detail_params={"field": field},
                )
        else:  # clear
            remaining[field] = ""
            cleared.add(field)
    for field in list(remaining.keys()):
        if field in cleared:
            # An explicit clear must survive the old-client keep rules below.
            continue
        if not is_credential_config_field(field):
            continue
        value = remaining[field]
        text = "" if value is None else str(value).strip()
        stored = str(stored_values.get(field) or "")
        unchanged = text in LEGACY_CREDENTIAL_MASKS or (stored and stored_matches(stored, text))
        if not text or unchanged:
            # Old-client compatibility: the declaration is unchanged.
            del remaining[field]
    return remaining


def stored_credential_env_values(
    env_map: dict[str, str],
    param_keys: Any,
) -> dict[str, str]:
    """Currently stored raw declarations for the given config-panel params.

    Reads the persisted ``.env`` over the process environment (writers run
    in another process, so ``os.environ`` can be stale). Values are the raw
    stored forms — ciphertext stays ciphertext; callers decide how to
    compare them.
    """
    import os

    environment = dict(os.environ)
    try:
        from dotenv import dotenv_values

        from jiuwenswarm.common.paths import get_env_file

        for key, value in dotenv_values(get_env_file(), encoding="utf-8-sig").items():
            if value is not None:
                environment[key] = value
    except OSError:
        pass
    keys = list(param_keys)
    return {
        param_key: environment.get(env_key) or ""
        for param_key, env_key in env_map.items()
        if param_key in keys
    }
