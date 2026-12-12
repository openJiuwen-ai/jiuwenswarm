# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Catalogue storage using the existing settings lock and credential provider."""

from copy import deepcopy
from io import StringIO
import os
import logging
import re
from pathlib import Path

from dotenv import dotenv_values
from ruamel.yaml import YAML

from jiuwenswarm.common.config import config_write_lock, load_yaml_round_trip
from jiuwenswarm.common.config_persistence import commit_multimodal, publish_environment
from jiuwenswarm.common.multimodal_models import (
    CAPABILITIES, MultimodalError, describe_error, normalize_legacy_model, public_snapshot, references,
    transition, validate_catalogue,
)
from jiuwenswarm.common.multimodal_projection import (
    ALIASES, FIELDS, migrate_catalogue, model_block, project_catalogue, resolve_legacy,
)
from jiuwenswarm.common.security.base_crypto import get_crypto_provider
from jiuwenswarm.common.utils import get_config_file
from jiuwenswarm.common.realtime_model_defaults import REALTIME_FIELD_DEFAULTS

logger = logging.getLogger(__name__)


def _credentials(value, *, encrypt: bool, secret: bool = False, environment_references: bool = False):
    crypto = get_crypto_provider()
    if crypto is None:
        return deepcopy(value)
    if isinstance(value, dict):
        return {key: _credentials(item, encrypt=encrypt, environment_references=environment_references,
                                 secret=("api_key" in key.lower() or "token" in key.lower())
                                 and not key.lower().endswith("_tokens"))
                for key, item in value.items()}
    if isinstance(value, list):
        return [
            _credentials(item, encrypt=encrypt, secret=secret, environment_references=environment_references)
            for item in value
        ]
    if secret and isinstance(value, str) and value:
        if environment_references and re.fullmatch(r"\$\{[A-Z_]+\}", value):
            return value
        try:
            return crypto.encrypt(value) if encrypt else crypto.decrypt(value)
        except Exception:
            raise MultimodalError("MM_CONFIG_READ_FAILED", {"field_errors": [
                {"field": "multimodal.models.connection.api_key", "key": "credential_failed"},
            ]}) from None
    return value


def _yaml_bytes(data: dict) -> bytes:
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.default_flow_style = False
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 4096
    stream = StringIO()
    yaml.dump(data, stream)
    return stream.getvalue().encode()


