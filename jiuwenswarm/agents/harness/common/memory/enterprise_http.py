# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Request-bound HTTP adapter for the enterprise Work plugin (JiuwenMemory 0.2.1)."""

import json
import ssl
import time
from copy import deepcopy
from dataclasses import dataclass
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import httpx
from jiuwen_memory_adapter.jiuwenswarm import agent_memory_provider as adapter

from jiuwenswarm.enterprise.memory_request_auth import current_memory_key, memory_http_text
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext


_DATABASE_TOOLS = {
    "agent_memory_search": adapter.SEARCH_SCHEMA,
    "agent_memory_conclude": {
        **adapter.CONCLUDE_SCHEMA,
        "description": "Append a new durable fact. This tool cannot modify or remove earlier facts.",
    },
}


@dataclass(frozen=True)
class _AddedFact:
    item_id: str | None


class _WorkHttpClient:
    """Implement the two database-mode HTTP verbs with per-request authorization."""

    def __init__(self, base_url: str, subject: tuple[str, str, str]) -> None:
        self._base_url = base_url
        self._subject = subject
        self._http: httpx.AsyncClient | None = None
        self._failures = 0
        self._unavailable_until = 0.0

    async def initialize(self) -> None:
        if self._http is None:
            # The memory service authenticates each call. A pooled connection must
            # never retain a service-issued session cookie or a default user key.
            self._http = httpx.AsyncClient(
                base_url=self._base_url,
                cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=())),
                # Connect only to the configured origin, including loopback. Load
                # deployment CA anchors without inheriting process-wide proxies.
                verify=ssl.create_default_context(), trust_env=False, follow_redirects=False,
            )

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def is_unavailable(self) -> bool:
        if self._unavailable_until and time.monotonic() >= self._unavailable_until:
            self._unavailable_until = 0.0
            self._failures = 0
        return bool(self._unavailable_until)

    def _record_failure(self) -> None:
        self._failures += 1
        if self._failures >= 5:
            self._unavailable_until = time.monotonic() + 120

    async def add(self, content: str, scope: Any, *, tags: list[str], system_metadata: dict) -> _AddedFact:
        units = await self._post_verb("add", {
            "content": content, "scope": self._scope_payload(scope), "tags": tags,
            "system_metadata": system_metadata,
        }, write=True)
        return _AddedFact(units[0]["id"] if units else None)

    async def search(self, query: str, scope: Any, *, top_k: int, filters: dict | None) -> list[dict]:
        payload = {
            "query": query, "context": {"scope": self._scope_payload(scope)},
            "top_k": min(top_k, 50), "disclosure": "l2",
        }
        if filters:
            payload["filters"] = filters
        result = await self._post_verb("search", payload)
        return result["items"]

    def _scope_payload(self, scope: Any) -> dict[str, str]:
        if (scope.org, scope.user) != (self._subject[0], self._subject[2]):
            raise adapter.AgentMemoryClientError(memory_http_text("enterprise.memory_http.subject_mismatch"))
        return {
            "org": scope.org, "space": scope.space, "user": scope.user,
            "agent": scope.agent, "session": scope.session,
        }

    async def _post_verb(
        self, verb: str, payload: dict, *, write: bool = False,
    ) -> Any:
        # The released adapter treats some rejected reads as empty search results.
        # All Work tools need an explicit error when the service denies access.
        if verb not in {"add", "search"}:
            raise adapter.AgentMemoryClientError(memory_http_text("enterprise.memory_http.operation_unsupported"))
        if TenantContext.current_triple() != self._subject:
            raise adapter.AgentMemoryClientError(memory_http_text("enterprise.memory_http.subject_mismatch"))
        key = current_memory_key()
        if not key:
            raise adapter.AgentMemoryClientError(memory_http_text("enterprise.memory_http.key_missing"))
        if self._http is None or self.is_unavailable():
            raise adapter.AgentMemoryClientError(memory_http_text("enterprise.memory_http.unavailable"))
        try:
            response = await self._http.post(
                f"/v1/{verb}", json=payload, headers={"Authorization": f"Bearer {key}"},
                timeout=120.0 if write else 30.0,
            )
        except (httpx.RequestError, ValueError):
            self._record_failure()
            message = (memory_http_text("enterprise.memory_http.write_transport_unknown") if write
                       else memory_http_text("enterprise.memory_http.read_transport_failed"))
            raise adapter.AgentMemoryClientError(message) from None
        if response.status_code in (401, 403):
            message = memory_http_text("enterprise.memory_http.denied", status=response.status_code)
            raise adapter.AgentMemoryClientError(message)
        if not response.is_success:
            if response.is_server_error:
                self._record_failure()
                if write:
                    raise adapter.AgentMemoryClientError(
                        memory_http_text("enterprise.memory_http.write_http_unknown", status=response.status_code),
                    )
            raise adapter.AgentMemoryClientError(
                memory_http_text("enterprise.memory_http.http_failure", status=response.status_code),
            )
        try:
            data = response.json()
        except ValueError:
            data = None
        if verb == "add":
            valid = isinstance(data, list) and all(
                isinstance(unit, dict) and isinstance(unit.get("id"), str) and unit["id"] for unit in data
            )
        else:
            valid = isinstance(data, dict) and isinstance(data.get("items"), list) and all(
                isinstance(item, dict) and isinstance(item.get("unit_id"), str) and
                isinstance(item.get("content"), str) for item in data["items"]
            )
        if not valid:
            self._record_failure()
            message = (memory_http_text("enterprise.memory_http.write_response_unknown") if write
                       else memory_http_text("enterprise.memory_http.invalid_response"))
            raise adapter.AgentMemoryClientError(message)
        self._failures = 0
        self._unavailable_until = 0.0
        return data


