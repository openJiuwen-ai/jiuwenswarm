"""JiuwenSwarm's in-process owner of the embedded PersonalContext runtime.

The Host owns the configuration file and Core lifecycle, and delegates Context
queries to Core.  It does not expose a transport, create a second service
object, or read any Context file itself.
"""

from __future__ import annotations

import asyncio
import contextlib
from copy import deepcopy
import os
from pathlib import Path
import logging
import stat
import sys
import tempfile
from collections.abc import Awaitable, Callable
from threading import Lock
from typing import Any, NoReturn, cast

import httpx
import yaml

from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig
from openjiuwen.harness.personal_context import PersonalContext
from jiuwenswarm.server.personal_context import maintenance_control

from jiuwenswarm.common.config import get_config, get_default_models
from jiuwenswarm.common.model_retry import build_model_anomaly_detection_rail
from jiuwenswarm.server.personal_context.local_audio import make_local_audio_transcriber
from jiuwenswarm.common.multimodal_models import MultimodalError
from jiuwenswarm.server.personal_context.model_config import compile_model_entry
from jiuwenswarm.server.personal_context.vision_config import (
    native_image_support,
    resolve_vision_reference,
    validate_vision_model,
)
from jiuwenswarm.server.runtime.model_transport import build_runtime_model
from jiuwenswarm.server.personal_context.error_messages import (
    localize_error,
    localize_payload,
    log_error,
)

_LOGGER = logging.getLogger(__name__)
_missing_audio_setter_reported = False
_missing_audio_setter_lock = Lock()


_CONFIG_FILENAME = "personal_context.yaml"
_MAX_CONFIG_BYTES = 4 * 1024 * 1024
_STOP_TIMEOUT_SECONDS = 60.0
_PAT_VALIDATION_TIMEOUT_SECONDS = 15.0
_MAX_PAT_RESPONSE_BYTES = 1024 * 1024
_REPOSITORY_PAT_FIELDS = {"github": "token", "gitcode": "pat"}
_REPOSITORY_USER_URLS = {
    "github": "https://api.github.com/user",
    "gitcode": "https://api.gitcode.com/api/v5/user",
}


def _directory_capacity_defaults() -> tuple[int, int]:
    fields = PersonalContext.Config.model_fields
    pages = fields["max_pages_per_directory"].default
    subdirectories = fields["max_subdirectories_per_directory"].default
    if type(pages) is not int or type(subdirectories) is not int:
        raise RuntimeError("PersonalContext directory capacity defaults are invalid")
    return pages, subdirectories


def _global_embedding_values() -> tuple[str | None, str | None, str | None]:
    try:
        config = get_config() or {}
    except Exception:
        return None, None, None
    embed = config.get("embed") if isinstance(config, dict) else None
    if not isinstance(embed, dict):
        return None, None, None
    from jiuwenswarm.agents.harness.common.memory.config import is_embed_enabled

    if not is_embed_enabled(embed):
        return None, None, None
    model = str(embed.get("embed_model") or "").strip()
    base_url = str(
        embed.get("embed_base_url") or embed.get("embed_api_base") or ""
    ).strip()
    api_key = str(embed.get("embed_api_key") or "").strip()
    return (
        (model, base_url, api_key)
        if model and base_url and api_key
        else (None, None, None)
    )


def _is_usable_model_entry(entry: object) -> bool:
    """条目是否是可用的默认模型（即能被 agent/balanced 策略实际调用）。"""

    if not isinstance(entry, dict):
        return False
    client = entry.get("model_client_config")
    request = entry.get("model_config_obj")
    if not isinstance(client, dict) or not isinstance(request, dict):
        return False
    return bool(str(client.get("model_name") or "").strip())


def _legacy_model_id(entry: dict) -> str:
    client = entry["model_client_config"]
    name = str(client["model_name"]).strip()
    provider = str(client.get("client_provider") or "").strip().casefold()
    return f"{provider}:{name}" if provider else name


def _model_entry_id(entry: dict) -> str:
    return str(entry.get("model_id") or "").strip() or _legacy_model_id(entry)


def _first_usable_model() -> tuple[int | None, str | None]:
    """返回第一个可用模型及其稳定 ID；列表为空或条目不可用时均为 None。

    环境变量兜底分支会产出一条 model_name 为空的占位条目，它无法用于智能体
    策略，因此这里按「可用」而非「存在」判断，避免默认值落到坏条目上再报错。
    """

    for index, entry in enumerate(get_default_models()):
        if _is_usable_model_entry(entry):
            return index, _model_entry_id(entry)
    return None, None


def _first_usable_model_index() -> int | None:
    """兼容旧调用点的第一个可用模型下标。"""

    return _first_usable_model()[0]


def _reconcile_model_selection(stored: dict[str, object], models: list[dict]) -> dict | None:
    """Resolve one snapshot, preserving explicit choices and upgrading old name-based references."""
    candidates = [(index, entry) for index, entry in enumerate(models) if _is_usable_model_entry(entry)]
    if not candidates:
        stored["model_index"] = stored["model_id"] = None
        if stored.get("strategy_profile") in {"balanced", "agent"}:
            stored["strategy_profile"] = "rules"
        return None
    saved_id = stored.get("model_id")
    if saved_id is not None:
        matches = [(i, entry) for i, entry in candidates if str(entry.get("model_id") or "").strip() == saved_id]
        if not matches:
            matches = [(i, entry) for i, entry in candidates if _legacy_model_id(entry) == saved_id]
        candidates = matches or candidates[:1]
    saved_index = stored.get("model_index")
    index, entry = next(
        (item for item in candidates if type(saved_index) is int and item[0] == saved_index), candidates[0],
    )
    stored["model_index"], stored["model_id"] = index, _model_entry_id(entry)
    return entry


def _default_strategy_and_model() -> tuple[str, int | None, str | None]:
    """默认采集策略与模型：有可用模型则默认第一个模型走智能体，否则模型置空并回退规则模式。

    agent/balanced 策略强依赖模型（Core 校验要求 model_client 与 model_request 同时提供），
    因此无可用模型时只能回退 rules——否则首次启用会直接抛 invalid configuration。
    """

    model_index, model_id = _first_usable_model()
    if model_index is None:
        return "rules", None, None
    return "agent", model_index, model_id


def _initial_stored_config(*, collection_enabled: bool) -> dict[str, object]:
    max_pages, max_subdirectories = _directory_capacity_defaults()
    strategy_profile, model_index, model_id = _default_strategy_and_model()
    return {
        "master_enabled": collection_enabled,
        "collection_enabled": collection_enabled,
        "agent_use_enabled": False,
        "strategy_profile": strategy_profile,
        "max_context_size_mb": 50,
        "max_pages_per_directory": max_pages,
        "max_subdirectories_per_directory": max_subdirectories,
        "fetch_services": [],
        "model_index": model_index,
        "model_id": model_id,
        "provider_credentials": {},
    }


def _unconfigured_projection() -> dict[str, object]:
    max_pages, max_subdirectories = _directory_capacity_defaults()
    strategy_profile, model_index, model_id = _default_strategy_and_model()
    return {
        "configured": False,
        "host_platform": sys.platform,
        "master_enabled": True,
        "collection_enabled": True,
        "agent_use_enabled": False,
        "strategy_profile": strategy_profile,
        "max_context_size_mb": 50,
        "max_pages_per_directory": max_pages,
        "max_subdirectories_per_directory": max_subdirectories,
        "model_index": model_index,
        "model_id": model_id,
        "fetch_services": [],
    }


def _host_error(
    message: str,
    *,
    status_name: str = "CONTEXT_PROACTIVE_CONFIG_INVALID",
    cause: BaseException | None = None,
    reason: str | None = None,
) -> PersonalContext.Error:
    """Create the existing Core error type without adding a Host exception."""

    if cause is not None:
        log_error(cause)

    # PersonalContext.Config.from_dict() is the Core's public error-construction boundary.
    # Deliberately use it instead of importing another Core error class here:
    # the JiuwenSwarm side has exactly one Core import, PersonalContext.
    try:
        PersonalContext.Config.from_dict({})
    except PersonalContext.Error as baseline:
        # Core intentionally keeps PersonalContext-owned status values behind the single
        # PersonalContext import; this Host compatibility bridge therefore uses its
        # protected resolver without importing a second Core symbol.
        status = PersonalContext._status_for_name(status_name)  # pylint: disable=protected-access
        error = type(baseline)(status, msg=message, cause=cause)
        error.pcs_reason = reason
        return error
    return PersonalContext.Error(PersonalContext.Error.status, msg=message, cause=cause)


def _raise_host_error(
    message: str,
    *,
    status_name: str = "CONTEXT_PROACTIVE_CONFIG_INVALID",
    cause: BaseException | None = None,
    reason: str | None = None,
) -> NoReturn:
    raise _host_error(
        message, status_name=status_name, cause=cause, reason=reason
    ) from None


def _as_host_error(
    exc: BaseException,
    message: str,
    *,
    status_name: str = "CONTEXT_PROACTIVE_STATE_INVALID",
    reason: str | None = None,
) -> PersonalContext.Error:
    if isinstance(exc, PersonalContext.Error):
        return exc
    return _host_error(message, status_name=status_name, cause=exc, reason=reason)


def _validate_service_integers(service: dict[str, object]) -> None:
    for field in ("interval_seconds", "max_items_per_run"):
        if field not in service or (
            field == "max_items_per_run" and service[field] is None
        ):
            continue
        value = service[field]
        if type(value) not in (int, float) or value <= 0 or value % 1 != 0:
            _raise_host_error(
                f"{field} must be a positive integer", reason="positive_integer"
            )


def _reject_symlink_chain(path: Path) -> None:
    current = path
    while True:
        if current.is_symlink():
            _raise_host_error(
                "PersonalContext configuration path must not traverse a symlink",
                reason="config_file_error",
                status_name="CONTEXT_PROACTIVE_FILE_EXECUTION_ERROR",
            )
        parent = current.parent
        if parent == current:
            return
        current = parent


