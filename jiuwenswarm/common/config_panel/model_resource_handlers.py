"""Stable-ID model RPCs shared by Gateway and per-user ConfigAdapter."""

from __future__ import annotations

import asyncio

from agent_gateway.common.model_selection import ModelSelection
from jiuwenswarm.common.config import (
    delete_model_resource,
    get_config_raw,
    resolve_env_vars,
    upsert_model_group_resource,
    upsert_model_resource,
)
from jiuwenswarm.common.model_catalog import ModelCatalog, SelectionReference
from jiuwenswarm.common.model_errors import (
    MODEL_SELECTION_FORBIDDEN,
    MODEL_SELECTION_NOT_FOUND,
    ModelSelectionError,
)

from jiuwenswarm.common.kv_cache_affinity_config import get_affinity_status

RESOURCE_OPERATIONS = {
    "models.get": "models.get",
    "models.upsert": "models.upsert",
    "models.delete": "models.delete",
    "models.references": "models.references",
    "model_groups.list": "groups.list",
    "model_groups.upsert": "groups.upsert",
    "model_groups.delete": "groups.delete",
}


async def find_resource_references(catalog, selection, *, user_id=""):
    """Read the configured Cron backend, never substitute a local file for etcd."""
    from jiuwenswarm.common.cron_settings import load_cron_store_settings
    from jiuwenswarm.common.external_providers import provider
    from jiuwenswarm.common.model_migration import migrate_legacy_cron_selections

    references = catalog.find_references(selection, include_cron=False)
    store = await provider("cron_store_factory").create_gateway_cron_store(catalog.config)
    is_etcd = load_cron_store_settings(catalog.config).backend == "etcd"
    try:
        await migrate_legacy_cron_selections(store, catalog=catalog, user_id=user_id if is_etcd else None)
        for job in await store.list_jobs(strict=True):
            if is_etcd and job.user_id != user_id:
                continue
            value = job.model_selection or {}
            if value.get("type") == selection.type and value.get("id") == selection.id:
                references.append(SelectionReference("cron", job.id))
    finally:
        await store.aclose()
    return references


async def _resource_payload(operation, params, *, user_id=""):
    catalog = ModelCatalog()
    if operation == "groups.list":
        return {"groups": catalog.list_public_groups()}
    if operation == "models.get":
        return {"model": catalog.get_public_model_detail(str(params.get("model_id") or ""), include_api_key=True)}
    if operation == "models.references":
        references = await find_resource_references(catalog, ModelSelection.model_validate(params), user_id=user_id)
        return {"references": [ref.__dict__ for ref in references]}
    if operation in {"models.delete", "groups.delete"}:
        resource_type = "model_group" if operation == "groups.delete" else "model"
        key = "model_group_id" if resource_type == "model_group" else "model_id"
        resource_id = str(params.get(key) or "")
        if resource_type == "model" and catalog.get_model(resource_id)["source"] == "agentos":
            raise ModelSelectionError(MODEL_SELECTION_FORBIDDEN, "AgentOS models are read-only")
        if not delete_model_resource(resource_type, resource_id, cron_references_checked=True):
            raise ModelSelectionError(MODEL_SELECTION_NOT_FOUND, "resource does not exist")
        return {key: resource_id, "deleted": True}
    if operation == "models.upsert":
        saved = upsert_model_resource(params.get("model") or {})
        # Save track: an exec: reference just written must resolve before the
        # config reload below reads it — otherwise get_config() finds a store
        # miss, the forwarded snapshot carries an empty api_key, and the model
        # cache is built (and kept) with an empty key. probe semantics fit the
        # user action: run now, bypass any failure backoff. Runs off the event
        # loop. A failed resolve keeps the saved entry but is reported in the
        # save response (exec_resolve_error) instead of surfacing later as a
        # model-call 401.
        payload = {"model": ModelCatalog().get_public_model_detail(saved["model_id"])}
        saved_mcc = saved.get("model_client_config") or {}
        # Collect every exec: reference the save just persisted (api_key plus
        # custom_headers values — the registry covers both), and resolve each
        # now so the forwarded snapshot below never carries a store miss.
        refs: list[tuple[str, str]] = []
        saved_key = str(saved_mcc.get("api_key") or "")
        if saved_key.startswith("exec:"):
            refs.append((saved_key, "models.*.model_client_config.api_key"))
        for header_value in (saved_mcc.get("custom_headers") or {}).values():
            header_text = str(header_value or "")
            if header_text.startswith("exec:"):
                refs.append((header_text, "models.*.model_client_config.custom_headers.*"))
        failed = False
        if refs:
            from jiuwenswarm.common.credentials.resolver import resolve_credential_ref_now

            for ref, field_path in refs:
                ok, _ = await asyncio.to_thread(
                    resolve_credential_ref_now, ref, field_path=field_path,
                )
                failed = failed or not ok
        if failed:
            payload["exec_resolve_error"] = (
                "the exec: reference was saved, but resolving it failed; "
                "model calls will use an empty key until it succeeds "
                "(check the secret-manager command, then re-save or probe)"
            )
        return payload
    if operation == "groups.upsert":
        return {"group": upsert_model_group_resource(params.get("group") or {})}
    raise ValueError(f"unsupported model resource operation: {operation}")