class EnterpriseWorkProvider(adapter.AgentMemoryMemoryProvider):
    """Bind the Work rail to its host subject and resolve credentials at send time."""

    def __init__(self, *, identity_org: str, identity_user: str, **kwargs: Any) -> None:
        subject = TenantContext.current_triple()
        if not subject[0] or not subject[2] or (subject[0], subject[2]) != (identity_org, identity_user):
            raise ValueError(memory_http_text("enterprise.memory_http.subject_mismatch"))
        super().__init__(identity_org=identity_org, identity_user=identity_user, **kwargs)
        self._subject = subject

    def _ensure_client(self) -> _WorkHttpClient:
        if self._client is None:
            self._client = _WorkHttpClient(self._base_url, self._subject)
        return self._client

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return [deepcopy(schema) for schema in _DATABASE_TOOLS.values()]

    def system_prompt_block(self) -> str:
        return (
            "# AgentMemory Memory\n"
            "Search prior facts with agent_memory_search. Append new durable facts with agent_memory_conclude. "
            "Existing facts cannot be edited or deleted with these tools."
        )

    async def on_session_end(self, messages: list[dict[str, Any]] | None = None) -> None:
        """Database-mode Work extracts completed turns through add(infer=true)."""
        return

    async def handle_tool_call(self, tool_name: str, args: dict) -> str:
        if tool_name not in _DATABASE_TOOLS:
            message = memory_http_text("enterprise.memory_http.operation_unsupported")
            return json.dumps({"error": message}, ensure_ascii=False)
        if not self.is_initialized or self._client is None or self._client.is_unavailable():
            return json.dumps({"error": memory_http_text("enterprise.memory_http.unavailable")}, ensure_ascii=False)
        return await super().handle_tool_call(tool_name, args)

    async def sync_turn(self, user_msg: str, assistant_msg: str, **kwargs: Any) -> None:
        """Use the v0.2.1 automatic extraction contract and let the Work rail record failure."""
        if not user_msg or not assistant_msg:
            return
        query = self._prepare(user_msg)
        if not query:
            return
        if not self.is_initialized or self._client is None:
            raise adapter.AgentMemoryClientError(memory_http_text("enterprise.memory_http.unavailable"))
        metadata = {"infer": "true"}
        project = str(kwargs.get("project") or "").strip()
        if project:
            metadata["project"] = project
        await self._client.add(
            f"user: {query}\nassistant: {assistant_msg}", self.bound_scope(),
            tags=["conversation"], system_metadata=metadata,
        )

    async def prefetch(self, query: str, **kwargs: Any) -> str:
        """Recall from the authenticated database scope for this model call."""
        if not query or not self.is_initialized:
            return ""
        client = self._ensure_client()
        scope = self.bound_scope()
        filters = {"tier": {"in": ["semantic", "core", "procedural"]}}
        project = str(kwargs.get("project") or "").strip()
        if project:
            filters["system_metadata.project"] = {"in": ["", project]}
        items = await client.search(self._prepare(query), scope, top_k=int(kwargs.get("top_k") or 5), filters=filters)
        lines: list[str] = []
        seen_ids: set[str] = set()
        for item in items:
            content, unit_id = item["content"], item["unit_id"]
            if not content or content in lines or unit_id in seen_ids:
                continue
            lines.append(content)
            if unit_id:
                seen_ids.add(unit_id)
        return ("## AgentMemory Memory\n" + "\n".join(f"- {line}" for line in lines)) if lines else ""


def request_authorized_rail(base: type) -> type:
    """Revalidate recall before each model call, including subsequent tool iterations."""

    class EnterpriseWorkRail(base):
        # The request credential expires as soon as the host finishes the turn.
        defer_turn_sync = False

        async def before_model_call(self, ctx: Any) -> None:
            self._prefetch_cache = None
            try:
                await super().before_model_call(ctx)
            finally:
                self._prefetch_cache = None

    return EnterpriseWorkRail