class MultimodalStore:
    """Resolve catalogue paths in the active user context for each operation."""

    @staticmethod
    def load_catalogue_locked(path: Path) -> tuple[dict, dict]:
        """Load the configuration and catalogue while the caller holds the config write lock."""
        return MultimodalStore._load(path)

    @staticmethod
    def _load(path: Path, *, migrate: bool = False) -> tuple[dict, dict]:
        try:
            raw = load_yaml_round_trip(path) or {}
            state = raw.get("multimodal")
            if state is None:
                if not migrate:
                    # Absent catalogue is "not configured", not a damaged file.
                    # Corrupt YAML, bad credentials and invalid catalogues stay
                    # MM_CONFIG_READ_FAILED.
                    raise MultimodalError("MM_NOT_CONFIGURED")
                persisted = dict(dotenv_values(path.with_name(".env"), encoding="utf-8-sig"))
                env = {**os.environ, **{key: value for key, value in persisted.items() if value is not None}}
                resolved = resolve_legacy(raw, env)
                legacy_models = {"models": {tool: model_block(resolved, tool) for tool in CAPABILITIES[:3]}}
                managed_keys = {f"{tool.upper()}_{suffix}" for tool in CAPABILITIES
                                for suffix in (*FIELDS.values(), "ENABLED", *ALIASES.get(tool, ()))}
                managed_env = {key: value for key, value in env.items() if key in managed_keys}
                state = migrate_catalogue(
                    _credentials(legacy_models, encrypt=False), _credentials(managed_env, encrypt=False),
                )
                # Migration preserves switches and missing values. It never runs
                # create-model rules or new-form validation.
                validate_catalogue(state)
            else:
                state = _credentials(state, encrypt=False)
                validate_catalogue(state)
                # Retire the previous write-version metadata when loading old catalogues.
                state.pop("revision", None)
                # Existing catalogues expose the effective connection too. Startup
                # apply (or the next edit) persists it and removes redundant aliases.
                state["models"] = [normalize_legacy_model(model) for model in state["models"]]
            return raw, state
        except MultimodalError:
            raise
        except Exception as exc:
            raise MultimodalError("MM_CONFIG_READ_FAILED", {"field_errors": [
                {"field": "multimodal", "key": "parse_failed", "actual": type(exc).__name__},
            ]}) from None

    @staticmethod
    def _commit(path: Path, raw: dict, state: dict, extra_updates: dict | None = None) -> dict[str, str | None]:
        projected, updates = project_catalogue(raw, state)
        updates.update(extra_updates or {})
        # Protect authoritative and derived credentials with the same provider.
        projected["multimodal"] = _credentials(state, encrypt=True)
        for tool in CAPABILITIES[:3]:
            block = model_block(projected, tool)
            for key in ("model_config", "model_client_config", "model_config_obj"):
                if key in block:
                    block[key] = _credentials(block[key], encrypt=True, environment_references=True)
        commit_multimodal(path, _yaml_bytes(projected), _credentials(updates, encrypt=True))
        publish_environment(updates)
        return updates

    def initialize(self) -> None:
        """Commit migration and all execution fields together before consumers start."""
        path = get_config_file()
        with config_write_lock(config_path=path):
            raw, state = self._load(path, migrate=True)
            imported = deepcopy(state)
            try:
                updates = self._import_realtime_models(path, imported)
            except Exception as exc:
                # Optional legacy data must not prevent the authoritative catalogue from loading.
                # Retain the marker as unset so a repaired legacy connection can be retried.
                logger.warning("Legacy realtime model import skipped (%s)", type(exc).__name__)
                updates = {}
            else:
                state = imported
            self._commit(path, raw, state, updates)

    @staticmethod
    def _import_realtime_models(path: Path, state: dict) -> dict:
        """Import saved plugin connections once, retaining their selected identity."""
        if state.get("realtime_imported"):
            return {}
        from uuid import uuid4

        stored = dotenv_values(path.with_name(".env"), encoding="utf-8-sig")
        env = {**os.environ, **{key: value for key, value in stored.items() if value is not None}}
        prefixes = ("VIDEO_REALTIME_", "QWEN_OMNI_", "DOUBAO_REALTIME_", "VLLM_OMNI_")
        env = _credentials({key: value for key, value in env.items() if key.startswith(prefixes)}, encrypt=False)
        updates = {}
        selected = env.get("VIDEO_REALTIME_PROVIDER", "qwen_omni")
        for provider, prefix, model_key, url_key in (
            ("qwen_omni", "QWEN_OMNI", "QWEN_OMNI_MODEL_NAME", "QWEN_OMNI_REALTIME_URL"),
            ("doubao", "DOUBAO_REALTIME", "DOUBAO_REALTIME_MODEL", "DOUBAO_REALTIME_URL"),
            ("vllm_omni_ws", "VLLM_OMNI", "VLLM_OMNI_MODEL_NAME", "VLLM_OMNI_REALTIME_URL"),
        ):
            key = env.get(prefix + "_API_KEY", "")
            if provider == "vllm_omni_ws" and (not env.get(model_key) or not env.get(url_key)):
                continue
            if provider != "vllm_omni_ws" and not key:
                continue
            field = provider
            model_id = f"mm_{uuid4()}"
            connection = {
                "provider": provider, "protocol": "realtime", "api_key": key,
                "api_base": env.get(url_key) or REALTIME_FIELD_DEFAULTS[field + "_realtime_url"],
                "model_name": env.get(model_key) or REALTIME_FIELD_DEFAULTS[field + "_model"],
                "voice": env.get(prefix + "_VOICE") or REALTIME_FIELD_DEFAULTS[field + "_voice"],
            }
            state["models"].append({"model_id": model_id, "display_name": connection["model_name"],
                                    "purpose": "realtime", "capabilities": [], "connection": connection})
            if provider == selected and not env.get("VIDEO_REALTIME_MODEL_ID"):
                updates["VIDEO_REALTIME_MODEL_ID"] = model_id
        state["realtime_imported"] = True
        return updates

    def read(self, model_id: str | None = None) -> dict:
        path = get_config_file()
        with config_write_lock(config_path=path):
            _, state = self._load(path)
            if model_id is None:
                return public_snapshot(state)
            model = next((m for m in state["models"] if m["model_id"] == model_id), None)
            if model is None:
                raise MultimodalError("MM_MODEL_NOT_FOUND", {"model_id": model_id})
            editable = {key: deepcopy(value) for key, value in model.items() if key != "legacy_options"}
            return {"model": editable, "references": references(state, model_id)}

    def mutate(self, operation: str, params: dict) -> tuple[dict, dict[str, str | None]]:
        path = get_config_file()
        with config_write_lock(config_path=path):
            raw, state = self._load(path)
            candidate, result = transition(state, operation, params)
            updates = {}
            if result["changed"] or operation == "config.apply":
                updates = self._commit(path, raw, candidate)
            result["snapshot"] = public_snapshot(candidate)
            result["saved"] = True
            return result, updates


def initialize_multimodal_models() -> None:
    """Migrate and project saved settings before Runtime consumers start."""
    path = get_config_file()
    try:
        MultimodalStore().initialize()
    except MultimodalError as error:
        summary = describe_error(error)
        logger.error("[Config] multimodal 配置校验失败 (%s)：%s", path, summary)
        raise RuntimeError(f"multimodal configuration invalid in {path}: {summary}") from error
