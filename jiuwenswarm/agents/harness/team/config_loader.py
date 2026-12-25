# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Team configuration loader."""

from __future__ import annotations

import logging
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from openjiuwen.agent_teams.paths import get_agent_teams_home

from jiuwenswarm.common.config import coerce_config_bool, get_config
from jiuwenswarm.common.local_env_config import read_default_headers
from jiuwenswarm.common.model_identity import (
    MODEL_IDENTITY_REFERENCE_PREFIX,
    build_model_identity_reference,
)
from jiuwenswarm.common.stream_timeout_defaults import apply_stream_timeout_defaults

logger = logging.getLogger(__name__)

_DEFAULT_MAX_ITERATIONS = 200
_DEFAULT_COMPLETION_TIMEOUT = 600.0
_DEFAULT_MAX_DEBATE_ROUNDS = 5
_DEFAULT_AGENT_WORKSPACE = {"stable_base": True}
_DEFAULT_TEAM_WORKSPACE = {"enabled": True}
_DEFAULT_TRANSPORT = {"type": "inprocess"}

# SQLite pool / WAL knobs forwarded into openjiuwen ``DatabaseConfig`` via
# ``StorageSpec.params`` (see agent_teams.tools.database.config.DatabaseConfig).
# Product defaults prefer a short busy timeout and background WAL checkpoint so
# commit paths do not stall under multi-member write bursts.
_SQLITE_STORAGE_DEFAULTS: dict[str, Any] = {
    "db_timeout": 5,
    "db_enable_wal": True,
    "read_pool_size": 16,
    "write_pool_size": 2,
    "write_cache_size_kb": 65536,
    "read_cache_size_kb": 8192,
    "mmap_size_mb": 256,
    "wal_autocheckpoint": 1000,
    # >0 moves checkpoint off the write path (PASSIVE background task).
    "wal_checkpoint_interval_s": 30.0,
}
_SQLITE_STORAGE_PARAM_KEYS = frozenset(_SQLITE_STORAGE_DEFAULTS.keys()) | {
    "connection_string",
}


class TeamTemplateNotFoundError(ValueError):
    """Raised when a bound team references a template that no longer exists."""


def merge_tip_default_headers(model_client_config: dict[str, Any]) -> dict[str, Any]:
    """Merge trusted tip headers into a model client config without mutating it.

    Huawei MaaS uses ``api_key=huawei-maas-session`` as a placeholder while the
    real Basic Authorization is supplied by the tip ``default_headers``.  The
    tip Authorization therefore takes precedence; unrelated tip headers only
    fill keys that are not explicitly configured on the model. A third-party
    model with its own API key and a non-MaaS base is returned unchanged.
    """
    merged_config = deepcopy(model_client_config)
    try:
        tip_headers = read_default_headers()
    except Exception:  # noqa: BLE001 - malformed tip data must not break teams
        logger.warning(
            "[TeamConfigLoader] failed to read tip default_headers",
            exc_info=True,
        )
        return merged_config

    if not tip_headers:
        return merged_config

    from jiuwenswarm.llm_sse_patch import should_merge_tip_default_headers

    if not should_merge_tip_default_headers(merged_config):
        api_base = str(merged_config.get("api_base") or "")
        logger.info(
            "[TeamConfigLoader] skip tip default_headers for non-MaaS model "
            "with own api_key: model=%s host=%s",
            merged_config.get("model_name") or "",
            urlparse(api_base).hostname or "",
        )
        return merged_config

    existing_headers = merged_config.get("custom_headers")
    merged_headers = dict(existing_headers) if isinstance(existing_headers, dict) else {}
    for header_name, header_value in tip_headers.items():
        key = str(header_name)
        if key.lower() == "authorization":
            merged_headers[key] = str(header_value)
        else:
            merged_headers.setdefault(key, str(header_value))
    merged_config["custom_headers"] = merged_headers
    logger.info(
        "[TeamConfigLoader] merged tip default_headers into custom_headers: "
        "keys=%s has_authorization=%s",
        sorted(str(key) for key in merged_headers),
        any(str(key).lower() == "authorization" for key in merged_headers),
    )
    return merged_config


def _get_modes_team(config_base: dict[str, Any]) -> dict[str, Any]:
    modes_raw = config_base.get("modes", {})
    if not isinstance(modes_raw, dict):
        return {}

    teams_raw = modes_raw.get("team", {})
    if not isinstance(teams_raw, dict):
        return {}
    return teams_raw


