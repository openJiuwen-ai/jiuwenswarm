# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Private configuration & internal runtime constants for AgentArts Browser."""

from __future__ import annotations

import os
import re
import ssl
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, SecretStr, field_validator, model_validator

PROVIDER_NAME: Final[str] = "agentarts"
EXTENSION_ID: Final[str] = "agentarts_browser"
EXTENSION_NAME: Final[str] = "AgentArts Cloud Browser Provider"
EXTENSION_VERSION: Final[str] = "0.1.0"

# Internal runtime constants (not exposed via config/env; overridable in tests
# via manager/client constructor arguments).
AGENTARTS_SESSION_TIMEOUT_S: Final[int] = 900
UNKNOWN_CREATE_COOLDOWN_S: Final[int] = AGENTARTS_SESSION_TIMEOUT_S + 60
PREWARM_TTL_MARGIN_S: Final[int] = 120
DEFAULT_REQUEST_TIMEOUT_S: Final[float] = 30.0
DEFAULT_SHUTDOWN_TIMEOUT_S: Final[float] = 10.0
DEFAULT_REAPER_INTERVAL_S: Final[float] = 60.0
DEFAULT_DRAIN_TIMEOUT_S: Final[float] = 4.0

_ENV_ENDPOINT: Final[str] = "AGENTARTS_BROWSER_ENDPOINT"
_ENV_BROWSER_NAME: Final[str] = "AGENTARTS_BROWSER_NAME"
_ENV_API_KEY: Final[str] = "AGENTARTS_BROWSER_API_KEY"
_ENV_PREWARM_COUNT: Final[str] = "AGENTARTS_BROWSER_PREWARM_COUNT"
_ENV_MAX_SESSIONS: Final[str] = "AGENTARTS_BROWSER_MAX_SESSIONS"
_ENV_VERIFY_SSL: Final[str] = "AGENTARTS_BROWSER_VERIFY_SSL"
_ENV_SSL_CERT: Final[str] = "AGENTARTS_BROWSER_SSL_CERT"
_ENV_AUTH_HEADER_PREFIX: Final[str] = "AGENTARTS_BROWSER_AUTH_HEADER_PREFIX"

_BROWSER_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_HOSTNAME_RE = re.compile(
    r"^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?::\d{1,5})?$"
)


def _parse_bool(raw: Any, *, field_name: str) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        norm = raw.strip().lower()
        if norm in {"1", "true", "yes", "on"}:
            return True
        if norm in {"0", "false", "no", "off"}:
            return False
    raise ValueError(f"{field_name} must be a boolean")


