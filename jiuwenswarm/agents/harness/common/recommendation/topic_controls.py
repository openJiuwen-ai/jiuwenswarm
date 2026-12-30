# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Local recommendation consent and history ingestion boundary."""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.llm.utils.provider_utils import (
    is_openai_account_provider,
)

from jiuwenswarm.agents.harness.common.recommendation.topic_model import (
    ArkBackgroundConfig,
)
from jiuwenswarm.common.auth.model_catalog import is_login_model
from jiuwenswarm.common.config import (
    get_config,
    get_default_models,
    update_config,
)
from jiuwenswarm.common.context_window import parse_positive_int
from jiuwenswarm.common.paths import get_agent_workspace_dir

logger = logging.getLogger(__name__)

FOLLOW_MAIN_MODEL = "follow_main"
# The topic chain's window for a chosen model whose entry leaves it unset.
RECOMMENDATION_CONTEXT_WINDOW_TOKENS = 131_072

# The consent boundary and the deletion epoch are state, not configuration: they live beside the
# recommendation data, where they outlive `TopicStarterStore.delete_recommendation_data()` -- the
# epoch has to survive the deletion it marks.
_CONSENT_DB_NAME = "recommendation.db"
_CONSENT_TABLE = "recommendation_consent_state"
_CONSENT_BUSY_TIMEOUT_SECONDS = 5.0
# sqlite3 reports a store that predates the row as this, with no error code to match on.
_MISSING_TABLE = "no such table"
# Retired `recommendation.enabled` wordings whose consent the one-off migration still honours.
_LEGACY_ACCEPTED_CONSENT_VERSIONS = frozenset(
    {"recommendation-consent-v1", "recommendation-consent-v2"}
)


def _unset_consent() -> dict[str, Any]:
    """A fresh "nothing was ever recorded" state; callers may edit what they get."""

    return {"history_after": None, "deleted_at": None}