def _serialize_config(config: dict[str, object]) -> bytes:
    try:
        text = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
        payload = text.encode("utf-8")
        if len(payload) > _MAX_CONFIG_BYTES:
            _raise_host_error(
                "PersonalContext configuration exceeds the 4 MiB limit",
                reason="config_file_error",
            )
        return payload
    except PersonalContext.Error:
        raise
    except Exception as exc:
        _raise_host_error(
            "PersonalContext configuration could not be serialized",
            reason="config_file_error",
            cause=exc,
        )


def _stage_yaml(path: Path, payload: bytes) -> Path:
    temporary: Path | None = None
    try:
        _reject_symlink_chain(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        with contextlib.suppress(OSError):
            os.chmod(temporary, 0o600)
        return temporary
    except PersonalContext.Error:
        if temporary is not None:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()
        raise
    except Exception as exc:
        if temporary is not None:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()
        _raise_host_error(
            "PersonalContext configuration temporary file could not be written",
            reason="config_file_error",
            status_name="CONTEXT_PROACTIVE_FILE_EXECUTION_ERROR",
            cause=exc,
        )


def _replace_yaml(temporary: Path, path: Path) -> None:
    try:
        _reject_symlink_chain(path)
        os.replace(temporary, path)
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
    except PersonalContext.Error:
        raise
    except Exception as exc:
        _raise_host_error(
            "PersonalContext configuration file could not be replaced",
            reason="config_file_error",
            status_name="CONTEXT_PROACTIVE_FILE_EXECUTION_ERROR",
            cause=exc,
        )


def _cleanup_temporary(path: Path | None) -> None:
    if path is not None:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()


def _publish_yaml(path: Path, payload: bytes) -> None:
    temporary = _stage_yaml(path, payload)
    try:
        _replace_yaml(temporary, path)
    finally:
        _cleanup_temporary(temporary)


def _read_yaml(path: Path) -> dict[str, object] | None:
    try:
        _reject_symlink_chain(path)
        try:
            with path.open("rb") as handle:
                opened = os.fstat(handle.fileno())
                if not stat.S_ISREG(opened.st_mode):
                    _raise_host_error(
                        "PersonalContext configuration path is not a file",
                        reason="config_file_error",
                        status_name="CONTEXT_PROACTIVE_FILE_EXECUTION_ERROR",
                    )
                payload = handle.read(_MAX_CONFIG_BYTES + 1)
            if len(payload) > _MAX_CONFIG_BYTES:
                _raise_host_error(
                    "PersonalContext configuration exceeds the 4 MiB limit",
                    reason="config_file_error",
                )
            text = payload.decode("utf-8")
        except FileNotFoundError:
            return None
        except PersonalContext.Error:
            raise
        except Exception as exc:
            _raise_host_error(
                "PersonalContext configuration YAML could not be read",
                status_name="CONTEXT_PROACTIVE_FILE_EXECUTION_ERROR",
                cause=exc,
            )
        try:
            loaded = yaml.safe_load(text)
        except Exception as exc:
            _raise_host_error(
                "PersonalContext configuration YAML is invalid", cause=exc
            )
        if not isinstance(loaded, dict):
            _raise_host_error(
                "PersonalContext configuration YAML must contain an object"
            )
        return loaded
    except PersonalContext.Error:
        raise
    except Exception as exc:
        _raise_host_error(
            "PersonalContext configuration YAML could not be read", cause=exc
        )


def _is_runtime_active(status: object) -> bool:
    return getattr(status, "state", None) in {"STARTING", "RUNNING"}


def _has_active_fetch(status: object, *, service_id: str | None = None) -> bool:
    """Whether a fetch round is actively running (not merely auto-collection enabled).

    ``fetch_service_states`` reflects the *scheduler* state (a service with
    auto-collection enabled stays ``RUNNING`` even between rounds), so it must not
    gate config changes. The actual "is collecting right now" signal is
    ``fetch_run_progress[*].run_state`` in ``{"running", "stopping"}``.
    """

    progress = getattr(status, "fetch_run_progress", None)
    if not isinstance(progress, dict):
        return False
    for sid, record in progress.items():
        if service_id is not None and sid != service_id:
            continue
        if isinstance(record, dict) and record.get("run_state") in {
            "running",
            "stopping",
        }:
            return True
    return False


def _model_configs_for_entry(
    entry: dict, swarm_config: dict[str, Any],
) -> tuple[ModelClientConfig, ModelRequestConfig]:
    try:
        client, config = compile_model_entry(entry, swarm_config)
    except Exception:
        # Provider validation errors may contain credentials from the model entry.
        _raise_host_error("selected JiuwenSwarm model is invalid", reason="model_invalid")
    return client, config


def _normalize_provider_credentials(value: object) -> dict[str, dict[str, str]]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        _raise_host_error(
            "provider_credentials must be an object", reason="parameter_invalid"
        )
    unknown = set(value) - set(_REPOSITORY_PAT_FIELDS)
    if unknown:
        _raise_host_error(
            "provider_credentials contains an unsupported provider",
            reason="parameter_invalid",
        )
    normalized: dict[str, dict[str, str]] = {}
    for provider, raw_credentials in value.items():
        if not isinstance(raw_credentials, dict):
            _raise_host_error(
                f"{provider} provider credentials must be an object",
                reason="credentials_invalid",
            )
        field = _REPOSITORY_PAT_FIELDS[provider]
        if set(raw_credentials) != {field}:
            _raise_host_error(
                f"{provider} provider credentials must contain only {field}",
                reason="credentials_invalid",
            )
        secret = raw_credentials[field]
        if not isinstance(secret, str) or not secret.strip():
            _raise_host_error(
                f"{provider} provider credential must be a non-empty string",
                reason="credentials_invalid",
            )
        normalized[provider] = {field: secret.strip()}
    return normalized


def _project_service(service: dict[str, object]) -> dict[str, object]:
    projected = deepcopy(service)
    projected.pop("credentials", None)
    return projected


def _build_core_config(
    stored: dict[str, object], model_entry: dict | None, swarm_config: dict[str, Any],
    models: list, *, selected_vision: dict[str, object] | None = None,
) -> PersonalContext.Config:
    raw = deepcopy(stored)
    raw.pop("provider_credentials", None)
    # 总开关是 Host 侧 UI 状态，Core 配置不感知（extra=forbid）
    raw.pop("master_enabled", None)
    for field in maintenance_control.FIELDS:
        raw.pop(field, None)
    raw.pop("model_index", None)
    raw.pop("model_id", None)
    raw.pop("model_client", None)
    raw.pop("model_request", None)
    reference = raw.pop("vision_model_ref", None)
    raw.pop("vision_model_config", None)
    raw.pop("vision_model_client", None)
    raw.pop("vision_model_request", None)
    raw["native_image_support"] = False
    if raw.get("vision_mode", "auto") != "off" and raw.get("strategy_profile") != "rules":
        try:
            selected = deepcopy(selected_vision if selected_vision is not None else resolve_vision_reference(
                reference, swarm_config=swarm_config, models=models,
            ))
            if selected is not None:
                raw["vision_model_client"] = selected.pop("model_client", None)
                raw["vision_model_request"] = selected.pop("model_request", None)
            raw["vision_model_config"] = selected
        except MultimodalError:
            # A deleted catalogue entry must not break existing text collection.
            raw["vision_model_config"] = None
    try:
        if model_entry is not None:
            client, request = _model_configs_for_entry(model_entry, swarm_config)
            raw["model_client"], raw["model_request"] = client, request
            raw["native_image_support"] = native_image_support(
                client.model_dump(), request.model_dump(by_alias=True), swarm_config,
            )
        return PersonalContext.Config.from_dict(raw)
    except PersonalContext.Error:
        raise
    except Exception as exc:
        _raise_host_error("PersonalContext configuration is invalid", cause=exc)


def _semantic_config_dump(config: PersonalContext.Config) -> dict[str, object]:
    """可比较的配置快照：剔除每次构造都会变的 Core 自动生成字段。"""

    dumped = config.model_dump(mode="json", by_alias=True)
    for name in ("model_client", "vision_model_client"):
        client = dumped.get(name)
        if isinstance(client, dict):
            # Core generates client IDs when rebuilding the same settings.
            client.pop("client_id", None)
    return dumped


def _configs_equivalent(
    left: PersonalContext.Config, right: PersonalContext.Config
) -> bool:
    """两份 Core 配置语义是否一致（忽略 volatile 的自动生成字段）。

    直接比较对象时，只要配置里带 model_client 就永远不等，会让幂等快路径失效，
    于是每次写配置都会走一遍 deactivate → set → activate 重启运行时。
    """

    if left == right:
        return True
    return _semantic_config_dump(left) == _semantic_config_dump(right)


def _preserve_vision_snapshot(
    candidate: PersonalContext.Config, current: PersonalContext.Config,
) -> PersonalContext.Config:
    """Keep optional vision changes out of unrelated live updates."""
    return candidate.model_copy(update={
        "vision_mode": current.vision_mode,
        "native_image_support": current.native_image_support,
        "vision_model_config": deepcopy(current.vision_model_config),
        "vision_model_client": deepcopy(current.vision_model_client),
        "vision_model_request": deepcopy(current.vision_model_request),
    })


def _prepare_stored_config(
    config: dict[str, object], *, selected_model_index: int | None = None,
    selected_vision: dict[str, object] | None = None, swarm_config: dict | None = None,
) -> tuple[dict[str, object], PersonalContext.Config]:
    if not isinstance(config, dict):
        _raise_host_error("PersonalContext configuration must be an object")
    stored = deepcopy(config)
    stored.pop("model_client", None)
    stored.pop("model_request", None)
    stored.pop("vision_model_config", None)
    stored.pop("vision_model_client", None)
    stored.pop("vision_model_request", None)
    stored.pop("native_image_support", None)
    provider_credentials = _normalize_provider_credentials(
        stored.pop("provider_credentials", {})
    )
    # 模型不可用时先归一化，再交给 Core 校验；否则会整份配置判为非法。
    if swarm_config is None:
        swarm_config = get_config()
    models = get_default_models(swarm_config)
    if selected_model_index is not None:
        if selected_model_index >= len(models) or not _is_usable_model_entry(models[selected_model_index]):
            _raise_host_error("selected JiuwenSwarm model no longer exists", reason="model_invalid")
        stored["model_index"] = selected_model_index
        stored["model_id"] = _model_entry_id(models[selected_model_index])
    entry = _reconcile_model_selection(stored, models)
    candidate = _build_core_config(stored, entry, swarm_config, models, selected_vision=selected_vision)
    normalized = candidate.model_dump(mode="json", by_alias=True)
    normalized.pop("model_client", None)
    normalized.pop("model_request", None)
    normalized.pop("vision_model_config", None)
    normalized.pop("vision_model_client", None)
    normalized.pop("vision_model_request", None)
    normalized.pop("native_image_support", None)
    normalized["vision_model_ref"] = stored.get("vision_model_ref") or None
    # 旧配置无 master_enabled 时按子开关补齐默认，落盘始终携带总开关字段
    normalized["master_enabled"] = bool(
        stored.get("master_enabled", stored.get("collection_enabled", False) or stored.get("agent_use_enabled", False))
    )
    if "model_index" in stored:
        normalized["model_index"] = stored["model_index"]
    normalized["model_id"] = stored.get("model_id")
    normalized["provider_credentials"] = provider_credentials
    try:
        normalized.update(maintenance_control.options(stored, profile=candidate.strategy_profile))
    except ValueError as exc:
        _raise_host_error(str(exc), reason="parameter_invalid")
    return normalized, candidate


def _repository_authorization_result(
    provider: str,
    state: str,
    *,
    account: dict[str, str] | None = None,
    error: str | None = None,
) -> dict[str, object]:
    return {
        "provider": provider,
        "state": state,
        "account": deepcopy(account),
        "verification_url": None,
        "expires_at": None,
        "error": error,
    }


async def _validate_repository_pat(provider: str, secret: str) -> dict[str, str]:
    url = _REPOSITORY_USER_URLS.get(provider)
    if url is None:
        _raise_host_error(
            "unsupported repository provider", reason="authorization_unsupported"
        )
    try:
        async with httpx.AsyncClient(
            timeout=_PAT_VALIDATION_TIMEOUT_SECONDS,
            follow_redirects=False,
        ) as client:
            response = await client.get(
                url,
                headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {secret}",
                },
            )
    except httpx.TimeoutException:
        _raise_host_error(
            "repository provider credential validation timed out",
            reason="authorization_failed",
        )
    except httpx.HTTPError:
        _raise_host_error(
            "repository provider credential validation request failed",
            reason="authorization_failed",
        )
    except Exception:
        _raise_host_error(
            "repository provider credential validation request failed",
            reason="authorization_failed",
        )
    if response.status_code != 200:
        _raise_host_error(
            f"repository provider credential validation returned HTTP {response.status_code}",
            reason="credentials_invalid",
        )
    content_length = response.headers.get("Content-Length")
    if content_length is not None:
        try:
            if int(content_length) > _MAX_PAT_RESPONSE_BYTES:
                _raise_host_error(
                    "repository provider credential response exceeds the size limit",
                    reason="authorization_failed",
                )
        except ValueError:
            _raise_host_error(
                "repository provider credential response has an invalid size",
                reason="authorization_failed",
            )
    content = response.content
    if len(content) > _MAX_PAT_RESPONSE_BYTES:
        _raise_host_error(
            "repository provider credential response exceeds the size limit",
            reason="authorization_failed",
        )
    try:
        payload = response.json()
    except (ValueError, TypeError):
        _raise_host_error(
            "repository provider credential response is invalid",
            reason="authorization_failed",
        )
    if not isinstance(payload, dict):
        _raise_host_error(
            "repository provider credential response is invalid",
            reason="authorization_failed",
        )
    login = payload.get("login") or payload.get("username")
    display_name = payload.get("name") or payload.get("display_name") or login
    if not isinstance(login, str) or not isinstance(display_name, str):
        _raise_host_error(
            "repository provider account response is invalid",
            reason="authorization_failed",
        )
    for value in (login, display_name):
        if (
            not value.strip()
            or len(value) > 256
            or any(ord(character) < 32 for character in value)
        ):
            _raise_host_error(
                "repository provider account response is invalid",
                reason="authorization_failed",
            )
    return {"login": login.strip(), "display_name": display_name.strip()}