async def model_resource_handler(
    channel, ws, req_id, params, session_id, *, operation, on_config_saved=None, agent_client=None, user_id="",
):
    """Mutate once, reload through the existing config boundary, then acknowledge."""
    from jiuwenswarm.common.config_panel.models_handlers import _apply_models_change

    del session_id
    try:
        before = get_affinity_status(resolve_env_vars(get_config_raw()))
        payload = await _resource_payload(operation, params or {}, user_id=user_id)
        if operation.endswith((".upsert", ".delete")):
            if operation == "models.delete":
                # Model delete may also prune group routes that referenced it.
                changed_keys = ["models.defaults", "models.groups"]
            elif operation.startswith("groups"):
                changed_keys = ["models.groups"]
            else:
                changed_keys = ["models.defaults"]
            status = get_affinity_status(resolve_env_vars(get_config_raw()))
            auto_disabled = before["requested_enabled"] and not status["requested_enabled"]
            if auto_disabled:
                changed_keys.append("kv_cache_affinity_enabled")
            applied = await _apply_models_change(
                on_config_saved, agent_client,
                changed_keys=changed_keys,
            )
            payload["applied_without_restart"] = applied
            payload["kv_cache_affinity_status"] = status
            payload["kv_cache_affinity_auto_disabled"] = auto_disabled
        await channel.send_response(ws, req_id, ok=True, payload=payload)
    except ModelSelectionError as exc:
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code=exc.code, payload=exc.to_payload())
    except Exception as exc:  # noqa: BLE001
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="BAD_REQUEST")


async def _enterprise_selection_catalog(agent_request):
    """用对话侧同一套企业生效配置构造 ModelCatalog；拿不到则返回 None。"""
    if agent_request is None:
        return None
    from jiuwenswarm.common.config import get_config
    from jiuwenswarm.enterprise.config.config_provider import resolve_agent_config

    result = await resolve_agent_config(get_config(), request=agent_request)
    config = result.config if isinstance(getattr(result, "config", None), dict) else None
    if not config:
        return None
    return ModelCatalog(config)


async def _validate_session_selection(selection, *, agent_request=None):
    """落盘前校验选择；企业版与对话侧共用企业生效 catalog，失败前移到点选时刻。"""
    from jiuwenswarm.common.model_routing_registry import ModelSelectionResolver
    from jiuwenswarm.enterprise import is_enterprise

    if not is_enterprise():
        ModelSelectionResolver().resolve(selection)
        return

    catalog = await _enterprise_selection_catalog(agent_request)
    if catalog is None:
        # 拿不到企业生效配置时，至少拒绝「不在当前 yaml catalog」的任意 id，
        # 避免未校验就落盘；合法 template_id 也不应在无生效配置时被接受。
        raise ModelSelectionError(
            MODEL_SELECTION_NOT_FOUND,
            "enterprise model catalog unavailable; cannot validate model selection",
        )
    # 与 ModelFactory.resolve_selection 一致：企业 catalog 的 model_id 是 template_id。
    ModelSelectionResolver(catalog).resolve(selection)


async def session_selection_handler(channel, ws, req_id, params, session_id, *, agent_request=None):
    from jiuwenswarm.common.model_selection_store import set_session_model_selection

    try:
        params = params or {}
        target = str(params.get("session_id") or session_id or "")
        selection = ModelSelection.model_validate(params.get("model_selection"))
        if selection.type == "model_group":
            from jiuwenswarm.common.external_providers import provider

            if (provider("session_metadata").get_session_metadata(target) or {}).get("cron_id"):
                raise ValueError("Scheduled task sessions only support a single model")
        await _validate_session_selection(selection, agent_request=agent_request)
        set_session_model_selection(target, selection)
        await channel.send_response(ws, req_id, ok=True, payload={"model_selection": selection.model_dump()})
    except Exception as exc:  # noqa: BLE001
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code=getattr(exc, "code", "BAD_REQUEST"))


def register_model_resource_handlers(
    channel, *, on_config_saved=None, agent_client=None, user_id="", agent_request=None,
):
    from functools import partial

    for method, operation in RESOURCE_OPERATIONS.items():
        channel.register_method(method, partial(
            model_resource_handler, channel, operation=operation,
            on_config_saved=on_config_saved, agent_client=agent_client, user_id=user_id,
        ))
    channel.register_method(
        "session.selection.set",
        partial(session_selection_handler, channel, agent_request=agent_request),
    )