def _recorded_float(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _consent_db_path(store: Any = None) -> Path:
    """The file the consent row shares with the recommendation data it governs."""

    path = getattr(store, "path", None)
    return Path(path) if path is not None else get_agent_workspace_dir() / _CONSENT_DB_NAME


def _consent_state(store: Any = None) -> dict[str, Any]:
    """The recorded boundary and epoch, ``None`` when there is nothing to read.

    A read never materialises the database and never raises: a missing, locked or damaged store
    degrades to "nothing recorded", which hides history rather than exposing unconsented turns.
    """

    path = _consent_db_path(store)
    try:
        if not path.exists():
            return _unset_consent()
        with sqlite3.connect(path) as connection:
            row = connection.execute(
                f"SELECT history_after, deleted_at FROM {_CONSENT_TABLE} WHERE id = 1"
            ).fetchone()
    except sqlite3.OperationalError as exc:
        # The row is created on the first opt-in, so a store that predates it is normal.
        if _MISSING_TABLE not in str(exc):
            logger.warning("[Recommendation] consent state unreadable at %s: %s", path, exc)
        return _unset_consent()
    except Exception as exc:  # noqa: BLE001 - a damaged store must not break the caller
        logger.warning("[Recommendation] consent state unreadable at %s: %s", path, exc)
        return _unset_consent()
    if row is None:
        return _unset_consent()
    return {"history_after": _recorded_float(row[0]), "deleted_at": _recorded_float(row[1])}


class RecommendationConsentStore:
    """The consent boundary and deletion epoch, one mutable row beside the recommendation data.

    A sibling of `TopicStarterStore` on the same file rather than a third table on it: the row
    must survive `delete_recommendation_data()`, which the deletion epoch is recorded against.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {_CONSENT_TABLE} (
                    id            INTEGER PRIMARY KEY CHECK (id = 1),
                    history_after REAL,
                    deleted_at    REAL,
                    updated_at    REAL NOT NULL
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.path, timeout=_CONSENT_BUSY_TIMEOUT_SECONDS,
        )
        connection.execute(f"PRAGMA busy_timeout = {int(_CONSENT_BUSY_TIMEOUT_SECONDS * 1000)}")
        return connection

    def save(self, *, history_after: float | None, deleted_at: float | None,
             now: float) -> dict[str, Any]:
        """Record the boundary and epoch as one write, so the two cannot drift apart."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                f"""
                INSERT INTO {_CONSENT_TABLE} (id, history_after, deleted_at, updated_at)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    history_after = excluded.history_after,
                    deleted_at    = excluded.deleted_at,
                    updated_at    = excluded.updated_at
                """,
                (history_after, deleted_at, now),
            )
        return {"history_after": history_after, "deleted_at": deleted_at}


# ``get_config`` re-reads and parses config.yaml; the stage invoker asks for the
# language on every model call. Cache it briefly and clear it on a locale save.
_LANGUAGE_CACHE: tuple[float, str] | None = None
_LANGUAGE_CACHE_TTL_SECONDS = 2.0


def clear_recommendation_language_cache() -> None:
    global _LANGUAGE_CACHE
    _LANGUAGE_CACHE = None


def recommendation_language() -> str:
    """The language user-visible recommendation copy must use."""

    from jiuwenswarm.enterprise.config.preferred_language import (
        configured_preferred_language,
        resolve_preferred_language,
    )
    from jiuwenswarm.enterprise.edition import is_enterprise

    # Welcome-page cards are UI copy. Enterprise turns overwrite the request
    # memo with the conversation language, so read the interface preference.
    # Do not reuse a process-wide cache across users.
    if is_enterprise():
        return configured_preferred_language()

    global _LANGUAGE_CACHE
    now = time.monotonic()
    cached = _LANGUAGE_CACHE
    if cached is not None and now - cached[0] < _LANGUAGE_CACHE_TTL_SECONDS:
        return cached[1]
    language = resolve_preferred_language()
    _LANGUAGE_CACHE = (now, language)
    return language


def load_recommendation_controls(store: Any = None) -> dict[str, Any]:
    """The switches as resolved, plus the recorded consent boundary and deletion epoch."""

    from jiuwenswarm.agents.harness.common.recommendation.switches import (
        is_topic_recommendation_enabled,
    )
    from jiuwenswarm.common.recommendation_config_source import (
        get_recommendation_config,
    )

    config = get_recommendation_config()
    value = config.get("recommendation", {})
    result = dict(value) if isinstance(value, dict) else {}
    # Do not pass the process yaml back in: that would skip the enterprise snapshot.
    result["enabled"] = is_topic_recommendation_enabled()
    result.update(_consent_state(store))
    return result


def save_recommendation_controls(*, enabled: bool, include_history: bool = False,
                                 deleted: bool = False, now: float,
                                 store: Any = None) -> dict[str, Any]:
    """Record the consent boundary, and on deletion the epoch that retires its predecessors.

    Writes no configuration: the switches have one writer, the settings-panel path.
    """

    current = _consent_state(store)
    boundary = current["history_after"]
    if deleted:
        boundary = now
    elif enabled and include_history:
        boundary = 0.0
    elif enabled and boundary is None:
        boundary = now
    epoch = now if deleted else current["deleted_at"]
    RecommendationConsentStore(_consent_db_path(store)).save(
        history_after=boundary, deleted_at=epoch, now=now,
    )
    return {**load_recommendation_controls(store), "enabled": enabled,
            "history_after": boundary, "deleted_at": epoch}


def freeze_consent_boundary(now: float, store: Any = None) -> None:
    """Freeze the history boundary when topic recommendation is first turned on.

    Kept on the same path that flips the switch: a boundary recorded afterwards would leave a
    window in which the feature reads as on while every recorded turn is still hidden.
    """

    current = _consent_state(store)
    if current["history_after"] is None:
        RecommendationConsentStore(_consent_db_path(store)).save(
            history_after=now, deleted_at=current["deleted_at"], now=now,
        )


def repair_missing_consent_boundary(now: float | None = None, store: Any = None) -> bool:
    """Freeze a missing boundary when topics are already enabled.

    ``topic_enabled`` can land in YAML without the store-side freeze (settings write through
    ``common.recommendation_switches`` before the agent hook is registered). Across restarts the
    switch stays on while ``history_after`` stays ``None``, so every turn is excluded and
    generation abstains with ``no_eligible_history``. Repair freezes at ``now``; earlier turns
    stay outside the boundary unless the user opts into include-history.
    """

    from jiuwenswarm.agents.harness.common.recommendation.switches import (
        is_topic_recommendation_enabled,
    )

    if not is_topic_recommendation_enabled():
        return False
    if _consent_state(store)["history_after"] is not None:
        return False
    moment = time.time() if now is None else now
    freeze_consent_boundary(moment, store=store)
    logger.info(
        "[Recommendation] repaired missing consent boundary at history_after=%s",
        moment,
    )
    return True


def migrate_legacy_recommendation_switches() -> bool:
    """Retire ``recommendation.enabled`` onto the two switches it used to drive.

    The retired key drove both switches and only counted after an accepted consent wording, so a
    config carrying it without one migrates to the code default. The split keys are written
    explicitly: the template merge that follows would otherwise add its own ``null`` and the
    user's choice would be read as "unset".
    """

    from jiuwenswarm.agents.harness.common.recommendation.switches import (
        resolve_recommendation_switch,
    )

    section = get_config().get("recommendation")
    if not isinstance(section, dict) or "enabled" not in section:
        return False
    legacy = (
        resolve_recommendation_switch(section.get("enabled"), False)
        if section.get("consent_version") in _LEGACY_ACCEPTED_CONSENT_VERSIONS
        else False
    )

    def mutate(config: dict[str, Any]) -> dict[str, Any]:
        target = config.get("recommendation")
        if isinstance(target, dict):
            for key in ("topic_enabled", "prompt_enabled"):
                # A switch the user already chose wins; the template's ``null`` does not.
                if target.get(key) is None:
                    target[key] = legacy
            target.pop("enabled", None)
            target.pop("consent_version", None)
        return config

    update_config(mutate)
    logger.info("[Recommendation] migrated the retired 'enabled' key to the split switches")
    return True


def migrate_recommendation_consent_state() -> bool:
    """Move the consent boundary and deletion epoch out of config.yaml into the store.

    Also drops the retired write clock: nothing reads it, and leaving it behind would keep the
    configuration looking as though it still carried state.
    """

    section = get_config().get("recommendation")
    if not isinstance(section, dict):
        return False
    if not {"history_after", "deleted_at", "updated_at"} & set(section):
        return False
    boundary = _recorded_float(section.get("history_after"))
    epoch = _recorded_float(section.get("deleted_at"))
    if boundary is not None or epoch is not None:
        current = _consent_state()
        try:
            RecommendationConsentStore(_consent_db_path()).save(
                history_after=boundary if boundary is not None else current["history_after"],
                deleted_at=epoch if epoch is not None else current["deleted_at"],
                now=time.time(),
            )
        except Exception as exc:  # noqa: BLE001 - keep the config keys rather than lose the state
            logger.warning("[Recommendation] consent state not migrated: %s", exc)
            return False

    def mutate(config: dict[str, Any]) -> dict[str, Any]:
        target = config.get("recommendation")
        if isinstance(target, dict):
            target.pop("history_after", None)
            target.pop("deleted_at", None)
            target.pop("updated_at", None)
        return config

    update_config(mutate)
    return True


def _model_name(entry: dict[str, Any]) -> str:
    return str((entry.get("model_client_config") or {}).get("model_name") or "").strip()


def _unusable_reason(entry: dict[str, Any]) -> str | None:
    """Why the topic chain cannot call a chat model: it sends OpenAI chat completions with the key in config."""
    provider = str((entry.get("model_client_config") or {}).get("client_provider") or "")
    if entry.get("is_free"):
        return "free"
    if is_login_model(entry) or is_openai_account_provider(provider):
        return "login_required"
    if provider != "OpenAI":
        return "incompatible"
    return None


def _runtime_config() -> dict[str, Any]:
    """开关和选题模型读同一份配置：快照、企业 fail closed、或个人版 yaml。"""

    from jiuwenswarm.common.recommendation_config_source import (
        get_recommendation_config,
    )

    return get_recommendation_config()


def _chosen_entry(config: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return only the explicitly chosen entry, never an implicit chat model."""
    section = config.get("recommendation")
    model_id = str(section.get("model") or "") if isinstance(section, dict) else ""
    if model_id in ("", FOLLOW_MAIN_MODEL):
        return None
    return next((entry for entry in entries if str(entry.get("model_id") or "") == model_id), None)


def recommendation_model_options(auth_session: str | None) -> dict[str, Any]:
    """Status fields for the active topic model only; do not list the chat catalog.

    Dedicated ``model_config`` is the product path. A legacy ``recommendation.model``
    binding reports its id only when that entry still exists in the chat catalog.
    ``model_options`` stays empty so status no longer ships every configured chat
    model to the UI.
    """

    del auth_session
    dedicated = recommendation_model_configuration()
    dedicated_name = str(dedicated.get("model") or "").strip()
    if dedicated_name:
        return {
            "configured_model": dedicated_name,
            "selected_model": dedicated_name,
            "model_options": [],
        }
    config = _runtime_config()
    section = config.get("recommendation") or {}
    model_id = str(section.get("model") or "").strip() if isinstance(section, dict) else ""
    if model_id in ("", FOLLOW_MAIN_MODEL):
        model_id = ""
    elif not any(
        str(entry.get("model_id") or "") == model_id
        for entry in get_default_models(config)
    ):
        # Stale binding: not selected and not inherited as a chat model.
        model_id = ""
    return {
        "configured_model": model_id,
        "selected_model": model_id,
        "model_options": [],
    }


def save_recommendation_model(model: str) -> bool:
    """Keep a model id, or clear the binding and disable topics for an empty id."""
    # Clearing a binding must not depend on the old model still being available or usable.
    if model:
        entries = [entry for entry in get_default_models(get_config()) if _model_name(entry)]
        entry = next((entry for entry in entries if str(entry.get("model_id") or "") == model), None)
        if entry is None or _unusable_reason(entry) is not None:
            return False

    def mutate(config: dict[str, Any]) -> dict[str, Any]:
        section = config.get("recommendation")
        if not isinstance(section, dict):
            section = config["recommendation"] = {}
        section["model"] = model
        if not model:
            section.pop("model_config", None)
            section["topic_enabled"] = False
        return config
    update_config(mutate)
    return True


def recommendation_model_configuration(*, include_api_key: bool = False) -> dict[str, Any]:
    """Return dedicated configuration, optionally including the key for editing."""
    section = _runtime_config().get("recommendation") or {}
    stored = section.get("model_config") if isinstance(section, dict) else None
    if not isinstance(stored, dict):
        return {}
    payload = {
        key: value
        for key, value in stored.items()
        if key != "api_key" or include_api_key
    }
    payload["has_api_key"] = bool(stored.get("api_key"))
    # Settings always edits an explicit window; legacy rows fall back here.
    payload["context_window_tokens"] = (
        parse_positive_int(stored.get("context_window_tokens"))
        or RECOMMENDATION_CONTEXT_WINDOW_TOKENS
    )
    return payload


def save_recommendation_model_configuration(values: dict[str, Any]) -> bool:
    """Save an independent OpenAI-compatible connection, never a chat catalog entry."""
    fields = ("model", "provider", "api_base", "api_key", "vendor_key", "plan", "endpoint_profile")
    if any(key in values and not isinstance(values[key], str) for key in fields):
        return False
    clean = {key: str(values.get(key) or "").strip() for key in fields}
    if clean["provider"] != "OpenAI" or not clean["model"] or len(clean["model"]) > 100:
        return False
    if not clean["api_base"].startswith(("http://", "https://")) or len(clean["api_base"]) > 512:
        return False
    context_window_tokens = parse_positive_int(values.get("context_window_tokens"))
    if context_window_tokens is None:
        return False
    section = get_config().get("recommendation") or {}
    previous = (section.get("model_config") or {}) if isinstance(section, dict) else {}
    if not clean["api_key"] and isinstance(previous, dict):
        if all(clean[key] == previous.get(key) for key in ("api_base", "provider", "vendor_key", "plan")):
            clean["api_key"] = str(previous.get("api_key") or "")
    if not clean["api_key"] or len(clean["api_key"]) > 2048:
        return False
    clean["context_window_tokens"] = context_window_tokens

    def mutate(config: dict[str, Any]) -> dict[str, Any]:
        target = config.get("recommendation")
        if not isinstance(target, dict):
            target = config["recommendation"] = {}
        target["model_config"] = clean
        target["model"] = ""
        return config

    update_config(mutate)
    return True


def recommendation_model_config(environ: Any = None) -> ArkBackgroundConfig | None:
    """The topic chain's model: a complete environment override, else the chat model chosen in settings.

    The override applies only when ``ARK_API_KEY``, ``ARK_MODEL``, ``ARK_BASE_URL`` and
    ``ARK_CONTEXT_WINDOW_TOKENS`` are all set. Otherwise the choice is one configured
    model id. An unset choice or a legacy ``follow_main`` value has no model.
    Name, endpoint, key and window come from the explicit entry. None when
    that model cannot be called this way.
    """
    from jiuwenswarm.common.reasoning_config import resolve_sampling_override

    override = ArkBackgroundConfig.from_environ(environ)
    if override is not None:
        return override
    # 企业路径：快照里已有模板 model id + 合并后的模型表；勿再读裸 yaml。
    config = _runtime_config()
    section = config.get("recommendation") or {}
    dedicated = section.get("model_config") if isinstance(section, dict) else None
    if isinstance(dedicated, dict):
        if not all(dedicated.get(key) for key in ("api_key", "api_base", "model")):
            return None
        # Endpoints with mandated sampling (Kimi) reject the deterministic 0.0
        # default; their required values win over the background defaults.
        sampling = resolve_sampling_override(dedicated["api_base"], dedicated["model"]) or {}
        return ArkBackgroundConfig(
            api_key=dedicated["api_key"],
            model=dedicated["model"],
            base_url=dedicated["api_base"],
            temperature=float(sampling.get("temperature", 0.0)),
            top_p=float(sampling.get("top_p", 1.0)),
            context_window_tokens=(
                parse_positive_int(dedicated.get("context_window_tokens"))
                or RECOMMENDATION_CONTEXT_WINDOW_TOKENS
            ),
            client_provider=str(dedicated.get("provider") or "OpenAI"),
            endpoint_profile=str(dedicated.get("endpoint_profile") or "").strip() or None,
        )
    entries = [entry for entry in get_default_models(config) if _model_name(entry)]
    entry = _chosen_entry(config, entries)
    if entry is None or _unusable_reason(entry) is not None:
        return None
    client = entry.get("model_client_config") or {}
    api_key = str(client.get("api_key") or "").strip()
    base_url = str(client.get("api_base") or "").strip()
    if not api_key or not base_url:
        return None
    model_name = _model_name(entry)
    sampling = resolve_sampling_override(base_url, model_name) or {}
    return ArkBackgroundConfig(
        api_key=api_key,
        model=model_name,
        base_url=base_url,
        temperature=float(sampling.get("temperature", 0.0)),
        top_p=float(sampling.get("top_p", 1.0)),
        context_window_tokens=parse_positive_int((entry.get("model_config_obj") or {}).get("context_window"))
        or RECOMMENDATION_CONTEXT_WINDOW_TOKENS,
        client_provider=str(client.get("client_provider") or "OpenAI"),
        endpoint_profile=str(client.get("endpoint_profile") or "").strip() or None,
    )


def permitted_at(timestamp: Any, control: dict[str, Any]) -> bool:
    """Whether a request made at ``timestamp`` is inside the recommendation consent boundary."""
    boundary = control.get("history_after")
    return boundary == 0 or (boundary is not None and type(timestamp) in (int, float) and timestamp > boundary)


def permitted_recommendation_history(
    records: list[dict[str, Any]], control: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Hide unconsented requests without changing physical source ordinals.

    A turn another Session's Agent or a Heartbeat started is hidden too: the person did not
    ask it. A caller filtering many sessions at once passes the controls it already loaded.
    """
    from jiuwenswarm.server.runtime.session.session_history import (
        is_agent_initiated_record,
    )
    if control is None:
        control = load_recommendation_controls()
    agent_requests = {
        str(row.get("request_id") or "") for row in records
        if row.get("role") in {"user", "human"} and is_agent_initiated_record(row)
    }
    whole_history = control.get("history_after") == 0
    if whole_history and not agent_requests:
        return records
    allowed_requests = {
        str(row.get("request_id") or "") for row in records
        if row.get("role") in {"user", "human"} and permitted_at(row.get("timestamp"), control)
    }

    def kept(request_id: str) -> bool:
        return request_id not in agent_requests and (whole_history or request_id in allowed_requests)

    from jiuwenswarm.agents.harness.common.recommendation.topic_history import (
        is_scan_omitted,
    )

    return [row if is_scan_omitted(row) or kept(str(row.get("request_id") or "")) else {
        "role": "recommendation_history_excluded", "request_id": row.get("request_id"),
        "id": row.get("id"), "timestamp": row.get("timestamp"),
    } for row in records]


def load_recommendation_source_context(store: Any) -> dict[str, Any]:
    """The ledger witness snapshot and per-session cache shared by one profile read."""
    from . import topic_history as history
    state = history.load_latest_history_state(store) or {}
    witnesses = {}
    for sid, session in state.get("history_ledger", {}).get("sessions", {}).items():
        for entry in session.get("entries", []):
            if not entry.get("retracted"):
                witnesses[(sid, entry["ordinal"])] = entry.get("witness")
    return {"state": state, "witnesses": witnesses, "completed": {}}


def recommendation_sources(
    store: Any,
    locators: list[Any],
    *,
    context: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Resolve only unchanged, currently permitted completed user records.

    ``context`` lets one profile read check every memory unit against a single
    ledger snapshot and reuse each source session's projection instead of
    re-reading the same session once per unit. The read itself goes through the
    bounded, projected history reader; callers on the event loop must run this
    in a worker thread.
    """
    from jiuwenswarm.server.runtime.session.session_history import (
        project_completed_session_records,
    )

    from . import topic_history as history
    shared = context if context is not None else load_recommendation_source_context(store)
    witnesses = shared["witnesses"]
    completed = shared["completed"]
    sources = []
    for sid, ordinal in locators:
        if sid not in completed:
            completed[sid] = project_completed_session_records(
                sid,
                history.prepare_scan_records(
                    {
                        sid: permitted_recommendation_history(
                            history.load_recommendation_source_records(sid)
                        )
                    },
                    (shared.get("state") or {}).get("history_ledger"),
                )[sid],
                allow_gaps=True,
            )
        rows = completed[sid]
        if ordinal >= len(rows):
            return []
        row = rows[ordinal]
        if history.is_scan_omitted(row):
            # Prefix rows outside the scan window are not re-read for inspect.
            continue
        if row.get("role") not in {"user", "human"}:
            return []
        if history.normalize_witness(
            witnesses.get((sid, ordinal))
        ) != history.record_witness(row, True):
            return []
        sources.append({"session_id": sid, "ordinal": ordinal,
                        "event_id": row.get("id"), "content": row.get("content", "")})
    return sources


def _locators_only_outside_scan_window(
    locators: list[Any],
    context: dict[str, Any],
) -> bool:
    """True when every cited row is an unread scan prefix, not a rewrite."""
    from . import topic_history as history

    completed = context.get("completed") or {}
    if not locators:
        return False
    for sid, ordinal in locators:
        rows = completed.get(sid)
        if not isinstance(rows, list) or ordinal >= len(rows):
            return False
        if not history.is_scan_omitted(rows[ordinal]):
            return False
    return True


def inspect_recommendation_profile(store: Any, *, now: float) -> dict[str, Any]:
    context = load_recommendation_source_context(store)
    state = context["state"]
    units = []
    for unit in state.get("memory", {}).get("units", []):
        locators = unit.get("companion", {}).get("canonical_source_locators", [])
        sources = recommendation_sources(
            store,
            locators,
            context=context,
        )
        if sources or _locators_only_outside_scan_window(locators, context):
            units.append({"unit_id": unit["companion"]["unit_id"],
                          "summary": unit["core"]["preference_summary"], "sources": sources})
    del now
    return {"units": units, "semantic_version": state.get("memory", {}).get("semantic_version", 0)}