async def _validate_repository_pat_for_write(
    provider: str,
    secret: str,
) -> dict[str, str]:
    try:
        return await _validate_repository_pat(provider, secret)
    except Exception as exc:
        raise _as_host_error(
            exc,
            f"{provider} credential verification failed",
            reason="credentials_invalid",
            status_name="CONTEXT_PROACTIVE_CONFIG_INVALID",
        ) from None


def _report_missing_audio_setter() -> None:
    global _missing_audio_setter_reported
    if not _LOGGER.isEnabledFor(logging.INFO):
        return
    with _missing_audio_setter_lock:
        if _missing_audio_setter_reported:
            return
        _missing_audio_setter_reported = True
    _LOGGER.info(
        "PCS local audio/video transcription is disabled: "
        "the installed Core does not support set_audio_transcriber."
    )


def _install_local_audio_transcriber(instance: object, home: Path) -> None:
    """Attach the host-owned local audio transcriber when Core supports it."""
    setter = getattr(instance, "set_audio_transcriber", None)
    if callable(setter):
        setter(make_local_audio_transcriber(home))
    else:
        _report_missing_audio_setter()


class PersonalContextHostAPI:
    """The only JiuwenSwarm API for configuring and controlling embedded PersonalContext."""

    def __init__(self, *, home: str | Path, foreground_busy: Callable[[], bool] | None = None) -> None:
        self._home = Path(home).expanduser().resolve()
        self._config_path = self._home / _CONFIG_FILENAME
        self._personal_context = PersonalContext(
            home=self._home, model_factory=build_runtime_model,
            model_retry_factory=build_model_anomaly_detection_rail,
        )
        self._bilibili_state = {
            "home": self._home, "generation": 0, "challenge": None,
            "poll_task": None, "verified": None,
        }
        self._attach_bilibili_audio()
        _install_local_audio_transcriber(self._personal_context, self._home)
        self._config: PersonalContext.Config | None = None
        self._stored_config: dict[str, object] | None = None
        self._operation_lock = asyncio.Lock()
        self._fetch_run_stop_tasks: dict[str, asyncio.Task[None]] = {}
        self._vision_selection_revision = 0
        self._maintenance_foreground_busy = foreground_busy or (lambda: False)
        self._maintenance_open = True
        # A revoked admission stays tracked until its protected disk I/O has settled.
        self._manual_maintenance_admissions: dict[asyncio.Task[dict[str, object]], bool] = {}
        self._maintenance_driver: asyncio.Task[None] | None = None
        self._maintenance_wake = asyncio.Event()
        self._refresh_error_language()

    @property
    def error_language(self) -> str:
        """The language selected when this Host was initialized or re-enabled."""
        return self._error_language

    def _attach_bilibili_audio(self) -> None:
        setter = getattr(self._personal_context, "_set_bilibili_audio_transcriber", None)
        if callable(setter):
            from functools import partial
            from jiuwenswarm.server.personal_context.bilibili_audio import configuration_key, transcribe_segment

            setter(partial(transcribe_segment, home=self._home), partial(configuration_key, home=self._home))

    def _refresh_error_language(self) -> None:
        try:
            config = get_config() or {}
            language = (
                config.get("preferred_language") if isinstance(config, dict) else None
            )
        except Exception:
            language = None
        self._error_language = "en" if language == "en" else "zh"

    def localize_error(self, error: object) -> str:
        return localize_error(error, self._error_language)

    def _maintenance_master_enabled(self) -> bool:
        return bool(self._maintenance_open and (self._stored_config or {}).get("master_enabled"))

    def _automatic_maintenance_enabled(self) -> bool:
        return self._maintenance_master_enabled() and bool((self._stored_config or {}).get("maintenance_enabled"))

    def _project_stored_config(self, stored: dict[str, object]) -> dict[str, object]:
        projected = deepcopy(stored)
        projected["host_platform"] = sys.platform
        if "master_enabled" not in projected:
            projected["master_enabled"] = bool(
                projected.get("collection_enabled") or projected.get("agent_use_enabled")
            )
        projected.pop("provider_credentials", None)
        projected.pop("vision_model_config", None)
        projected.pop("vision_model_client", None)
        projected.pop("vision_model_request", None)
        projected.pop("native_image_support", None)
        projected.setdefault("vision_mode", "auto")
        projected.setdefault("vision_model_ref", None)
        projected["maintenance_supported"] = self._maintenance_host() is not None
        services = projected.get("fetch_services", [])
        if not isinstance(services, list) or any(
            not isinstance(service, dict) for service in services
        ):
            _raise_host_error("PersonalContext fetch_services are invalid")
        projected["fetch_services"] = [_project_service(service) for service in services]
        return projected

    def _maintenance_host(self) -> Any | None:
        return maintenance_control.bind_host(self._personal_context)

    def _set_maintenance_access(self, enabled: bool) -> Any | None:
        if not enabled:
            # A request waiting on disk before shutdown must not enter a later, reopened runtime.
            for admission, revoked in self._manual_maintenance_admissions.items():
                if not revoked and not admission.done():
                    self._manual_maintenance_admissions[admission] = True
                    admission.cancel()
        maintenance = self._maintenance_host()
        if maintenance is not None:
            maintenance.set_access(
                enabled,
                automatic=self._automatic_maintenance_enabled,
                foreground_busy=self._maintenance_foreground_busy,
            )
        return maintenance

    async def _drain_revoked_maintenance(self, timeout_seconds: float) -> float:
        pending = {task for task, revoked in self._manual_maintenance_admissions.items() if revoked and not task.done()}
        if not pending:
            return timeout_seconds
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        # wait observes children without cancelling their cleanup on timeout or outer cancellation.
        _, unfinished = await asyncio.wait(pending, timeout=timeout_seconds)
        remaining = deadline - loop.time()
        if unfinished or remaining <= 0:
            _raise_host_error(
                "PersonalContext maintenance admission did not settle before shutdown",
                status_name="CONTEXT_PROACTIVE_RUNTIME_TIMEOUT",
            )
        return remaining

    def _sync_knowledge_maintenance(self) -> None:
        if self._set_maintenance_access(self._maintenance_master_enabled()) is None:
            return
        task = self._maintenance_driver
        if self._automatic_maintenance_enabled():
            if task is None or task.done():
                self._maintenance_driver = asyncio.create_task(
                    maintenance_control.supervise(
                        is_enabled=self._automatic_maintenance_enabled,
                        wake=self._maintenance_wake,
                        check_for_work=self._try_automatic_maintenance,
                    ),
                    name="personal-context-maintenance-scheduler",
                )
            else:
                self._maintenance_wake.set()
        else:
            self._maintenance_wake.set()

    async def _try_automatic_maintenance(self) -> None:
        if not self._automatic_maintenance_enabled() or self._maintenance_foreground_busy():
            return
        core = self._personal_context
        maintenance = self._maintenance_host()
        if maintenance is None or not await maintenance.automatic_due():
            return
        if core is self._personal_context and self._automatic_maintenance_enabled():
            await self._begin_knowledge_maintenance(maintenance, automatic=True)

    async def _begin_knowledge_maintenance(self, maintenance: Any, *, automatic: bool) -> dict[str, object]:
        stored = self._stored_config or {}
        options = maintenance_control.options(stored, profile=stored.get("strategy_profile"))
        status = await maintenance.start(
            max_directories=options["maintenance_max_directories"],
            max_documents=options["maintenance_max_documents"],
            automatic=automatic, foreground_busy=self._maintenance_foreground_busy,
            automation_enabled=self._automatic_maintenance_enabled,
        )
        return maintenance_control.public_status(status)

    async def start_knowledge_maintenance(self) -> dict[str, object]:
        """Manually start maintenance even when automatic collection is off."""
        if not self._maintenance_master_enabled():
            _raise_host_error("PersonalContext maintenance is disabled", reason="maintenance_disabled")
        maintenance = self._set_maintenance_access(True)
        if maintenance is None:
            _raise_host_error("Core has no knowledge maintenance capability", reason="maintenance_unavailable")
        # Optional admission performs disk I/O and must not own the Host lock
        # used to start or finish ordinary collection.
        admission = asyncio.create_task(
            self._begin_knowledge_maintenance(maintenance, automatic=False),
            name="personal-context-manual-maintenance-admission",
        )
        self._manual_maintenance_admissions[admission] = False
        try:
            try:
                result = await admission
            except asyncio.CancelledError:
                caller = asyncio.current_task()
                if not self._manual_maintenance_admissions[admission] or (caller and caller.cancelling()):
                    raise
            else:
                if not self._manual_maintenance_admissions[admission]:
                    return result
            _raise_host_error(
                "PersonalContext maintenance was disabled during admission", reason="maintenance_disabled"
            )
        finally:
            self._manual_maintenance_admissions.pop(admission)

    async def stop_knowledge_maintenance(self) -> dict[str, object]:
        maintenance = self._maintenance_host()
        if maintenance is None:
            return {"supported": False}
        return maintenance_control.public_status(await maintenance.stop())

    async def get_knowledge_maintenance_status(self) -> dict[str, object]:
        maintenance = self._maintenance_host()
        if maintenance is None:
            return {"supported": False}
        return maintenance_control.public_status(await maintenance.status())

    def _refresh_embedding_configuration(self) -> None:
        model_name, base_url, api_key = _global_embedding_values()
        # Merged Core exposes this Host-owned seam as a protected method.
        self._personal_context._set_embedding_configuration(  # pylint: disable=protected-access
            model_name=model_name,
            base_url=base_url,
            api_key=api_key,
        )

    async def _start_collection_with_embedding(self) -> None:
        self._refresh_embedding_configuration()
        await self._refresh_bilibili_audio(self._config)
        await self._personal_context.start_collection()

    async def _refresh_bilibili_audio(self, config) -> None:
        if config is None or not any(service.provider == "bilibili" for service in config.fetch_services):
            return
        from jiuwenswarm.server.personal_context.bilibili_transcription import refresh_selection

        try:
            await refresh_selection(self._home)
        except Exception:
            # Speech remains pending; optional resource disks never fail collection.
            pass

    async def configure(self, config: dict[str, object]) -> None:
        """Validate, save, and apply one complete configuration."""

        if not isinstance(config, dict):
            _raise_host_error("PersonalContext configuration must be an object")
        if config.get("vision_model_ref") != (self._stored_config or {}).get("vision_model_ref"):
            _raise_host_error("select a vision model through runtime.patch_config", reason="parameter_invalid")
        stored, candidate = _prepare_stored_config(config)
        payload = _serialize_config(stored)

        async with self._operation_lock:
            self._vision_selection_revision += 1
            await self._apply_configuration_locked(candidate, stored, payload)

    async def _apply_configuration_locked(
        self,
        candidate: PersonalContext.Config,
        stored: dict[str, object],
        payload: bytes,
        *,
        known_previous_active: bool | None = None,
        known_status: object | None = None,
        guard_service_id: str | None = None,
    ) -> None:
        """Apply one validated complete configuration while the Host lock is held."""

        previous = self._config
        previous_stored = self._stored_config
        same_configuration = previous is not None and _configs_equivalent(
            previous, candidate
        )

        previous_active = False
        has_active_fetch = False
        status = known_status
        if previous is not None:
            if known_status is not None:
                previous_active = _is_runtime_active(known_status)
                has_active_fetch = _has_active_fetch(
                    known_status, service_id=guard_service_id
                )
            elif known_previous_active is not None:
                previous_active = known_previous_active
            else:
                try:
                    status = await self._personal_context.snapshot()
                    previous_active = _is_runtime_active(status)
                    has_active_fetch = _has_active_fetch(
                        status, service_id=guard_service_id
                    )
                except asyncio.CancelledError:
                    raise
                except BaseException as exc:
                    raise _as_host_error(
                        exc,
                        "PersonalContext runtime status could not be read",
                    ) from None
        shutdown_pending = (
            previous_active or has_active_fetch
            or getattr(status, "pipeline_running", False) is True
            or getattr(status, "state", None) == "STOPPING"
        )
        same_runtime_configuration = (
            same_configuration and previous_active == candidate.collection_enabled
        )
        if same_runtime_configuration and (candidate.collection_enabled or not shutdown_pending):
            _publish_yaml(self._config_path, payload)
            self._stored_config = deepcopy(stored)
            self._sync_knowledge_maintenance()
            return

        if previous is not None and previous.max_context_size_mb != candidate.max_context_size_mb:
            capacity_update = previous.model_copy(update={"max_context_size_mb": candidate.max_context_size_mb})
            if _configs_equivalent(capacity_update, candidate):
                await self._apply_live_update_locked(
                    capacity_update, stored, payload,
                    apply=lambda: self._personal_context.set_configuration(capacity_update),
                    rollback=lambda: self._personal_context.set_configuration(previous),
                )
                return

        temporary: Path | None = _stage_yaml(self._config_path, payload)
        disabling = (
            previous is not None
            and not candidate.collection_enabled
            and (previous.collection_enabled or (same_configuration and shutdown_pending))
        )

        # A running fetch round must not be silently cancelled by a config
        # update: reject the change so the caller can surface a clear
        # "task is running, please try later" message to the user.
        if previous_active and has_active_fetch and not disabling:
            if temporary is not None:
                with contextlib.suppress(OSError):
                    temporary.unlink()
            _raise_host_error(
                "A fetch task is running",
                reason="service_running",
                status_name="CONTEXT_PROACTIVE_STATE_INVALID",
            )
        disabled_yaml_published = False
        rollback_runtime = False
        phase = "stop"
        try:
            if disabling:
                phase = "replace"
                # Only publish flags applied during stop. Other candidate
                # fields become authoritative after set_configuration succeeds.
                stopping_stored = deepcopy(previous_stored)
                stopping_stored["collection_enabled"] = False
                if not candidate.agent_use_enabled:
                    stopping_stored["agent_use_enabled"] = False
                stopping_stored, stopping_config = _prepare_stored_config(stopping_stored)
                _publish_yaml(self._config_path, _serialize_config(stopping_stored))
                disabled_yaml_published = True
                self._config = stopping_config
                self._stored_config = stopping_stored

            if previous is not None:
                phase = "stop"
                rollback_runtime = True
                if disabling:
                    if not candidate.agent_use_enabled:
                        await self._personal_context.stop_agent_use()
                    await self._personal_context.stop_collection(
                        timeout_seconds=_STOP_TIMEOUT_SECONDS
                    )
                else:
                    await self._personal_context.deactivate_runtime(
                        timeout_seconds=_STOP_TIMEOUT_SECONDS
                    )

            phase = "set"
            rollback_runtime = True
            await self._personal_context.set_configuration(candidate)

            if candidate.collection_enabled:
                phase = "activate"
                self._refresh_embedding_configuration()
                await self._refresh_bilibili_audio(candidate)
                await self._personal_context.activate_runtime()

            phase = "replace"
            if temporary is None:
                _raise_host_error(
                    "PersonalContext configuration staging failed",
                    reason="config_file_error",
                )
            _replace_yaml(temporary, self._config_path)
            temporary = None

            self._config = candidate
            self._stored_config = deepcopy(stored)
            self._sync_knowledge_maintenance()
        except BaseException as exc:
            if disabled_yaml_published and phase == "stop":
                if isinstance(exc, asyncio.CancelledError):
                    raise exc
                raise _as_host_error(
                    exc, "PersonalContext runtime could not be stopped"
                ) from None
            rollback_error: BaseException | None = None
            if rollback_runtime or disabled_yaml_published:
                try:
                    await self._restore_previous(
                        previous,
                        previous_stored,
                        previous_active,
                    )
                except BaseException as restore_exc:
                    rollback_error = restore_exc
            if disabled_yaml_published and previous_stored is not None:
                try:
                    _publish_yaml(
                        self._config_path,
                        _serialize_config(previous_stored),
                    )
                except BaseException as restore_exc:
                    rollback_error = rollback_error or restore_exc
            if isinstance(exc, asyncio.CancelledError):
                raise
            if rollback_error is not None:
                raise _as_host_error(
                    rollback_error,
                    "PersonalContext previous configuration could not be restored",
                ) from None
            if phase == "set":
                raise _as_host_error(
                    exc,
                    "PersonalContext configuration could not be applied",
                    status_name="CONTEXT_PROACTIVE_CONFIG_INVALID",
                ) from None
            if phase == "activate":
                raise _as_host_error(
                    exc,
                    "PersonalContext runtime could not be started",
                ) from None
            if phase == "replace":
                raise _as_host_error(
                    exc,
                    "PersonalContext configuration file could not be replaced",
                    reason="config_file_error",
                    status_name="CONTEXT_PROACTIVE_FILE_EXECUTION_ERROR",
                ) from None
            raise _as_host_error(
                exc,
                "PersonalContext previous runtime could not be stopped",
            ) from None
        finally:
            _cleanup_temporary(temporary)

    async def _apply_live_update_locked(
        self,
        candidate: PersonalContext.Config,
        stored: dict[str, object],
        payload: bytes,
        *,
        apply: Callable[[], Awaitable[None]],
        rollback: Callable[[], Awaitable[None]],
        publish_before_apply: bool = False,
        preserve_disabled_intent: bool = False,
    ) -> None:
        """Atomically couple one hot Core update with its complete YAML snapshot."""

        if self._stored_config is None or self._config is None:
            _raise_host_error(
                "PersonalContext is not configured", reason="not_configured"
            )
        # A switch or service setter does not rebind the running model. Record what Core actually uses.
        candidate = candidate.model_copy(update={
            "model_client": self._config.model_client,
            "model_request": self._config.model_request,
            "strategy_profile": self._config.strategy_profile,
        })
        candidate = _preserve_vision_snapshot(candidate, self._config)
        previous_payload = _serialize_config(self._stored_config)
        temporary: Path | None = _stage_yaml(self._config_path, payload)
        published = False
        apply_started = False
        try:
            if publish_before_apply:
                if temporary is None:
                    _raise_host_error(
                        "PersonalContext configuration staging failed",
                        reason="config_file_error",
                    )
                _replace_yaml(temporary, self._config_path)
                temporary = None
                published = True
                if preserve_disabled_intent:
                    self._config = candidate
                    self._stored_config = deepcopy(stored)
            apply_started = True
            await apply()
            if not published:
                if temporary is None:
                    _raise_host_error(
                        "PersonalContext configuration staging failed",
                        reason="config_file_error",
                    )
                _replace_yaml(temporary, self._config_path)
                temporary = None
                published = True
            self._config = candidate
            self._stored_config = deepcopy(stored)
            self._sync_knowledge_maintenance()
        except BaseException as exc:
            if preserve_disabled_intent and published:
                if isinstance(exc, asyncio.CancelledError):
                    raise exc
                raise _as_host_error(
                    exc, "PersonalContext runtime could not be stopped"
                ) from None
            rollback_error: BaseException | None = None
            if apply_started:
                try:
                    await rollback()
                except BaseException as restore_exc:
                    rollback_error = restore_exc
            if published:
                try:
                    _publish_yaml(self._config_path, previous_payload)
                except BaseException as restore_exc:
                    rollback_error = rollback_error or restore_exc
            if isinstance(exc, asyncio.CancelledError):
                raise
            if rollback_error is not None:
                raise _as_host_error(
                    rollback_error,
                    "PersonalContext previous live configuration could not be restored",
                ) from None
            raise _as_host_error(
                exc,
                "PersonalContext live configuration could not be applied",
            ) from None
        finally:
            _cleanup_temporary(temporary)

    async def get_overview(self) -> dict[str, object]:
        """Read the last committed configuration without queueing behind a writer."""

        status = await self._personal_context.snapshot()
        stored = self._stored_config
        return {
            "configured": stored is not None,
            "config": self._project_stored_config(stored) if stored is not None else None,
            "status": localize_payload(
                status.model_dump(mode="json"), self._error_language
            ),
        }

    async def get_runtime_config(self) -> dict[str, object]:
        """Return the complete persistent PersonalContext configuration."""

        stored = self._stored_config
        if stored is None:
            return _unconfigured_projection()
        projected = self._project_stored_config(stored)
        config = self._config
        projected["vision_resolution"] = (
            "disabled" if config is None or config.vision_mode == "off" or config.strategy_profile == "rules"
            else "native" if config.native_image_support
            else "auxiliary" if config.vision_model_client is not None or config.vision_model_config is not None
            else "text_only"
        )
        return projected

    async def patch_runtime_config(
        self,
        patch: dict[str, object],
    ) -> dict[str, object]:
        """Atomically patch the allowed runtime configuration fields."""

        if not isinstance(patch, dict):
            _raise_host_error("patch must be an object", reason="parameter_invalid")
        unknown = set(patch) - {
            "collection_enabled",
            "agent_use_enabled",
            "strategy_profile",
            "max_context_size_mb",
            "vision_mode",
            "vision_model_ref",
        } - maintenance_control.FIELDS
        if unknown:
            _raise_host_error(
                "runtime patch contains unsupported fields", reason="parameter_invalid"
            )
        vision_change = "vision_model_ref" in patch or "vision_mode" in patch
        revision = None
        selected = None
        if vision_change:
            self._vision_selection_revision += 1
            revision = self._vision_selection_revision
            if "vision_model_ref" in patch:
                try:
                    snapshot = get_config()
                    selected = resolve_vision_reference(
                        patch["vision_model_ref"], swarm_config=snapshot, models=get_default_models(snapshot),
                    )
                    if selected is not None:
                        # Do not occupy the Host lock while making a network request.
                        await validate_vision_model(selected)
                except MultimodalError as exc:
                    _raise_host_error("vision model validation failed", reason=str(exc))
        async with self._runtime_patch_lock(bounded=vision_change):
            if revision is not None and revision != self._vision_selection_revision:
                _raise_host_error("a newer vision selection exists", reason="vision_selection_superseded")
            snapshot = get_config()
            if selected is not None:
                try:
                    current = resolve_vision_reference(
                        patch["vision_model_ref"], swarm_config=snapshot, models=get_default_models(snapshot),
                    )
                except MultimodalError as exc:
                    _raise_host_error("vision model is no longer available", reason=str(exc))
                if current != selected:
                    _raise_host_error("vision model changed during validation", reason="vision_model_changed")
            if self._stored_config is None:
                _raise_host_error(
                    "PersonalContext is not configured", reason="not_configured"
                )
            if vision_change and _has_active_fetch(await self._personal_context.snapshot()):
                _raise_host_error(
                    "A fetch task is running", reason="service_running",
                    status_name="CONTEXT_PROACTIVE_STATE_INVALID",
                )
            stored = deepcopy(self._stored_config)
            stored.update(deepcopy(patch))
            stored, candidate = _prepare_stored_config(stored, selected_vision=selected, swarm_config=snapshot)
            if patch and set(patch) <= maintenance_control.FIELDS:
                # Workload and scheduler settings belong to the Host and need not restart collection.
                _publish_yaml(self._config_path, _serialize_config(stored))
                self._stored_config = stored
                self._sync_knowledge_maintenance()
                return await self.get_runtime_config()
            if set(patch) == {"max_context_size_mb"} and self._config is not None:
                candidate = _preserve_vision_snapshot(candidate, self._config)
            await self._apply_configuration_locked(
                candidate,
                stored,
                _serialize_config(stored),
            )
            return await self.get_runtime_config()

    @contextlib.asynccontextmanager
    async def _runtime_patch_lock(self, *, bounded: bool):
        """Bound only the new optional vision wait, not an accepted disk commit."""
        if bounded:
            try:
                await asyncio.wait_for(self._operation_lock.acquire(), timeout=0.5)
            except TimeoutError:
                _raise_host_error(
                    "PersonalContext configuration is busy", reason="state_invalid",
                    status_name="CONTEXT_PROACTIVE_STATE_INVALID",
                )
        else:
            await self._operation_lock.acquire()
        try:
            yield
        finally:
            self._operation_lock.release()

    async def select_model(self, model_index: int) -> dict[str, object]:
        """Select one current JiuwenSwarm model by its models.list index."""

        if type(model_index) is not int or model_index < 0:
            _raise_host_error(
                "model_index must be a non-negative integer", reason="parameter_invalid"
            )
        async with self._operation_lock:
            if self._stored_config is None:
                _raise_host_error(
                    "PersonalContext is not configured", reason="not_configured"
                )
            # 校验放在锁内，避免 models.list 在校验和写入之间发生变化。
            # 显式选择必须拦截；_reconcile_model_selection 会把不可用下标静默回退。
            stored, candidate = _prepare_stored_config(self._stored_config, selected_model_index=model_index)
            await self._apply_configuration_locked(
                candidate,
                stored,
                _serialize_config(stored),
            )
            return self._project_stored_config(stored)

    async def set_collection_enabled(self, enabled: bool) -> dict[str, object]:
        """Persist and apply the PersonalContext collection switch."""

        if not isinstance(enabled, bool):
            _raise_host_error("enabled must be a boolean", reason="parameter_invalid")
        async with self._operation_lock:
            first_start = self._stored_config is None
            if self._stored_config is None:
                stored = _initial_stored_config(collection_enabled=True)
            else:
                stored = deepcopy(self._stored_config)
            stored["collection_enabled"] = enabled
            stored, candidate = _prepare_stored_config(stored)
            if first_start:
                await self._apply_configuration_locked(
                    candidate,
                    stored,
                    _serialize_config(stored),
                )
            else:
                await self._apply_live_update_locked(
                    candidate,
                    stored,
                    _serialize_config(stored),
                    apply=(
                        self._start_collection_with_embedding
                        if enabled
                        else lambda: self._personal_context.stop_collection(
                            timeout_seconds=_STOP_TIMEOUT_SECONDS
                        )
                    ),
                    rollback=(
                        (
                            lambda: self._personal_context.stop_collection(
                                timeout_seconds=_STOP_TIMEOUT_SECONDS
                            )
                        )
                        if enabled
                        else self._start_collection_with_embedding
                    ),
                    publish_before_apply=not enabled,
                    preserve_disabled_intent=not enabled,
                )
            result = self._project_stored_config(stored)
            return result

    async def set_agent_use_enabled(self, enabled: bool) -> dict[str, object]:
        """Persist the Agent-use switch without creating an initial configuration."""

        if not isinstance(enabled, bool):
            _raise_host_error("enabled must be a boolean", reason="parameter_invalid")
        async with self._operation_lock:
            if self._stored_config is None:
                _raise_host_error(
                    "PersonalContext is not configured", reason="not_configured"
                )
            stored = deepcopy(self._stored_config)
            stored["agent_use_enabled"] = enabled
            stored, candidate = _prepare_stored_config(stored)
            await self._apply_live_update_locked(
                candidate,
                stored,
                _serialize_config(stored),
                apply=(
                    self._personal_context.start_agent_use
                    if enabled
                    else self._personal_context.stop_agent_use
                ),
                rollback=(
                    self._personal_context.stop_agent_use
                    if enabled
                    else self._personal_context.start_agent_use
                ),
            )
            return self._project_stored_config(stored)

    async def set_master_enabled(self, enabled: bool) -> dict[str, object]:
        """Cascade the master switch, keeping Agent use off on first setup.

        Later master changes toggle both sub-switches; either sub-switch can
        then be changed independently without updating the master switch.
        """

        if not isinstance(enabled, bool):
            _raise_host_error("enabled must be a boolean", reason="parameter_invalid")
        async with self._operation_lock:
            if enabled:
                # A previously cancelled/timed-out disable may still have outstanding cleanup.
                await self._drain_revoked_maintenance(_STOP_TIMEOUT_SECONDS)
                if not (self._stored_config or {}).get("master_enabled"):
                    self._refresh_error_language()
            first_start = self._stored_config is None
            if self._stored_config is None:
                stored = _initial_stored_config(collection_enabled=enabled)
            else:
                stored = deepcopy(self._stored_config)
            stored["master_enabled"] = enabled
            stored["collection_enabled"] = enabled
            stored["agent_use_enabled"] = enabled and not first_start
            stored, candidate = _prepare_stored_config(stored)
            payload = _serialize_config(stored)
            if first_start:
                await self._apply_configuration_locked(candidate, stored, payload)
            else:

                async def apply_master() -> None:
                    if enabled:
                        await self._start_collection_with_embedding()
                        await self._personal_context.start_agent_use()
                    else:
                        self._set_maintenance_access(False)
                        remaining = await self._drain_revoked_maintenance(_STOP_TIMEOUT_SECONDS)
                        await self._personal_context.stop_agent_use()
                        await self._personal_context.stop_collection(timeout_seconds=remaining)

                async def rollback_master() -> None:
                    if enabled:
                        await self._personal_context.stop_agent_use()
                        await self._personal_context.stop_collection(
                            timeout_seconds=_STOP_TIMEOUT_SECONDS
                        )
                    else:
                        await self._start_collection_with_embedding()
                        await self._personal_context.start_agent_use()

                await self._apply_live_update_locked(
                    candidate,
                    stored,
                    payload,
                    apply=apply_master,
                    rollback=rollback_master,
                    publish_before_apply=not enabled,
                    preserve_disabled_intent=not enabled,
                )
            return self._project_stored_config(stored)

    async def list_fetch_services(self) -> list[dict[str, object]]:
        """Return every fixed fetch service configuration."""

        stored = self._stored_config
        if stored is None:
            return []
        services = cast(list[dict[str, object]], stored["fetch_services"])
        return [_project_service(service) for service in services]

    async def create_fetch_service(
        self,
        service: dict[str, object],
    ) -> dict[str, object]:
        """Validate, persist, and apply one new fixed-provider fetch service."""

        if not isinstance(service, dict):
            _raise_host_error(
                "service must be an object", reason="parameter_invalid"
            )
        _validate_service_integers(service)
        provider = service.get("provider")
        normalized_provider = (
            provider.strip().casefold() if isinstance(provider, str) else None
        )
        validated_credentials: dict[str, str] | None = None
        if normalized_provider == "bilibili":
            from jiuwenswarm.server.personal_context.bilibili_authorization import verify_connection

            try:
                await verify_connection(self._bilibili_state)
            except Exception:
                _raise_host_error("Bilibili must be connected before adding an UP", reason="authorization_required")
        if normalized_provider in _REPOSITORY_PAT_FIELDS and "credentials" not in service:
            provider_credentials = cast(
                dict[str, dict[str, str]],
                (self._stored_config or {}).get("provider_credentials", {}),
            )
            current = provider_credentials.get(normalized_provider)
            if current is not None:
                validated_credentials = dict(current)
                # Remote validation must not own the configuration write lock.
                await _validate_repository_pat_for_write(
                    normalized_provider,
                    validated_credentials[_REPOSITORY_PAT_FIELDS[normalized_provider]],
                )

        async with self._operation_lock:
            if self._stored_config is None:
                _raise_host_error(
                    "PersonalContext is not configured", reason="not_configured"
                )
            stored = deepcopy(self._stored_config)
            services = cast(list[dict[str, object]], stored["fetch_services"])
            service_id = service.get("service_id")
            normalized_id = service_id.strip() if isinstance(service_id, str) else None
            existing_ids = {cast(str, item["service_id"]) for item in services}
            if normalized_id is not None and normalized_id in existing_ids:
                _raise_host_error(
                    "PersonalContext fetch service already exists",
                    reason="duplicate_service",
                )
            if normalized_provider is not None:
                provider_count = sum(
                    item.get("provider") == normalized_provider for item in services
                )
                if provider_count >= 20:
                    _raise_host_error(
                        f"{normalized_provider} fetch service limit of 20 has been reached",
                        reason="service_limit",
                    )
            internal_service = deepcopy(service)
            if normalized_provider in _REPOSITORY_PAT_FIELDS:
                if "credentials" in service:
                    _raise_host_error(
                        "repository fetch service credentials are managed by the provider authorization",
                        reason="credentials_invalid",
                    )
                provider_credentials = cast(
                    dict[str, dict[str, str]],
                    stored.get("provider_credentials", {}),
                )
                current = provider_credentials.get(normalized_provider)
                field = _REPOSITORY_PAT_FIELDS[normalized_provider]
                if current is None or field not in current:
                    _raise_host_error(
                        f"{normalized_provider} must be authorized before creating a fetch service",
                        reason="authorization_required",
                    )
                if current != validated_credentials:
                    _raise_host_error(
                        "Repository credentials changed during validation; retry creating the service",
                        reason="timeout",
                        status_name="CONTEXT_PROACTIVE_RUNTIME_TIMEOUT",
                    )
                internal_service["credentials"] = {field: current[field]}
            services.append(internal_service)
            stored, candidate = _prepare_stored_config(stored)
            created_config = next(
                item
                for item in candidate.fetch_services
                if item.service_id not in existing_ids
            )
            if created_config.provider == "bilibili":
                await self._refresh_bilibili_audio(candidate)
            await self._apply_live_update_locked(
                candidate,
                stored,
                _serialize_config(stored),
                apply=lambda: self._personal_context._append_fetch_service_config(  # pylint: disable=protected-access
                    created_config,
                ),
                rollback=lambda: self._personal_context._remove_fetch_service_config(  # pylint: disable=protected-access
                    created_config.service_id,
                ),
            )
            normalized_services = cast(
                list[dict[str, object]],
                stored["fetch_services"],
            )
            created = next(
                item
                for item in normalized_services
                if cast(str, item["service_id"]) not in existing_ids
            )
            return _project_service(created)

    async def delete_fetch_service(self, service_id: str) -> None:
        """Remove one stopped service and its cursor while retaining Context files."""

        async with self._operation_lock:
            if self._stored_config is None:
                _raise_host_error(
                    "PersonalContext is not configured", reason="not_configured"
                )
            if not isinstance(service_id, str) or not service_id.strip():
                _raise_host_error(
                    "service_id must be a non-empty string", reason="parameter_invalid"
                )
            normalized_id = service_id.strip()
            stored = deepcopy(self._stored_config)
            services = cast(list[dict[str, object]], stored["fetch_services"])
            if not any(item["service_id"] == normalized_id for item in services):
                _raise_host_error(
                    "unknown PersonalContext fetch service", reason="unknown_service"
                )
            try:
                status = await self._personal_context.snapshot()
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                raise _as_host_error(
                    exc,
                    "PersonalContext runtime status could not be read",
                ) from None
            if _has_active_fetch(status, service_id=normalized_id):
                _raise_host_error(
                    "PersonalContext 抓取服务正在执行，无法删除",
                    reason="service_running",
                    status_name="CONTEXT_PROACTIVE_STATE_INVALID",
                )
            try:
                cursor_payload = self._personal_context.remove_fetch_cursor(
                    normalized_id
                )
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                raise _as_host_error(
                    exc,
                    "PersonalContext fetch cursor could not be removed",
                    status_name="CONTEXT_PROACTIVE_FILE_EXECUTION_ERROR",
                ) from None
            history_payload: list[dict[str, object]] | None = None
            try:
                history_payload = self._personal_context.remove_fetch_run_history(
                    normalized_id
                )
                _, original_candidate = _prepare_stored_config(stored)
                removed_service = next(
                    service
                    for service in original_candidate.fetch_services
                    if service.service_id == normalized_id
                )
                stored["fetch_services"] = [
                    item for item in services if item["service_id"] != normalized_id
                ]
                stored, candidate = _prepare_stored_config(stored)
                await self._apply_live_update_locked(
                    candidate,
                    stored,
                    _serialize_config(stored),
                    apply=lambda: self._personal_context._remove_fetch_service_config(  # pylint: disable=protected-access
                        normalized_id
                    ),
                    rollback=lambda: (
                        self._personal_context._append_fetch_service_config(  # pylint: disable=protected-access
                            removed_service
                        )
                    ),
                )
            except BaseException as exc:
                restore_error: BaseException | None = None
                try:
                    self._personal_context.restore_fetch_cursor(
                        normalized_id,
                        cursor_payload,
                    )
                except BaseException as restore_exc:
                    restore_error = restore_exc
                if history_payload is not None:
                    try:
                        self._personal_context.restore_fetch_run_history(
                            normalized_id, history_payload
                        )
                    except BaseException as restore_exc:
                        restore_error = restore_exc
                if isinstance(exc, asyncio.CancelledError):
                    raise
                if restore_error is not None:
                    raise _as_host_error(
                        restore_error,
                        "PersonalContext fetch cursor could not be restored",
                        status_name="CONTEXT_PROACTIVE_FILE_EXECUTION_ERROR",
                    ) from None
                raise _as_host_error(
                    exc,
                    "PersonalContext fetch service could not be deleted",
                ) from None
            with contextlib.suppress(Exception):
                discard_usage = getattr(self._personal_context, "_discard_run_token_usage", None)
                if callable(discard_usage):
                    discard_usage(normalized_id)

    async def patch_fetch_service(
        self,
        service_id: str,
        patch: dict[str, object],
    ) -> dict[str, object]:
        """Atomically patch one existing fixed fetch service."""

        if not isinstance(service_id, str) or not service_id.strip():
            _raise_host_error(
                "service_id must be a non-empty string", reason="parameter_invalid"
            )
        if not isinstance(patch, dict):
            _raise_host_error("patch must be an object", reason="parameter_invalid")
        allowed = {
            "interval_seconds",
            "max_items_per_run",
            "source",
            "time_range",
        }
        if set(patch) - allowed:
            _raise_host_error(
                "fetch service patch contains unsupported fields",
                reason="parameter_invalid",
            )
        _validate_service_integers(patch)
        normalized_id = service_id.strip()
        async with self._operation_lock:
            if self._stored_config is None:
                _raise_host_error(
                    "PersonalContext is not configured", reason="not_configured"
                )
            stored = deepcopy(self._stored_config)
            services = cast(list[dict[str, object]], stored["fetch_services"])
            target = next(
                (
                    service
                    for service in services
                    if service["service_id"] == normalized_id
                ),
                None,
            )
            if target is None:
                _raise_host_error(
                    "unknown PersonalContext fetch service", reason="unknown_service"
                )
            try:
                status = await self._personal_context.snapshot()
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                raise _as_host_error(
                    exc,
                    "PersonalContext runtime status could not be read",
                ) from None
            if _has_active_fetch(status, service_id=normalized_id):
                _raise_host_error(
                    "PersonalContext 抓取服务正在执行，无法修改配置",
                    reason="service_running",
                    status_name="CONTEXT_PROACTIVE_STATE_INVALID",
                )
            _, original_candidate = _prepare_stored_config(stored)
            original_service = next(
                service
                for service in original_candidate.fetch_services
                if service.service_id == normalized_id
            )
            target.update(deepcopy(patch))
            stored, candidate = _prepare_stored_config(stored)
            updated_service = next(
                service
                for service in candidate.fetch_services
                if service.service_id == normalized_id
            )
            await self._apply_live_update_locked(
                candidate,
                stored,
                _serialize_config(stored),
                apply=lambda: self._personal_context._update_fetch_service_config(  # pylint: disable=protected-access
                    updated_service
                ),
                rollback=lambda: self._personal_context._update_fetch_service_config(  # pylint: disable=protected-access
                    original_service
                ),
            )
            updated = next(
                service
                for service in cast(list[dict[str, object]], stored["fetch_services"])
                if service["service_id"] == normalized_id
            )
            return _project_service(updated)

    async def get_fetch_run_status(
        self,
        service_id: str | None = None,
        *,
        run_id: str | None = None,
    ) -> dict[str, object]:
        """Return a selected round or retained runs grouped by service."""
        if service_id is not None and (
            not isinstance(service_id, str) or not service_id.strip()
        ):
            _raise_host_error(
                "service_id must be a non-empty string", reason="parameter_invalid"
            )
        if run_id is not None:
            if service_id is None or not isinstance(run_id, str) or not run_id.strip():
                _raise_host_error(
                    "run_id requires service_id and a non-empty string",
                    reason="parameter_invalid",
                )
        normalized_id = service_id.strip() if service_id is not None else None
        result = await self._personal_context.get_fetch_run_status(
            normalized_id,
            run_id=run_id,
        )
        return cast(dict[str, object], localize_payload(result, self._error_language))

    async def set_fetch_service_enabled(
        self,
        service_id: str,
        enabled: bool,
    ) -> None:
        """Persist and hot-apply one service's future scheduling switch."""

        if not isinstance(enabled, bool):
            _raise_host_error("enabled must be a boolean", reason="parameter_invalid")
        if not isinstance(service_id, str):
            _raise_host_error("service_id must be a string", reason="parameter_invalid")
        async with self._operation_lock:
            if self._stored_config is None:
                _raise_host_error(
                    "PersonalContext configuration must be set before changing a fetch service",
                    reason="not_configured",
                )
            raw = deepcopy(self._stored_config)
            normalized_id = service_id.strip()
            if not normalized_id:
                _raise_host_error(
                    "service_id must not be empty", reason="parameter_invalid"
                )
            services = cast(list[dict[str, object]], raw["fetch_services"])
            target = next(
                (item for item in services if item["service_id"] == normalized_id),
                None,
            )
            if target is None:
                _raise_host_error(
                    "unknown PersonalContext fetch service", reason="unknown_service"
                )
            target["enabled"] = enabled
            raw, candidate = _prepare_stored_config(raw)
            await self._apply_live_update_locked(
                candidate,
                raw,
                _serialize_config(raw),
                apply=lambda: self._personal_context.set_fetch_service_enabled(
                    normalized_id,
                    enabled,
                ),
                rollback=lambda: self._personal_context.set_fetch_service_enabled(
                    normalized_id,
                    not enabled,
                ),
            )

    async def run_fetch(
        self,
        *,
        service_id: str | None = None,
    ) -> dict[str, object]:
        """Delegate one immediate fetch request without changing configuration."""

        async with self._operation_lock:
            try:
                return await self._personal_context.run_fetch(service_id=service_id)
            except PersonalContext.Error as exc:
                if exc.status.name == "CONTEXT_PROACTIVE_STATE_INVALID":
                    if self._config is None:
                        exc.pcs_reason = "not_configured"
                    elif not self._config.collection_enabled:
                        exc.pcs_reason = "collection_disabled"
                raise

    async def stop_fetch_run(self, service_id: str) -> dict[str, object]:
        """Stop one active fetch round without changing persisted configuration."""

        if not isinstance(service_id, str) or not service_id.strip():
            _raise_host_error(
                "service_id must be a non-empty string", reason="parameter_invalid"
            )
        normalized_id = service_id.strip()
        # Register without yielding. Only duplicate stops for the same service
        # share work; one slow service must not hold a lock for other services.
        task = self._fetch_run_stop_tasks.get(normalized_id)
        if task is None or task.done():
            task = asyncio.create_task(
                self._personal_context.stop_fetch_run(normalized_id),
                name=f"personal-context-host-stop-{normalized_id}",
            )
            self._fetch_run_stop_tasks[normalized_id] = task

            def settled(completed: asyncio.Task[None]) -> None:
                if self._fetch_run_stop_tasks.get(normalized_id) is completed:
                    self._fetch_run_stop_tasks.pop(normalized_id, None)
                # A disconnected caller must not leave an unobserved task error.
                if not completed.cancelled():
                    completed.exception()

            task.add_done_callback(settled)
        await asyncio.shield(task)
        return {"ok": True}

    async def get_graph(
        self,
        *,
        root_id: str | None = None,
        depth: int = 3,
    ) -> dict[str, object]:
        """Read one graph slice without starting Core."""

        return await self._personal_context.get_graph(root_id=root_id, depth=depth)

    async def get_tree(
        self,
        *,
        root_id: str | None = None,
        depth: int = 3,
    ) -> dict[str, object]:
        """Read one file-tree slice without starting Core."""

        return await self._personal_context.get_tree(root_id=root_id, depth=depth)

    async def search_graph(self, query: str) -> dict[str, object]:
        """Search the last published Context pages without starting Core."""

        return await self._personal_context.search_graph(query)

    async def get_graph_page(self, node_id: str) -> dict[str, object]:
        """Read one published Context page without starting Core."""

        return await self._personal_context.get_graph_page(node_id)

    async def get_source(self, source_id: str) -> dict[str, object]:
        """Read one structured atomic-source detail without starting Core."""

        return await self._personal_context.get_source(source_id)

    async def get_authorization_status(self, provider: str) -> dict[str, object]:
        """Read the current provider credential state without exposing credentials."""

        if isinstance(provider, str) and provider.strip().casefold() == "bilibili":
            from jiuwenswarm.server.personal_context.bilibili_authorization import has_saved_connection, status
            from jiuwenswarm.server.personal_context.bilibili_transcription import component_status

            if callable(getattr(self._personal_context, "_set_bilibili_audio_transcriber", None)):
                result = await status(self._bilibili_state)
            else:
                from jiuwenswarm.server.personal_context.bilibili_authorization import result as authorization_result

                result = authorization_result("authorization_failed", reason="core_upgrade_required")
            result["transcription"] = await component_status(self._bilibili_state)
            result["connection_exists"] = await has_saved_connection(self._bilibili_state)
            return result

        async with self._operation_lock:
            if not isinstance(provider, str) or not provider.strip():
                _raise_host_error(
                    "provider must be a non-empty string", reason="parameter_invalid"
                )
            normalized_provider = provider.strip().casefold()
            if normalized_provider in _REPOSITORY_PAT_FIELDS:
                if self._stored_config is None:
                    return _repository_authorization_result(
                        normalized_provider,
                        "not_authorized",
                    )
                provider_credentials = cast(
                    dict[str, dict[str, str]],
                    self._stored_config.get("provider_credentials", {}),
                )
                current = provider_credentials.get(normalized_provider)
                field = _REPOSITORY_PAT_FIELDS[normalized_provider]
                if current is None or field not in current:
                    return _repository_authorization_result(
                        normalized_provider,
                        "not_authorized",
                    )
                credential = current[field]
            elif normalized_provider != "feishu":
                _raise_host_error(
                    "provider does not support authorization",
                    reason="authorization_unsupported",
                )
            elif self._config is None:
                _raise_host_error(
                    "PersonalContext configuration must be set before provider authorization",
                    reason="not_configured",
                )

        if normalized_provider in _REPOSITORY_PAT_FIELDS:
            try:
                account = await _validate_repository_pat(normalized_provider, credential)
            except Exception:
                return _repository_authorization_result(
                    normalized_provider,
                    "authorization_failed",
                    error=localize_error(
                        None, self._error_language, reason="authorization_failed"
                    ),
                )
            return _repository_authorization_result(
                normalized_provider,
                "authorized",
                account=account,
            )

        result: dict[str, object] | None = None
        cancelled: asyncio.CancelledError | None = None
        try:
            result = await self._personal_context.get_authorization_status(
                normalized_provider
            )
        except asyncio.CancelledError as exc:
            cancelled = exc
        except Exception as exc:
            raise _as_host_error(
                exc,
                "PersonalContext provider authorization status failed",
                reason="authorization_failed",
            ) from None
        if cancelled is not None:
            raise cancelled
        if result is None:
            _raise_host_error(
                "PersonalContext provider authorization status returned no result",
                reason="authorization_failed",
            )
        return cast(dict[str, object], localize_payload(result, self._error_language))

    async def authorize_provider(
        self,
        provider: str,
        credentials: dict[str, object] | None = None,
        *,
        reauthorize: bool = False,
    ) -> dict[str, object]:
        """Check or begin user authorization for a configured provider."""

        if not isinstance(reauthorize, bool):
            _raise_host_error(
                "reauthorize must be a boolean", reason="parameter_invalid"
            )
        if not isinstance(provider, str) or not provider.strip():
            _raise_host_error(
                "provider must be a non-empty string", reason="parameter_invalid"
            )
        normalized_provider = provider.strip().casefold()
        if normalized_provider == "bilibili":
            from jiuwenswarm.server.personal_context.bilibili_authorization import authorize

            if not callable(getattr(self._personal_context, "_set_bilibili_audio_transcriber", None)):
                _raise_host_error("Bilibili requires the matching Core version", reason="authorization_unsupported")
            try:
                result = await authorize(self._bilibili_state, credentials, reauthorize)
                from jiuwenswarm.server.personal_context.bilibili_authorization import has_saved_connection
                from jiuwenswarm.server.personal_context.bilibili_transcription import component_status

                result["transcription"] = await component_status(self._bilibili_state)
                result["connection_exists"] = await has_saved_connection(self._bilibili_state)
                return result
            except (OSError, ValueError, httpx.HTTPError) as exc:
                from jiuwenswarm.server.personal_context.bilibili_authorization import result

                reason = "verification_required" if str(exc) == "verification_required" else "authorization_failed"
                return result("authorization_failed", reason=reason)
        if normalized_provider in _REPOSITORY_PAT_FIELDS:
            field = _REPOSITORY_PAT_FIELDS[normalized_provider]
            if not isinstance(credentials, dict) or set(credentials) != {field}:
                _raise_host_error(
                    f"{normalized_provider} credentials must contain only {field}",
                    reason="credentials_invalid",
                )
            secret = credentials[field]
            if not isinstance(secret, str) or not secret.strip():
                _raise_host_error(
                    f"{normalized_provider} credential must be a non-empty string",
                    reason="credentials_invalid",
                )
            normalized_secret = secret.strip()
            # Validate remotely before taking the configuration lock. Merge
            # into the latest snapshot only after validation has succeeded.
            account = await _validate_repository_pat_for_write(
                normalized_provider,
                normalized_secret,
            )
            async with self._operation_lock:
                stored = (
                    deepcopy(self._stored_config)
                    if self._stored_config is not None
                    else _initial_stored_config(collection_enabled=False)
                )
                provider_credentials = _normalize_provider_credentials(
                    stored.get("provider_credentials", {})
                )
                provider_credentials[normalized_provider] = {field: normalized_secret}
                stored["provider_credentials"] = provider_credentials
                matching_service_ids: set[str] = set()
                if reauthorize:
                    services = cast(list[dict[str, object]], stored["fetch_services"])
                    for service in services:
                        if service.get("provider") == normalized_provider:
                            service["credentials"] = {field: normalized_secret}
                            service_id = service.get("service_id")
                            if isinstance(service_id, str):
                                matching_service_ids.add(service_id)
                stored, candidate = _prepare_stored_config(stored)
                payload = _serialize_config(stored)
                if self._stored_config is None:
                    await self._apply_configuration_locked(candidate, stored, payload)
                elif reauthorize and matching_service_ids:
                    current = self._config
                    if current is None:
                        _raise_host_error(
                            "PersonalContext is not configured", reason="not_configured"
                        )
                    previous_services = tuple(
                        item
                        for item in current.fetch_services
                        if item.service_id in matching_service_ids
                    )
                    candidate_services = tuple(
                        item
                        for item in candidate.fetch_services
                        if item.service_id in matching_service_ids
                    )
                    await self._apply_live_update_locked(
                        candidate,
                        stored,
                        payload,
                        apply=lambda: (
                            self._personal_context._replace_fetch_service_credentials(  # pylint: disable=protected-access
                                candidate_services
                            )
                        ),
                        rollback=lambda: (
                            self._personal_context._replace_fetch_service_credentials(  # pylint: disable=protected-access
                                previous_services
                            )
                        ),
                    )
                else:
                    try:
                        _publish_yaml(self._config_path, payload)
                    except Exception as exc:
                        raise _as_host_error(
                            exc,
                            "PersonalContext provider credential could not be saved",
                            status_name="CONTEXT_PROACTIVE_FILE_EXECUTION_ERROR",
                        ) from None
                    self._stored_config = deepcopy(stored)
                return _repository_authorization_result(
                    normalized_provider,
                    "authorized",
                    account=account,
                )
        if normalized_provider != "feishu":
            _raise_host_error(
                "provider does not support authorization",
                reason="authorization_unsupported",
            )
        if credentials is not None:
            _raise_host_error(
                "feishu authorization does not accept credentials",
                reason="credentials_invalid",
            )
        async with self._operation_lock:
            if self._config is None:
                _raise_host_error(
                    "PersonalContext configuration must be set before provider authorization",
                    reason="not_configured",
                )
        # Core owns authorization task coordination and checks its snapshot.
        # The CLI handshake must not block unrelated Host configuration writes.
        try:
            result = await self._personal_context.authorize_provider(
                normalized_provider,
                reauthorize=reauthorize,
            )
            return cast(
                dict[str, object], localize_payload(result, self._error_language)
            )
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            raise _as_host_error(
                exc,
                "PersonalContext provider authorization failed",
                reason="authorization_failed",
            ) from None

    async def start(self) -> None:
        """Load the file once when needed and start the configured Core."""

        async with self._operation_lock:
            await self._drain_revoked_maintenance(_STOP_TIMEOUT_SECONDS)
            self._maintenance_open = True
            if self._config is None:
                raw = await asyncio.to_thread(_read_yaml, self._config_path)
                if raw is None:
                    stored, config = _prepare_stored_config(
                        _initial_stored_config(collection_enabled=True)
                    )
                    await self._apply_configuration_locked(config, stored, _serialize_config(stored))
                    return
                stored, config = await asyncio.to_thread(_prepare_stored_config, raw)
                try:
                    await self._personal_context.set_configuration(config)
                except BaseException as exc:
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    raise _as_host_error(
                        exc,
                        "PersonalContext configuration could not be applied",
                        status_name="CONTEXT_PROACTIVE_CONFIG_INVALID",
                    ) from None
                self._config = config
                self._stored_config = stored
            self._sync_knowledge_maintenance()
            config = self._config
            if config is None or not config.collection_enabled:
                return
            try:
                self._refresh_error_language()
                self._refresh_embedding_configuration()
                await self._refresh_bilibili_audio(config)
                await self._personal_context.activate_runtime()
            except BaseException as exc:
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise _as_host_error(
                    exc, "PersonalContext runtime could not be started"
                ) from None

    async def is_runtime_enabled(self) -> bool:
        """Return the loaded Agent-use switch without reading or parsing YAML."""

        config = self._config
        return bool(config is not None and config.agent_use_enabled)

    async def get_status(self) -> PersonalContext.Status:
        """Return the Core's bounded, credential-free status snapshot."""

        status = await self._personal_context.snapshot()
        if isinstance(status, PersonalContext.Status):
            return status.model_copy(
                update=cast(
                    dict[str, object],
                    localize_payload(
                        status.model_dump(mode="json"), self._error_language
                    ),
                )
            )
        return status

    async def stop(self, *, timeout_seconds: float = _STOP_TIMEOUT_SECONDS) -> None:
        """Stop Core runtime while preserving configuration and published files."""

        if timeout_seconds <= 0:
            _raise_host_error(
                "timeout_seconds must be greater than zero",
                status_name="CONTEXT_PROACTIVE_RUNTIME_TIMEOUT",
            )
        self._vision_selection_revision += 1
        from jiuwenswarm.server.personal_context.bilibili_authorization import cancel_authorization

        cancel_authorization(self._bilibili_state)
        async with self._operation_lock:
            self._maintenance_open = False
            self._sync_knowledge_maintenance()
            remaining = await self._drain_revoked_maintenance(timeout_seconds)
            if self._maintenance_driver is not None:
                self._maintenance_driver.cancel()
                await asyncio.gather(self._maintenance_driver, return_exceptions=True)
                self._maintenance_driver = None
            try:
                await self._personal_context.deactivate_runtime(timeout_seconds=remaining)
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                raise _as_host_error(
                    exc, "PersonalContext runtime could not be stopped"
                ) from None

    async def _restore_previous(
        self,
        previous: PersonalContext.Config | None,
        previous_stored: dict[str, object] | None,
        was_active: bool,
    ) -> None:
        """Restore after a failed candidate configuration operation."""

        await self._personal_context.deactivate_runtime(
            timeout_seconds=_STOP_TIMEOUT_SECONDS
        )
        if previous is None:
            previous_instance = self._personal_context
            self._personal_context = PersonalContext(
                home=self._home, model_factory=build_runtime_model,
                model_retry_factory=build_model_anomaly_detection_rail,
            )
            self._attach_bilibili_audio()
            _install_local_audio_transcriber(self._personal_context, self._home)
            discard = getattr(previous_instance, "shutdown", None)
            if callable(discard):
                discard()
            self._config = None
            self._stored_config = None
            self._sync_knowledge_maintenance()
            return
        await self._personal_context.set_configuration(previous)
        if was_active and previous.collection_enabled:
            self._refresh_embedding_configuration()
            await self._personal_context.activate_runtime()
        self._config = previous
        self._stored_config = deepcopy(previous_stored)
        self._sync_knowledge_maintenance()