class AgentArtsBrowserConfig(BaseModel):
    """Strongly validated plugin config, constructed only during ``start()``."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    endpoint: str
    browser_name: str
    api_key: SecretStr
    prewarm_count: int = 0
    max_sessions: int = -1
    verify_ssl: bool = True
    ssl_cert: str = ""
    auth_header_prefix: str = "Bearer "

    @field_validator("endpoint", mode="before")
    @classmethod
    def _validate_endpoint(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("endpoint must be a non-empty string")
        text = value.strip()
        if text.startswith("https://"):
            text = text[len("https://") :]
        elif "://" in text:
            raise ValueError("endpoint must be a hostname or https:// URL")
        text = text.rstrip("/")
        if not text or "/" in text or "?" in text or "#" in text:
            raise ValueError("endpoint must be a bare host[:port] without path")
        if not _HOSTNAME_RE.match(text):
            raise ValueError("endpoint is not a valid hostname[:port]")
        if ":" in text:
            port_str = text.rsplit(":", 1)[1]
            port = int(port_str)
            if port < 1 or port > 65535:
                raise ValueError("endpoint port must be between 1 and 65535")
        return text

    @field_validator("browser_name", mode="before")
    @classmethod
    def _validate_browser_name(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("browser_name must be a non-empty string")
        text = value.strip()
        if not _BROWSER_NAME_RE.match(text):
            raise ValueError("browser_name must match ^[A-Za-z0-9_.-]{1,128}$")
        return text

    @field_validator("api_key", mode="before")
    @classmethod
    def _validate_api_key(cls, value: Any) -> SecretStr:
        if isinstance(value, SecretStr):
            raw = value.get_secret_value()
        elif isinstance(value, str):
            raw = value
        else:
            raise ValueError("api_key must be a non-empty string")
        text = raw.strip()
        if not text:
            raise ValueError("api_key must be non-empty")
        return SecretStr(text)

    @field_validator("prewarm_count", mode="before")
    @classmethod
    def _validate_prewarm_count(cls, value: Any) -> int:
        if isinstance(value, bool):
            raise ValueError("prewarm_count must be an integer >= 0")
        parsed = int(value)
        if parsed < 0:
            raise ValueError("prewarm_count must be >= 0")
        return parsed

    @field_validator("max_sessions", mode="before")
    @classmethod
    def _validate_max_sessions(cls, value: Any) -> int:
        if isinstance(value, bool):
            raise ValueError("max_sessions must be -1 or >= 1")
        parsed = int(value)
        if parsed != -1 and parsed < 1:
            raise ValueError("max_sessions must be -1 or >= 1")
        return parsed

    @field_validator("verify_ssl", mode="before")
    @classmethod
    def _validate_verify_ssl(cls, value: Any) -> bool:
        return _parse_bool(value, field_name="verify_ssl")

    @field_validator("ssl_cert", mode="before")
    @classmethod
    def _validate_ssl_cert(cls, value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("ssl_cert must be a file path string")
        text = value.strip()
        if not text:
            return ""
        cert_path = Path(text)
        if not cert_path.exists():
            raise ValueError("ssl_cert path does not exist")
        if not cert_path.is_file():
            raise ValueError("ssl_cert must point to a regular file, not a directory")
        try:
            with cert_path.open("rb") as fh:
                fh.read(1)
        except OSError as exc:
            raise ValueError("ssl_cert file is not readable") from exc
        return str(cert_path)

    @model_validator(mode="after")
    def _validate_cross_fields(self) -> AgentArtsBrowserConfig:
        if self.max_sessions > 0 and self.prewarm_count > self.max_sessions:
            raise ValueError(
                f"prewarm_count ({self.prewarm_count}) cannot exceed "
                f"max_sessions ({self.max_sessions})"
            )
        return self

    def build_auth_header_value(self) -> str:
        """Assemble the ``Authorization`` header value without logging it."""
        return f"{self.auth_header_prefix}{self.api_key.get_secret_value()}"

    def __repr__(self) -> str:
        return (
            f"AgentArtsBrowserConfig(endpoint={self.endpoint!r}, "
            f"browser_name={self.browser_name!r}, api_key='***', "
            f"prewarm_count={self.prewarm_count}, "
            f"max_sessions={self.max_sessions}, "
            f"verify_ssl={self.verify_ssl}, "
            f"ssl_cert_set={bool(self.ssl_cert)})"
        )

    __str__ = __repr__


def resolve_agentarts_config(
    opaque_cfg: Mapping[str, Any] | None = None,
) -> AgentArtsBrowserConfig:
    """Merge ``AGENTARTS_BROWSER_*`` env vars over ``opaque_cfg`` and validate."""
    merged: dict[str, Any] = dict(opaque_cfg or {})

    env_overrides: tuple[tuple[str, str], ...] = (
        ("endpoint", _ENV_ENDPOINT),
        ("browser_name", _ENV_BROWSER_NAME),
        ("api_key", _ENV_API_KEY),
        ("prewarm_count", _ENV_PREWARM_COUNT),
        ("max_sessions", _ENV_MAX_SESSIONS),
        ("verify_ssl", _ENV_VERIFY_SSL),
        ("ssl_cert", _ENV_SSL_CERT),
    )
    for field_name, env_key in env_overrides:
        raw = os.getenv(env_key)
        if raw is not None and raw.strip() != "":
            merged[field_name] = raw.strip()

    # Debug safety valve: explicit empty string is honored to omit prefix.
    if _ENV_AUTH_HEADER_PREFIX in os.environ:
        merged["auth_header_prefix"] = os.environ[_ENV_AUTH_HEADER_PREFIX]

    return AgentArtsBrowserConfig.model_validate(merged)


def build_tls_verify(config: AgentArtsBrowserConfig) -> ssl.SSLContext | bool:
    """Build ``verify`` argument for ``httpx.AsyncClient`` (zero deprecation)."""
    if config.ssl_cert:
        return ssl.create_default_context(cafile=config.ssl_cert)
    return config.verify_ssl


def build_mcp_tls_env(config: AgentArtsBrowserConfig) -> dict[str, str]:
    """Build per-task MCP subprocess TLS env without touching ``os.environ``."""
    if config.ssl_cert:
        return {"NODE_EXTRA_CA_CERTS": config.ssl_cert}
    if not config.verify_ssl:
        return {"NODE_TLS_REJECT_UNAUTHORIZED": "0"}
    return {}


__all__ = [
    "AGENTARTS_SESSION_TIMEOUT_S",
    "AgentArtsBrowserConfig",
    "DEFAULT_DRAIN_TIMEOUT_S",
    "DEFAULT_REAPER_INTERVAL_S",
    "DEFAULT_REQUEST_TIMEOUT_S",
    "DEFAULT_SHUTDOWN_TIMEOUT_S",
    "EXTENSION_ID",
    "EXTENSION_NAME",
    "EXTENSION_VERSION",
    "PREWARM_TTL_MARGIN_S",
    "PROVIDER_NAME",
    "UNKNOWN_CREATE_COOLDOWN_S",
    "build_mcp_tls_env",
    "build_tls_verify",
    "resolve_agentarts_config",
]