def _resolve_legacy_team_template(config_base: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    legacy_team = config_base.get("team", {})
    if isinstance(legacy_team, dict) and legacy_team:
        template_id = (
            str(legacy_team.get("team_name") or "").strip()
            or str(legacy_team.get("name") or "").strip()
            or "default"
        )
        return template_id, legacy_team

    if any(key in config_base for key in ("team_name", "leader", "agents", "storage", "predefined_members")):
        template_id = (
            str(config_base.get("team_name") or "").strip()
            or str(config_base.get("name") or "").strip()
            or "default"
        )
        return template_id, config_base

    return "", {}


def list_team_template_summaries(
    config_base: dict[str, Any] | None = None,
    *,
    catalog_only: bool = False,
) -> list[dict[str, Any]]:
    """Return configured team templates from ``modes.team`` (+ optional samples).

    When *catalog_only* is true, only expert-team summon entries are returned
    (sample / Ace preset catalog). The engine shell ``jiuwen_team`` is excluded.
    """
    from jiuwenswarm.agents.harness.team.sample_templates import (
        is_catalog_expert_template,
        merge_sample_team_templates,
    )

    if config_base is None:
        config_base = get_config()
    templates: list[dict[str, Any]] = []
    # Samples are catalog-only; never bleed into default list / load_team_spec_dict.
    teams_raw = dict(_get_modes_team(config_base))
    if catalog_only:
        teams_raw = merge_sample_team_templates(teams_raw)
    for template_id, team_raw in teams_raw.items():
        if not isinstance(team_raw, dict):
            continue
        if catalog_only and not is_catalog_expert_template(
            team_raw, template_id=str(template_id)
        ):
            continue
        display_name = (
            str(team_raw.get("display_name") or "").strip()
            or str(team_raw.get("name") or "").strip()
            or str(team_raw.get("team_name") or "").strip()
            or str(template_id)
        )
        source = (
            "sample"
            if team_raw.get("sample")
            else f"modes.team.{template_id}"
        )
        templates.append(
            {
                "template_id": str(template_id),
                "display_name": display_name,
                "available": True,
                "source": source,
                "team_name": str(team_raw.get("team_name") or "").strip(),
                "expose_in_catalog": bool(
                    is_catalog_expert_template(team_raw, template_id=str(template_id))
                ),
            }
        )
    if templates:
        return templates

    template_id, legacy_team = _resolve_legacy_team_template(config_base)
    if legacy_team:
        if catalog_only and not is_catalog_expert_template(
            legacy_team, template_id=template_id
        ):
            return []
        display_name = (
            str(legacy_team.get("display_name") or "").strip()
            or str(legacy_team.get("name") or "").strip()
            or str(legacy_team.get("team_name") or "").strip()
            or template_id
        )
        templates.append(
            {
                "template_id": template_id,
                "display_name": display_name,
                "available": True,
                "source": "team",
                "team_name": str(legacy_team.get("team_name") or "").strip(),
                "expose_in_catalog": bool(
                    is_catalog_expert_template(legacy_team, template_id=template_id)
                ),
            }
        )
    return templates


def get_team_template_snapshot(
    config_base: dict[str, Any] | None = None,
    *,
    template_id: str,
) -> dict[str, Any]:
    """Return a copy of the selected raw team template for team entity persistence."""
    if config_base is None:
        config_base = get_config()
    resolved_template_id, team_raw = _select_modes_team(
        config_base,
        template_id=template_id,
        strict_template=True,
    )
    snapshot = deepcopy(team_raw)
    if resolved_template_id and not str(snapshot.get("team_name") or "").strip():
        snapshot["team_name"] = resolved_template_id
    return snapshot


def _select_modes_team(
    config_base: dict[str, Any],
    template_id: str | None = None,
    *,
    strict_template: bool = False,
) -> tuple[str, dict[str, Any]]:
    from jiuwenswarm.agents.harness.team.sample_templates import (
        lookup_sample_team_template,
    )

    teams_raw = _get_modes_team(config_base)
    legacy_template_id, legacy_team = _resolve_legacy_team_template(config_base)
    requested_template_id = str(template_id or "").strip()
    if requested_template_id:
        candidate = teams_raw.get(requested_template_id)
        if isinstance(candidate, dict):
            logger.debug("[TeamConfigLoader] selected team template: %s", requested_template_id)
            return requested_template_id, candidate
        if legacy_team and requested_template_id == legacy_template_id:
            logger.debug("[TeamConfigLoader] selected legacy team template: %s", requested_template_id)
            return legacy_template_id, legacy_team
        # Catalog samples live outside modes.team; resolve for bind/snapshot.
        sample = lookup_sample_team_template(requested_template_id)
        if sample is not None:
            logger.debug(
                "[TeamConfigLoader] selected sample team template: %s",
                requested_template_id,
            )
            return requested_template_id, sample
        if strict_template:
            raise TeamTemplateNotFoundError(f"team template not found: {requested_template_id}")
        logger.warning("[TeamConfigLoader] requested team template not found: %s", requested_template_id)

    for team_name, team_raw in teams_raw.items():
        if isinstance(team_raw, dict):
            logger.debug("[TeamConfigLoader] selected team from modes.team: %s", team_name)
            return str(team_name), team_raw

    if legacy_team:
        logger.debug("[TeamConfigLoader] selected legacy team template: %s", legacy_template_id)
        return legacy_template_id, legacy_team

    return "", {}


def _select_first_modes_team(config_base: dict[str, Any]) -> dict[str, Any]:
    _, team_raw = _select_modes_team(config_base)
    return team_raw


def _resolve_team_raw_for_storage(config_base: dict[str, Any]) -> dict[str, Any]:
    selected = _select_first_modes_team(config_base)
    if selected:
        return selected

    _, legacy_team = _resolve_legacy_team_template(config_base)
    if legacy_team:
        return legacy_team

    return {}


def resolve_team_sqlite_db_path(config_base: dict[str, Any] | None = None) -> Path | None:
    """Resolve the team sqlite database path using openjiuwen semantics."""
    if config_base is None:
        config_base = get_config()

    team_raw = _resolve_team_raw_for_storage(config_base)
    if not isinstance(team_raw, dict):
        return None

    storage_raw = team_raw.get("storage", {})
    if not isinstance(storage_raw, dict):
        return None

    storage_type = str(storage_raw.get("type", "")).strip().lower()
    if storage_type and storage_type != "sqlite":
        return None

    storage_params = storage_raw.get("params", {})
    if not isinstance(storage_params, dict):
        storage_params = {}

    conn_str = str(storage_params.get("connection_string", "")).strip()
    if not conn_str:
        return get_agent_teams_home() / "team.db"

    db_path = Path(conn_str).expanduser()
    if db_path.is_absolute():
        return db_path

    return get_agent_teams_home() / conn_str


def resolve_team_hide_dm(config_base: dict[str, Any] | None = None) -> bool:
    """Read the plugin-query visibility policy from the selected team config.

    ``hide_dm`` sits next to ``storage`` in the active team template (a
    ``modes.team`` entry or the legacy ``team`` section): True hides direct
    (non-broadcast) messages from ``ops.team`` queries. The default False keeps
    direct messages visible to plugins.
    """
    if config_base is None:
        config_base = get_config()

    team_raw = _resolve_team_raw_for_storage(config_base)
    if not isinstance(team_raw, dict):
        return False
    return coerce_config_bool(team_raw.get("hide_dm"), False)


def _resolve_default_model_config(
    config_base: dict[str, Any],
    *,
    requested_model_name: str | None = None,
    requested_model_ref: str | None = None,
) -> dict[str, Any]:
    models_raw = config_base.get("models", {})
    if not isinstance(models_raw, dict):
        return {}

    defaults_raw = models_raw.get("defaults")
    requested_ref = (requested_model_ref or "").strip()
    if requested_ref:
        selected = resolve_model_identity_reference(requested_ref, config_base)
        selected_name = str((selected.get("model_client_config") or {}).get("model_name") or "").strip()
        requested_name = (requested_model_name or "").strip()
        if requested_name and selected_name != requested_name:
            raise ValueError(
                "team model reference name mismatch: "
                f"expected {requested_name!r}, found {selected_name!r}"
            )
        return selected

    if isinstance(defaults_raw, list):
        # When the caller (chat page) provides a requested model name, prefer
        # the entry whose ``model_client_config.model_name`` matches it so
        # team members without an explicit ``modes.team.agents.*.model`` fall
        # back to the page-selected model instead of the first list item.
        requested = (requested_model_name or "").strip()
        if requested:
            matches: list[dict[str, Any]] = []
            for item in defaults_raw:
                if not isinstance(item, dict):
                    continue
                mcc = item.get("model_client_config") or {}
                if isinstance(mcc, dict) and mcc.get("model_name") == requested:
                    matches.append(item)
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise ValueError(
                    "requested team model name is ambiguous; provide model_ref: "
                    f"{requested!r}"
                )
            else:
                logger.warning(
                    "[TeamConfigLoader] requested model name not found; using first default: %s",
                    requested,
                )

        for item in defaults_raw:
            if isinstance(item, dict):
                return item

    legacy_default = models_raw.get("default")
    if isinstance(legacy_default, dict):
        return legacy_default

    return {}


def _build_default_model_dict(
    config_base: dict[str, Any],
    *,
    requested_model_name: str | None = None,
    requested_model_ref: str | None = None,
) -> dict[str, Any]:
    model_config = _resolve_default_model_config(
        config_base,
        requested_model_name=requested_model_name,
        requested_model_ref=requested_model_ref,
    )
    model_client_config = apply_stream_timeout_defaults(
        merge_tip_default_headers(
            dict(model_config.get("model_client_config", {}))
        )
    )
    # model_config_obj 可能是 None：模板里留空节点会被 YAML 解析成 null，
    # 用户手工清空该项也会如此。dict(None) 会抛 TypeError，故按空映射兜底。
    model_request_config = dict(model_config.get("model_config_obj") or {})

    model_name = model_client_config.get("model_name", "")
    if model_name and "model" not in model_request_config:
        model_request_config["model"] = model_name

    logger.info(
        "[TeamConfigLoader] model config loaded: model_name=%s, provider=%s",
        model_name,
        model_client_config.get("client_provider", "unknown"),
    )
    return {
        "model_client_config": model_client_config,
        "model_request_config": model_request_config,
    }


def _coerce_storage_param_value(key: str, value: Any) -> Any:
    """Best-effort type coerce for DatabaseConfig fields from YAML."""
    if key in {"db_timeout", "read_pool_size", "write_pool_size",
               "write_cache_size_kb", "read_cache_size_kb", "mmap_size_mb",
               "wal_autocheckpoint"}:
        try:
            return int(value)
        except (TypeError, ValueError):
            return value
    if key == "wal_checkpoint_interval_s":
        try:
            return float(value)
        except (TypeError, ValueError):
            return value
    if key == "db_enable_wal":
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)
    return value


