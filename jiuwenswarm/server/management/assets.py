# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Assets management; resources remain owned by its injected host."""

# These domain providers and their compatibility facade are one Worker
# implementation, sharing host-owned lifecycle state rather than a public API.
# pylint: disable=protected-access

from __future__ import annotations

import logging
import time

from jiuwenswarm.common.schema.agent import AgentResponse

logger = logging.getLogger(__name__)


class AssetsManagement:
    def __init__(self, host):
        self.host = host

    async def _get_asset_publish_api(self):
        host = self.host
        async with host._asset_publish_lock:
            if host._asset_publish_api is None:
                from jiuwenswarm.common.paths import get_workspace_dir
                from jiuwenswarm.server.runtime.marketplace.asset_publish_api import (
                    AssetPublishAPI,
                )

                from jiuwenswarm.server.runtime.marketplace.asset_publish_context import publish_auth_mode

                api = AssetPublishAPI(
                    get_workspace_dir() / "marketplace" / "publishing",
                    auth_mode=publish_auth_mode(),
                )
                try:
                    await api.start()
                except BaseException:
                    await api.close()
                    raise
                host._asset_publish_api = api
            return host._asset_publish_api

    async def _start_asset_services(self):
        host = self.host
        available = True
        try:
            await host._get_asset_publish_api()
        except Exception:
            logger.warning(
                "[AssetPublish] startup unavailable; requests may retry initialization"
            )
            available = False
        try:
            from jiuwenswarm.common.paths import get_agent_workspace_dir
            from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import (
                start_hub_catalog_preload,
            )
            from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
            await start_hub_catalog_preload(SkillManager(workspace_dir=str(get_agent_workspace_dir())))
        except Exception:
            logger.warning(
                "[HubCatalog] preload unavailable; requests may load on demand"
            )
            available = False
        return available

    async def publish(self, request, transport, *, trusted_ipc: bool = False) -> AgentResponse:
        """Run a publish operation with identity admitted by the Gateway link."""
        from jiuwenswarm.server.runtime.marketplace.asset_publish_api import PublishAPIError
        from jiuwenswarm.server.runtime.marketplace.asset_publish_context import (
            PublishContextError,
            publish_auth_mode,
            publish_log_id,
            publish_owner,
            publish_trace_id,
            reset_publish_trace,
            set_publish_trace,
        )

        method = request.req_method.value.rsplit(".", 1)[-1]
        trace = set_publish_trace(request.metadata)
        started = time.monotonic()
        mode = ""
        try:
            if request.channel_id != "web":
                raise PublishAPIError("WEB_CHANNEL_REQUIRED")
            params = dict(request.params or {})
            mode = publish_auth_mode()
            owner = publish_owner(
                transport, params, mode=mode, trusted_ipc=trusted_ipc,
            )
            params.pop("_publish_owner", None)
            params.pop("_auth_mode", None)
            preparation = getattr(self.host, "_preparation_registry", None)
            if preparation is not None:
                self.host._asset_start_task = preparation.start("assets")
            api = await self.host._get_asset_publish_api()
            if api.auth_mode != mode:
                raise PublishAPIError("AUTH_MODE_UNSUPPORTED")
            if mode == "keycloak":
                payload = await api.call(method, params, gateway_user=request.user_id, iam_owner=owner)
            else:
                payload = await api.call(method, params, gateway_user=request.user_id)
            ok = True
        except (PublishAPIError, PublishContextError) as exc:
            code = str(exc)
            payload = {"code": code, "error": code, "can_submit": False,
                       "errors": [{"code": code, "field": getattr(exc, "field", "")}]}
            ok = False
        except Exception as exc:
            payload = {"code": "PUBLISH_UNAVAILABLE", "error": "PUBLISH_UNAVAILABLE", "can_submit": False}
            ok = False
            logger.error(
                "event=asset_publish.rpc_failed service=agentserver method=%s error_type=%s",
                method, type(exc).__name__,
            )
        finally:
            trace_id = publish_trace_id()
            reset_publish_trace(trace)
        if method not in {"status", "local_status"} or not ok:
            logger.log(
                logging.INFO if ok else logging.WARNING,
                "event=asset_publish.rpc service=agentserver trace_id=%s request_id=%s auth_mode=%s "
                "method=%s draft_id=%s operation_id=%s size_bytes=%s result_code=%s duration_ms=%d",
                trace_id, publish_log_id(request.request_id), mode, method,
                publish_log_id(payload.get("draft_id")), publish_log_id(payload.get("operation_id")),
                payload.get("size_bytes", 0), "OK" if ok else payload.get("code"),
                (time.monotonic() - started) * 1000,
            )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=ok,
            payload=payload,
            agent_ref=request.agent_ref,
        )

    async def _handle_asset_publish(self, ws, request, send_lock):
        from jiuwenswarm.server.worker.gateway_bridge import WorkerGatewayBridge

        response = await self.publish(request, ws, trusted_ipc=isinstance(ws, WorkerGatewayBridge))
        wire = self.host.services.encode_response(response, response_id=request.request_id)
        async with send_lock:
            await self.host.services.send(ws, wire)
