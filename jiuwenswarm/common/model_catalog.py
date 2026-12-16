"""Unified read-only catalog for defaults, AgentOS models, and model groups."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_gateway.common.model_selection import ModelSelection

from jiuwenswarm.common.config import get_config, load_models_config
from jiuwenswarm.common.model_errors import MODEL_RUNTIME_UNAVAILABLE, MODEL_SELECTION_NOT_FOUND, ModelSelectionError

logger = logging.getLogger(__name__)

_PUBLIC_GROUP_KEYS = (
    "model_group_id",
    "display_name",
    "enabled",
    "is_default",
    "routes",
    "request_config",
)
_PUBLIC_GROUP_TIMEOUT_KEYS = (
    "timeout_seconds", "stream_first_chunk_timeout", "stream_idle_timeout",
)


def _read_session_selection(path: Path) -> dict[str, Any] | None:
    try:
        metadata = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("Failed to read session model selection from %s", path, exc_info=True)
        raise
    if not isinstance(metadata, dict):
        raise ValueError("session metadata must be an object")
    value = metadata.get("model_selection")
    return value if isinstance(value, dict) else None


def _matches(selection: ModelSelection, value: Any) -> bool:
    return (
        isinstance(value, dict)
        and value.get("type") == selection.type
        and value.get("id") == selection.id
    )


def _find_embedded_selections(
    value: Any,
    selection: ModelSelection,
    *,
    scope: str,
    path: tuple[str, ...] = (),
    owner_id: str = "",
) -> list[SelectionReference]:
    """Find stable selections in Agent/Team configuration trees."""
    refs: list[SelectionReference] = []
    if isinstance(value, dict):
        current_owner = str(value.get("id") or value.get("name") or owner_id)
        if _matches(selection, value.get("model_selection")):
            scope_id = current_owner or ".".join(path) or scope
            refs.append(SelectionReference(scope, scope_id))
        for key, child in value.items():
            refs.extend(_find_embedded_selections(
                child, selection, scope=scope, path=(*path, str(key)), owner_id=current_owner,
            ))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            refs.extend(_find_embedded_selections(
                child, selection, scope=scope, path=(*path, str(index)), owner_id=owner_id,
            ))
    return refs


@dataclass(frozen=True)
class SelectionReference:
    scope: str
    scope_id: str


class ModelCatalog:
    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = config if config is not None else get_config()
        self.snapshot = load_models_config(self.config)

    def get_model(self, model_id: str) -> dict[str, Any]:
        hit = self.snapshot["by_id"].get(model_id)
        if hit is None:
            raise ModelSelectionError(MODEL_SELECTION_NOT_FOUND, f"unknown model_id {model_id!r}")
        return hit

    def get_group(self, group_id: str) -> dict[str, Any]:
        for group in self.snapshot["groups"]:
            if isinstance(group, dict) and group.get("model_group_id") == group_id:
                return group
        raise ModelSelectionError(MODEL_SELECTION_NOT_FOUND, f"unknown model_group_id {group_id!r}")

    def group_display_name(self, group_id: str) -> str:
        """A model group's display name, falling back to its id.

        The single naming source for every surface that names a model group
        (runtime state file, team pool metadata, runtime prompt): falling
        back to the id keeps a catalog miss from ever failing the caller.
        """
        group = self.get_group(group_id)
        return str(group.get("display_name") or "").strip() or group_id

    def has_selection(self, selection: ModelSelection) -> bool:
        """Whether a saved selection still names a model, group, and route."""
        if selection.type == "model":
            return selection.id in self.snapshot["by_id"]
        for group in self.snapshot["groups"]:
            if not isinstance(group, dict) or group.get("model_group_id") != selection.id:
                continue
            return selection.route_id is None or any(
                isinstance(route, dict) and route.get("route_id") == selection.route_id
                for route in group.get("routes") or []
            )
        return False

    @staticmethod
    def _safe_model(entry: dict[str, Any], source: str) -> dict[str, Any]:
        mcc = entry.get("model_client_config") or {}
        mco = entry.get("model_config_obj") or {}
        return {
            "model_id": entry.get("model_id"), "alias": entry.get("alias", ""),
            "model_name": mcc.get("model_name", ""), "provider": mcc.get("client_provider", ""),
            "source": source, "is_agentos": source == "agentos", "is_default": bool(entry.get("is_default")),
            "enabled": bool(mcc.get("model_name")), "context_window": mco.get("context_window"),
        }

    def list_public_models(self) -> list[dict[str, Any]]:
        result = []
        for source in ("defaults", "agentos"):
            for entry in self.snapshot[source]:
                if isinstance(entry, dict) and entry.get("model_id"):
                    result.append(self._safe_model(entry, source))
        return result

    def get_public_model_detail(self, model_id: str, *, include_api_key: bool = False) -> dict[str, Any]:
        """Return model details, optionally including a user-configured API key.

        Updates are merge-based, so omitted write-only fields remain unchanged.
        AgentOS models are intentionally exposed as read-only catalog entries.
        Editing may include the decrypted API key of a user-configured model.
        """
        from jiuwenswarm.common.auth.model_catalog import is_login_model

        hit = self.get_model(model_id)
        entry = deepcopy(hit["entry"])
        model_config = entry.get("model_config_obj")
        if isinstance(model_config, dict) and isinstance(model_config.get("reasoning_level"), bool):
            model_config["reasoning_level"] = "on" if model_config["reasoning_level"] else "off"
        expose_api_key = (
            include_api_key and hit["source"] == "defaults"
            and not is_login_model(entry) and entry.get("imported_model") is not True
        )
        client = entry.get("model_client_config") or {}
        # The edit dialog requires these strings even for an empty YAML model.
        # Normalize only the response; retain the original persisted values.
        client["model_name"] = str(client.get("model_name") or "")
        client["api_base"] = str(client.get("api_base") or "")
        for key in ("vendor_key", "plan"):
            if not client.get(key) and key in entry:
                client[key] = entry[key]
        # The catalog snapshot comes from get_config(), where resolve_env_vars
        # has already replaced an exec: reference with its resolved plaintext.
        # Echoing that would leak the secret, and a later save would overwrite
        # the reference with stale plaintext. For reference entries only, the
        # api_key shown to the edit dialog comes from the raw file (the
        # reference string itself); every other form keeps the resolved-chain
        # display it always had (see raw_api_key_by_model_id).
        if expose_api_key and "api_key" in client:
            from jiuwenswarm.common.config import raw_api_key_by_model_id

            raw_key = raw_api_key_by_model_id(model_id)
            if raw_key is not None:
                client["api_key"] = raw_key
        entry["model_client_config"] = client
        write_only_fields: list[str] = []
        if isinstance(client, dict):
            if "api_key" in client and not expose_api_key:
                client.pop("api_key", None)
                write_only_fields.append("model_client_config.api_key")
            if "custom_headers" in client:
                client.pop("custom_headers", None)
                write_only_fields.append("model_client_config.custom_headers")
        entry["source"] = hit["source"]
        entry["is_agentos"] = hit["source"] == "agentos"
        entry["read_only"] = hit["source"] == "agentos"
        entry["write_only_fields"] = write_only_fields
        return entry

    def list_public_groups(self) -> list[dict[str, Any]]:
        result = []
        for group in self.snapshot["groups"]:
            if not isinstance(group, dict):
                continue
            public = {}
            for key in _PUBLIC_GROUP_KEYS:
                value = deepcopy(group.get(key))
                public[key] = value
            routing = group.get("routing")
            if isinstance(routing, dict):
                timeouts = {
                    key: deepcopy(routing[key])
                    for key in _PUBLIC_GROUP_TIMEOUT_KEYS
                    if key in routing
                }
                if timeouts:
                    public["routing"] = timeouts
            result.append(public)
        return result

    def find_references(self, selection: ModelSelection, *, include_cron: bool = True) -> list[SelectionReference]:
        refs: list[SelectionReference] = []
        if selection.type == "model":
            for group in self.snapshot["groups"]:
                routes = group.get("routes") or []
                if any(isinstance(route, dict) and route.get("model_id") == selection.id for route in routes):
                    refs.append(SelectionReference("model_group", str(group.get("model_group_id") or "")))
        try:
            from jiuwenswarm.common.utils import get_agent_sessions_dir
            root = get_agent_sessions_dir()
            if root.exists():
                for directory in root.iterdir():
                    path = directory / "metadata.json"
                    if not path.is_file():
                        continue
                    value = _read_session_selection(path)
                    if _matches(selection, value):
                        refs.append(SelectionReference("session", directory.name))
        except (OSError, ValueError, RuntimeError) as exc:
            logger.warning("Failed to scan session model references", exc_info=True)
            # An incomplete scan cannot prove that a resource is safe to delete.
            raise ModelSelectionError(
                MODEL_RUNTIME_UNAVAILABLE,
                "Cannot check model references: session metadata is unreadable or invalid; repair it and retry",
            ) from exc
        try:
            from jiuwenswarm.common.utils import get_cron_jobs_path
            path = get_cron_jobs_path()
            data = json.loads(path.read_text(encoding="utf-8")) if include_cron and path.is_file() else []
            items = data.get("jobs", []) if isinstance(data, dict) else data
            for item in items if isinstance(items, list) else []:
                value = item.get("model_selection") if isinstance(item, dict) else None
                if _matches(selection, value):
                    refs.append(SelectionReference("cron", str(item.get("id") or "")))
        except (OSError, ValueError) as exc:
            logger.warning("Failed to scan cron model references", exc_info=True)
            raise ModelSelectionError(
                MODEL_RUNTIME_UNAVAILABLE,
                "Cannot check model references: cron data is unreadable or invalid; repair it and retry",
            ) from exc
        refs.extend(_find_embedded_selections(self.config.get("agents"), selection, scope="agent"))
        refs.extend(_find_embedded_selections(self.config.get("team"), selection, scope="team"))
        # A malformed tree can contain the same selection through aliases. Keep
        # the public result deterministic and avoid duplicate delete warnings.
        return list(dict.fromkeys(refs))


_MODEL_FIELDS = frozenset({
    "alias", "context_window_tokens", "endpoint_profile", "imported_model", "is_agentos", "is_default", "is_free", "max_tokens",
    "model_id", "model_name", "model_provider", "origin_index", "plan", "read_only", "reasoning_level",
    "source", "temperature", "timeout", "vendor_key",
})
_GROUP_FIELDS = frozenset({
    "model_group_id", "display_name", "enabled", "is_default", "strategy", "origin_index", "model_group_name",
})
_GROUP_ROUTE_FIELDS = frozenset({"route_id", "model_id", "enabled", "tpm", "rpm", "timeout"})


def _public_scalars(row: dict, fields: frozenset[str]) -> dict:
    return {key: value for key, value in row.items()
            if key in fields and (value is None or isinstance(value, (str, int, float, bool)))}


def display_models(payload: object) -> dict:
    """Return the public fields of a catalog, excluding credentials and endpoints."""
    if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
        raise ValueError("Invalid models.list response")
    public = {
        "models": [
            _public_scalars(item, _MODEL_FIELDS)
            for item in payload["models"] if isinstance(item, dict) and isinstance(item.get("model_name"), str)
        ],
        "active_model": payload.get("active_model") if isinstance(payload.get("active_model"), str) else "",
    }
    groups = payload.get("model_groups")
    if isinstance(groups, list):
        public["model_groups"] = [
            {**_public_scalars(group, _GROUP_FIELDS), "routes": [
                _public_scalars(route, _GROUP_ROUTE_FIELDS) for route in group["routes"] if isinstance(route, dict)
            ]}
            for group in groups if isinstance(group, dict) and isinstance(group.get("routes"), list)
        ]
    return public