def _resolve_storage_config(storage_raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize storage for TeamAgentSpec / DatabaseConfig.

    For sqlite: merge product defaults for pool/WAL knobs, keep explicit
    ``params`` overrides, and resolve ``connection_string`` to an absolute path.
    Non-sqlite types (including ``memory``) pass ``params`` through unchanged
    (aside from deepcopy) so WAL/pool knobs are not injected where they do not
    apply.
    """
    storage_dict = deepcopy(storage_raw)
    storage_type = str(storage_dict.get("type", "sqlite") or "sqlite").strip().lower()
    storage_dict["type"] = storage_type or "sqlite"

    raw_params = storage_dict.get("params")
    storage_params: dict[str, Any] = (
        dict(raw_params) if isinstance(raw_params, dict) else {}
    )

    if storage_dict["type"] == "sqlite":
        merged = dict(_SQLITE_STORAGE_DEFAULTS)
        for key, value in storage_params.items():
            if key not in _SQLITE_STORAGE_PARAM_KEYS and key != "connection_string":
                # Unknown keys are ignored (not forwarded): DatabaseConfig.model_validate
                # rejects extras. Log so typos like timeout vs db_timeout are visible.
                logger.debug(
                    "[TeamConfigLoader] ignoring unknown sqlite storage.params key=%r",
                    key,
                )
                continue
            merged[key] = _coerce_storage_param_value(key, value)
        # Always re-apply explicit connection_string (may be empty → default path).
        if "connection_string" in storage_params:
            merged["connection_string"] = storage_params.get("connection_string") or ""
        storage_params = merged
        storage_dict["params"] = storage_params

        db_path = resolve_team_sqlite_db_path({"storage": storage_dict})
        if db_path is not None:
            storage_params["connection_string"] = str(db_path)
            db_dir = db_path.parent
            if not db_dir.exists():
                db_dir.mkdir(parents=True, exist_ok=True)
                logger.info("[TeamConfigLoader] Created database directory: %s", db_dir)
        logger.info(
            "[TeamConfigLoader] sqlite storage params: db_timeout=%s read_pool=%s "
            "write_pool=%s wal_checkpoint_interval_s=%s connection_string=%s",
            storage_params.get("db_timeout"),
            storage_params.get("read_pool_size"),
            storage_params.get("write_pool_size"),
            storage_params.get("wal_checkpoint_interval_s"),
            storage_params.get("connection_string"),
        )
    else:
        storage_dict["params"] = storage_params

    return storage_dict


def build_team_database_config(config_base: dict[str, Any] | None = None) -> Any:
    """Build openjiuwen ``DatabaseConfig`` from modes.team storage (full params).

    Used by TeamMonitor fallback paths that previously only passed
    ``connection_string`` and silently dropped pool/WAL knobs.
    """
    from openjiuwen.agent_teams.tools.database.config import DatabaseConfig

    if config_base is None:
        config_base = get_config()
    team_raw = _resolve_team_raw_for_storage(config_base)
    storage_raw = team_raw.get("storage", {}) if isinstance(team_raw, dict) else {}
    if not isinstance(storage_raw, dict) or not storage_raw:
        storage_raw = {"type": "sqlite", "params": {}}
    resolved = _resolve_storage_config(storage_raw)
    params = resolved.get("params") if isinstance(resolved.get("params"), dict) else {}
    payload = {"db_type": resolved.get("type", "sqlite"), **params}
    return DatabaseConfig.model_validate(payload)


def _build_agent_defaults() -> tuple[dict[str, Any], int, float]:
    return (
        deepcopy(_DEFAULT_AGENT_WORKSPACE),
        _DEFAULT_MAX_ITERATIONS,
        _DEFAULT_COMPLETION_TIMEOUT,
    )


def _build_agent_spec_dict(
    agent_config: dict[str, Any],
    *,
    default_model: dict[str, Any],
    default_workspace: dict[str, Any],
    max_iterations: int,
    completion_timeout: float,
) -> dict[str, Any]:
    merged = deepcopy(agent_config)
    merged.setdefault("model", deepcopy(default_model))
    # Inline ``model: { model_client_config: {...} }`` (no ``ref``) skips
    # ``_resolve_agent_model_reference``; still normalize stream timeouts here.
    model_spec = merged.get("model")
    if isinstance(model_spec, dict) and isinstance(model_spec.get("model_client_config"), dict):
        model_spec["model_client_config"] = apply_stream_timeout_defaults(
            model_spec["model_client_config"]
        )
    merged.setdefault("workspace", deepcopy(default_workspace))
    merged.setdefault("max_iterations", max_iterations)
    merged.setdefault("completion_timeout", completion_timeout)
    return merged


def _log_resolved_agent_models(agents: dict[str, Any]) -> None:
    """Log final model identities without exposing credentials."""
    for agent_key, agent_spec in agents.items():
        model_spec = agent_spec.get("model") if isinstance(agent_spec, dict) else None
        if not isinstance(model_spec, dict):
            continue
        client_config = model_spec.get("model_client_config")
        if not isinstance(client_config, dict):
            client_config = {}
        request_config = model_spec.get("model_request_config")
        if not isinstance(request_config, dict):
            request_config = {}
        model_name = str(
            client_config.get("model_name") or request_config.get("model") or ""
        ).strip()
        model_ref = str(model_spec.get("ref") or "").strip()
        if not model_ref and model_name:
            model_ref = build_model_identity_reference(model_name, client_config)
        logger.info(
            "[TeamConfigLoader] member model resolved: member=%s model_name=%s model_ref=%s",
            agent_key,
            model_name or "<none>",
            model_ref or "<none>",
        )


def resolve_model_identity_reference(
    model_ref: Any,
    config_base: dict[str, Any],
) -> dict[str, Any]:
    """Resolve one stable model identity to its unique tenant-owned model entry."""
    normalized_ref = str(model_ref or "").strip().lower()
    digest = normalized_ref.removeprefix(MODEL_IDENTITY_REFERENCE_PREFIX)
    if (
        not normalized_ref.startswith(MODEL_IDENTITY_REFERENCE_PREFIX)
        or len(digest) != 64
        or any(char not in "0123456789abcdef" for char in digest)
    ):
        raise ValueError(f"invalid team model reference: {normalized_ref!r}")

    defaults = (config_base.get("models") or {}).get("defaults")
    if not isinstance(defaults, list):
        raise ValueError(f"team model reference owner is unavailable: {normalized_ref!r}")

    matches: list[dict[str, Any]] = []
    for entry in defaults:
        if not isinstance(entry, dict):
            continue
        client_config = entry.get("model_client_config")
        if not isinstance(client_config, dict):
            continue
        candidate_name = client_config.get("model_name")
        if build_model_identity_reference(candidate_name, client_config) == normalized_ref:
            matches.append(entry)
    if not matches:
        raise ValueError(f"team model reference owner not found: {normalized_ref!r}")
    if len(matches) != 1:
        raise ValueError(f"team model reference owner is ambiguous: {normalized_ref!r}")
    return matches[0]


def resolve_legacy_index_model_reference(
    model_ref: Any,
    config_base: dict[str, Any],
) -> dict[str, Any]:
    """Resolve the legacy model_name#index format used by the Web config writer."""
    normalized_ref = str(model_ref or "").strip()
    model_name, separator, index_text = normalized_ref.rpartition("#")
    if not separator or not model_name.strip():
        raise ValueError(f"invalid team model reference: {normalized_ref!r}")
    try:
        model_index = int(index_text)
    except ValueError as exc:
        raise ValueError(f"invalid team model reference index: {normalized_ref!r}") from exc

    defaults = (config_base.get("models") or {}).get("defaults")
    if not isinstance(defaults, list) or not 0 <= model_index < len(defaults):
        raise ValueError(f"team model reference index out of range: {normalized_ref!r}")
    entry = defaults[model_index]
    if not isinstance(entry, dict):
        raise ValueError(f"team model reference points to invalid entry: {normalized_ref!r}")
    client_config = entry.get("model_client_config")
    if not isinstance(client_config, dict):
        raise ValueError(f"team model reference points to invalid entry: {normalized_ref!r}")
    actual_name = str(client_config.get("model_name") or "").strip()
    if actual_name != model_name.strip():
        raise ValueError(
            "team model reference name mismatch: "
            f"expected {model_name.strip()!r}, found {actual_name!r} at index {model_index}"
        )
    return entry


def resolve_team_model_reference(
    model_ref: Any,
    config_base: dict[str, Any],
) -> dict[str, Any]:
    """Resolve stable identities and legacy index references during transition."""
    normalized_ref = str(model_ref or "").strip()
    if normalized_ref.lower().startswith(MODEL_IDENTITY_REFERENCE_PREFIX):
        return resolve_model_identity_reference(normalized_ref, config_base)
    return resolve_legacy_index_model_reference(normalized_ref, config_base)


def _resolve_agent_model_reference(
    model_raw: Any,
    config_base: dict[str, Any],
) -> dict[str, Any] | None:
    if not isinstance(model_raw, dict) or "ref" not in model_raw:
        return None

    entry = resolve_team_model_reference(model_raw.get("ref"), config_base)

    model_client_config = apply_stream_timeout_defaults(
        merge_tip_default_headers(
            deepcopy(entry.get("model_client_config") or {})
        )
    )
    actual_name = str(model_client_config.get("model_name") or "").strip()
    model_request_config = deepcopy(entry.get("model_config_obj") or {})
    request_overrides = model_raw.get("model_request_config")
    if isinstance(request_overrides, dict):
        request_overrides = deepcopy(request_overrides)
        request_overrides.pop("model", None)
        model_request_config.update(request_overrides)
    model_request_config.setdefault("model", actual_name)
    return {
        "model_client_config": model_client_config,
        "model_request_config": model_request_config,
    }


def _build_agents_config(
    team_raw: dict[str, Any],
    config_base: dict[str, Any],
    *,
    requested_model_name: str | None = None,
    requested_model_ref: str | None = None,
) -> dict[str, Any]:
    default_model = _build_default_model_dict(
        config_base,
        requested_model_name=requested_model_name,
        requested_model_ref=requested_model_ref,
    )
    default_workspace, max_iterations, completion_timeout = _build_agent_defaults()

    agents_raw = team_raw.get("agents", {})
    if not isinstance(agents_raw, dict) or not agents_raw:
        logger.warning("[TeamConfigLoader] agents config is empty, using default leader/teammate")
        agents_raw = {"leader": {}, "teammate": {}}

    top_agents = config_base.get("agents", {})
    if not isinstance(top_agents, dict):
        top_agents = {}

    agents: dict[str, Any] = {}
    for agent_key, raw_agent_config in agents_raw.items():
        if isinstance(raw_agent_config, str) and raw_agent_config.startswith("$"):
            ref_name = raw_agent_config[1:]
            if ref_name in top_agents:
                agent_config = deepcopy(top_agents[ref_name])
                logger.debug(
                    "[TeamConfigLoader] resolved agent reference $%s -> agents.%s",
                    ref_name,
                    ref_name,
                )
            else:
                logger.warning(
                    "[TeamConfigLoader] agent reference '$%s' not found in top-level agents, using defaults",
                    ref_name,
                )
                agent_config = {}
        else:
            agent_config = dict(raw_agent_config) if isinstance(raw_agent_config, dict) else {}
        has_requested_model_ref = bool(
            requested_model_ref and requested_model_ref.strip()
        )
        if has_requested_model_ref:
            agent_config["model"] = deepcopy(default_model)
        else:
            referenced_model = _resolve_agent_model_reference(agent_config.get("model"), config_base)
            if referenced_model is not None:
                agent_config["model"] = referenced_model
        # No longer auto-fill all skills from global into each member by default.
        # On spawn, each member workspace exposes only its configured skill links.
        # Team-shared skills are maintained in the team workspace skill view.
        agent_spec = _build_agent_spec_dict(
            agent_config,
            default_model=default_model,
            default_workspace=default_workspace,
            max_iterations=max_iterations,
            completion_timeout=completion_timeout,
        )
        agents[agent_key] = agent_spec

    if "leader" not in agents:
        agents["leader"] = _build_agent_spec_dict(
            {},
            default_model=default_model,
            default_workspace=default_workspace,
            max_iterations=max_iterations,
            completion_timeout=completion_timeout,
        )

    if set(agents.keys()) == {"leader"}:
        logger.info(
            "[TeamConfigLoader] agents config contains only leader; "
            "adding default teammate template"
        )
        agents["teammate"] = _build_agent_spec_dict(
            {},
            default_model=default_model,
            default_workspace=default_workspace,
            max_iterations=max_iterations,
            completion_timeout=completion_timeout,
        )

    _log_resolved_agent_models(agents)
    return agents


def _build_workspace_spec(team_raw: dict[str, Any]) -> dict[str, Any] | None:
    workspace_raw = team_raw.get("workspace")
    if not isinstance(workspace_raw, dict):
        workspace_spec = deepcopy(_DEFAULT_TEAM_WORKSPACE)
        workspace_spec.setdefault("version_control", False)
        return workspace_spec

    workspace_spec = deepcopy(workspace_raw)
    workspace_spec.setdefault("enabled", True)
    workspace_spec.setdefault("version_control", False)
    return workspace_spec


def _build_transport_spec(team_raw: dict[str, Any]) -> dict[str, Any]:
    transport_raw = team_raw.get("transport")
    if not isinstance(transport_raw, dict):
        return deepcopy(_DEFAULT_TRANSPORT)

    transport_spec = deepcopy(transport_raw)
    transport_spec.setdefault("type", "inprocess")
    return transport_spec


_TEAM_MEMBER_DISPLAY_NAME_RULE_CN = (
    "## 成员称呼规范\n"
    "面向用户可见的内容中提及团队成员时，一律使用其显示名（display_name）。"
    "member_name 是系统内部标识，仅允许用于工具参数，不得出现在正文里。"
)
_TEAM_MEMBER_DISPLAY_NAME_RULE_EN = (
    "## Member naming convention\n"
    "When mentioning team members in user-visible text, always use their display name "
    "(display_name). member_name is an internal identifier and may only appear in tool "
    "arguments; it must not appear in prose."
)


def _normalize_prompt_language(language: str | None) -> str:
    """Normalize configured locales to the ``cn|en`` set supported by Team."""
    normalized = str(language or "").strip().lower().replace("_", "-")
    if normalized == "en" or normalized.startswith("en-") or normalized == "english":
        return "en"
    if normalized in {"cn", "zh", "chinese"} or normalized.startswith("zh-"):
        return "cn"
    return "cn"


def _team_member_display_name_rule(language: str | None) -> str:
    if _normalize_prompt_language(language) == "en":
        return _TEAM_MEMBER_DISPLAY_NAME_RULE_EN
    return _TEAM_MEMBER_DISPLAY_NAME_RULE_CN


def _map_member_public_private_fields(
    raw: dict[str, Any],
    *,
    default_desc: str = "",
    language: str | None = None,
) -> dict[str, str]:
    desc = str(raw.get("desc") or raw.get("persona") or default_desc or "").strip()
    prompt = str(raw.get("prompt") or "").strip()
    if not prompt:
        prompt_parts: list[str] = []
        for value in (raw.get("persona"), raw.get("prompt_hint")):
            part = str(value or "").strip()
            if part:
                prompt_parts.append(part)
        prompt = "\n\n".join(prompt_parts)
    rule = _team_member_display_name_rule(language)
    prompt = f"{prompt}\n\n{rule}" if prompt else rule
    return {"desc": desc, "prompt": prompt}


def _build_leader_spec(
    team_raw: dict[str, Any],
    *,
    language: str | None = None,
) -> dict[str, Any]:
    leader_raw = team_raw.get("leader", {})
    leader_name = (
        str(leader_raw.get("name", "")).strip()
        or str(leader_raw.get("display_name", "")).strip()
        or "TeamLeader"
    )
    leader_spec = {
        "member_name": leader_raw.get("member_name", "team_leader"),
        "display_name": leader_raw.get("display_name", "Team Leader"),
        "name": leader_name,
    }
    leader_spec.update(
        _map_member_public_private_fields(
            leader_raw,
            default_desc="天才项目管理专家",
            language=language,
        )
    )
    return leader_spec


def _build_predefined_members(
    team_raw: dict[str, Any],
    *,
    language: str | None = None,
) -> list[dict[str, Any]]:
    predefined_members_raw = team_raw.get("predefined_members", [])
    if not isinstance(predefined_members_raw, list):
        logger.warning("[TeamConfigLoader] predefined_members must be a list, ignored")
        return []

    predefined_members: list[dict[str, Any]] = []
    for item in predefined_members_raw:
        if not isinstance(item, dict):
            continue

        member_name = str(item.get("member_name", "")).strip()
        if not member_name:
            logger.warning("[TeamConfigLoader] skipped predefined member without member_name: %s", item)
            continue

        identity_name = item.get("name") or item.get("display_name")
        if not identity_name or not str(identity_name).strip():
            logger.warning(
                "[TeamConfigLoader] skipped predefined member without name/display_name: %s",
                item,
            )
            continue

        member_spec = deepcopy(item)
        member_spec["member_name"] = member_name
        member_spec["display_name"] = str(identity_name).strip()
        member_spec.update(
            _map_member_public_private_fields(member_spec, language=language)
        )
        member_spec.pop("persona", None)
        member_spec.pop("prompt_hint", None)
        # openjiuwen TeamMemberSpec 现按 role_type 判别联合类型，缺省补 teammate
        role_type = str(member_spec.get("role_type") or "").strip()
        member_spec["role_type"] = role_type or "teammate"

        predefined_members.append(member_spec)

    return predefined_members


def _resolve_enable_permissions(config_base: dict[str, Any], team_raw: dict[str, Any]) -> bool:
    """Resolve the effective team approval-flow toggle.

    The effective value is ``permissions.enabled`` (global) AND
    ``enable_permissions`` (team-level). F_03：该值只决定**审批流**是否生效
    （折算进 team 权限配置的 ``enabled``），不再门控 rail 装配——权限 rail 恒
    挂载，disabled 时引擎仅按 always_on_components（host_guard 底线）判定，
    总开关裁决在 agent_shield 引擎内完成。
    """
    global_enabled = bool((config_base.get("permissions") or {}).get("enabled", False))
    team_enabled = bool(team_raw.get("enable_permissions", False))
    return global_enabled and team_enabled


def _apply_swarmflow_budget(spec_dict: dict[str, Any], raw_value: Any) -> None:
    """Validate and apply ``swarmflow_budget`` to *spec_dict* in-place.

    Only positive integers are accepted. Invalid / non-positive values are
    logged and silently dropped (the key is removed from *spec_dict*).
    """
    if raw_value is None:
        return
    try:
        budget_value = int(raw_value)
    except (ValueError, TypeError):
        logger.warning(
            "[TeamConfigLoader] invalid swarmflow_budget %r, ignored",
            raw_value,
        )
        spec_dict.pop("swarmflow_budget", None)
        return
    if budget_value <= 0:
        logger.warning(
            "[TeamConfigLoader] swarmflow_budget must be positive, got %r, ignored",
            raw_value,
        )
        spec_dict.pop("swarmflow_budget", None)
        return
    spec_dict["swarmflow_budget"] = budget_value


def load_team_spec_dict(
    config_base: dict[str, Any] | None = None,
    *,
    requested_model_name: str | None = None,
    requested_model_ref: str | None = None,
    template_id: str | None = None,
    template_snapshot: dict[str, Any] | None = None,
    strict_template: bool = False,
) -> dict[str, Any]:
    """Load team config and build a TeamAgentSpec-compatible dict.

    ``requested_model_ref`` is authoritative and applies the resolved model to
    every member. A name-only request remains a compatibility fallback for
    members without an explicit model.
    """
    if config_base is None:
        config_base = get_config()
    if isinstance(template_snapshot, dict) and template_snapshot:
        team_raw = deepcopy(template_snapshot)
        resolved_template_id = (
            str(template_id or "").strip()
            or str(team_raw.get("team_name") or "").strip()
            or str(team_raw.get("name") or "").strip()
            or "team"
        )
    else:
        resolved_template_id, team_raw = _select_modes_team(
            config_base,
            template_id=template_id,
            strict_template=strict_template,
        )

    if not team_raw:
        logger.warning("[TeamConfigLoader] no modes.team config found, using defaults")
        team_raw = {}

    agents = _build_agents_config(
        team_raw,
        config_base,
        requested_model_name=requested_model_name,
        requested_model_ref=requested_model_ref,
    )
    spec_dict = deepcopy(team_raw)
    spec_dict.pop("enable_team_plan", None)

    spec_dict["team_name"] = str(team_raw.get("team_name") or resolved_template_id or "team").strip() or "team"
    spec_dict["lifecycle"] = team_raw.get("lifecycle", "persistent")
    spec_dict.setdefault("enable_taskless_completion", True)
    spec_dict["teammate_mode"] = team_raw.get("teammate_mode", "build_mode")
    spec_dict["spawn_mode"] = team_raw.get("spawn_mode", "inprocess")
    spec_dict["enable_hitt"] = team_raw.get("enable_hitt", True)
    spec_dict["enable_permissions"] = _resolve_enable_permissions(config_base, team_raw)
    configured_debate_rounds = team_raw.get("max_debate_rounds")
    spec_dict["max_debate_rounds"] = (
        _DEFAULT_MAX_DEBATE_ROUNDS if configured_debate_rounds is None else configured_debate_rounds
    )
    # Session-level budget ceilings are opt-in only. Product defaults used to
    # force 30 / 300 / 2M and cut long autonomous delivery runs in ~15 min;
    # leave unset/null so agent-core skips SessionBudgetRail. Templates may
    # still set any of the three explicitly. Debate peer-cap stays on via
    # max_debate_rounds above.
    spec_dict["max_total_rounds"] = team_raw.get("max_total_rounds")
    spec_dict["max_total_messages"] = team_raw.get("max_total_messages")
    spec_dict["token_budget"] = team_raw.get("token_budget")
    _apply_swarmflow_budget(spec_dict, team_raw.get("swarmflow_budget"))
    # Team-level key forcing swarmflow workers into progressive exposure; the
    # spec field is named progressive_tool on the engine side. Leader /
    # teammate members (and, through the teammate base spec, workers) follow
    # the top-level progressive_tool_enabled switch in config_specs instead.
    spec_dict["progressive_tool"] = bool(spec_dict.pop("swarmflow_progressive_tool", False))
    language = _normalize_prompt_language(config_base.get("preferred_language"))
    spec_dict["leader"] = _build_leader_spec(team_raw, language=language)
    spec_dict["agents"] = agents
    spec_dict["language"] = language

    workspace_spec = _build_workspace_spec(team_raw)
    if workspace_spec is not None:
        spec_dict["workspace"] = workspace_spec

    spec_dict["transport"] = _build_transport_spec(team_raw)

    predefined_members = _build_predefined_members(team_raw, language=language)
    if predefined_members:
        spec_dict["predefined_members"] = predefined_members
    elif "predefined_members" in spec_dict:
        spec_dict.pop("predefined_members", None)

    storage_raw = team_raw.get("storage", {})
    if storage_raw:
        spec_dict["storage"] = _resolve_storage_config(storage_raw)

    logger.info(
        "[TeamConfigLoader] team config loaded: team_name=%s, lifecycle=%s, agents=%s, predefined_members=%s",
        spec_dict["team_name"],
        spec_dict["lifecycle"],
        list(agents.keys()),
        [item["member_name"] for item in predefined_members],
    )
    return spec_dict
