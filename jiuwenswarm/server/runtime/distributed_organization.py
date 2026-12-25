# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Worker-owned resources and saved session settings for distributed organizations."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


def _section(config: dict, key: str) -> dict:
    value = config.get(key, {})
    if not isinstance(value, dict):
        raise ValueError(f"organization.{key} must be a mapping")
    return value


def _required(config: dict, key: str, label: str) -> str:
    value = config.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} is required")
    return value.strip()


@dataclass(frozen=True)
class OrganizationSettings:
    mode: str
    node_id: str
    schema_node_id: str
    broker_node_id: str
    database_url: str = field(repr=False)
    publish_addr: str
    subscribe_addr: str
    broker_bind_host: str | None
    workspace_root: Path
    endpoints: dict[str, str]
    expert_group_nodes: dict[str, str]

    @classmethod
    def from_config(cls, config: dict) -> OrganizationSettings | None:
        section = _section(config, "organization")
        mode = section.get("mode", "inprocess")
        if mode not in ("inprocess", "distributed"):
            raise ValueError("organization.mode must be inprocess or distributed")
        storage = _section(section, "storage")
        if mode == "inprocess" and not storage.get("connection_string"):
            return None
        node_id = _required(section, "node_id", "organization.node_id")
        database_url = _required(storage, "connection_string", "organization.storage.connection_string")
        if urlsplit(database_url).scheme != "postgresql+asyncpg":
            raise ValueError("organization.storage.connection_string must use postgresql+asyncpg")
        transport = _section(section, "transport")
        broker = _required(transport, "broker_node_id", "organization.transport.broker_node_id")
        publish = _required(transport, "pubsub_publish_addr", "organization.transport.pubsub_publish_addr")
        subscribe = _required(transport, "pubsub_subscribe_addr", "organization.transport.pubsub_subscribe_addr")
        for addr in (publish, subscribe):
            parsed = urlsplit(addr)
            if parsed.scheme != "tcp" or not parsed.hostname or not parsed.port:
                raise ValueError("organization pubsub addresses must be TCP endpoints")
        if publish == subscribe:
            raise ValueError("organization pubsub addresses must use different ports")
        bind_host = transport.get("broker_bind_host")
        if bind_host is not None and (not isinstance(bind_host, str) or not bind_host.strip()):
            raise ValueError("organization.transport.broker_bind_host must be a host address")
        workspace = _section(section, "workspace")
        root = Path(_required(workspace, "root_path", "organization.workspace.root_path"))
        if not root.is_absolute() or not root.is_dir():
            raise ValueError("organization.workspace.root_path must be an existing absolute directory")
        endpoints = {}
        for node, entry in _section(section, "nodes").items():
            if not isinstance(node, str) or not node or not isinstance(entry, dict):
                raise ValueError("organization.nodes must map node IDs to endpoint configuration")
            endpoint = _required(entry, "endpoint", f"organization.nodes.{node}.endpoint")
            parsed = urlsplit(endpoint)
            has_credentials = bool(parsed.username or parsed.password)
            has_suffix = any((parsed.path.rstrip("/"), parsed.query, parsed.fragment))
            valid_origin = parsed.scheme == "https" and bool(parsed.hostname)
            if not valid_origin or has_credentials or has_suffix:
                raise ValueError(f"organization.nodes.{node}.endpoint must be an HTTPS origin")
            endpoints[node] = endpoint.rstrip("/")
        schema_node = storage.get("schema_node_id", broker)
        if not isinstance(schema_node, str) or {node_id, broker, schema_node} - endpoints.keys():
            raise ValueError("organization node, broker and schema owner must occur in organization.nodes")
        groups = _section(section, "expert_group_nodes")
        for group, node in groups.items():
            valid_group = isinstance(group, str) and bool(group)
            if not valid_group or not isinstance(node, str) or node not in endpoints:
                raise ValueError(f"organization.expert_group_nodes.{group} must reference a configured node")
        return cls(
            mode, node_id, schema_node, broker, database_url, publish, subscribe,
            bind_host, root, endpoints, dict(groups),
        )

    @property
    def configuration_id(self) -> str:
        database = urlsplit(self.database_url)
        data = (
            database.hostname, database.port or 5432, database.path, self.schema_node_id, self.broker_node_id,
            self.publish_addr, self.subscribe_addr, str(self.workspace_root), self.endpoints, self.expert_group_nodes,
        )
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


_current: OrganizationResources | None = None


def current_org_resources() -> OrganizationResources | None:
    return _current


def new_organization_session_settings() -> dict[str, str]:
    active = _current
    if active is not None and active.settings.mode == "distributed":
        return {"mode": "distributed", "configuration_id": active.configuration_id}
    return {"mode": "inprocess"}


def session_uses_distributed_org(session_id: str) -> bool:
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    metadata = get_session_metadata(session_id) or {}
    saved = metadata.get("organization_runtime", {"mode": "inprocess"})
    if not isinstance(saved, dict) or saved.get("mode") not in ("inprocess", "distributed"):
        raise ValueError("invalid saved organization runtime mode")
    if saved["mode"] == "inprocess":
        return False
    if _current is None or saved.get("configuration_id") != _current.configuration_id:
        raise ValueError("saved distributed organization configuration is unavailable")
    return True


def resolve_org_db_context(session_id: str):
    if not session_uses_distributed_org(session_id):
        return None
    return _current.database


def install_org_resource_resolvers() -> None:
    from openjiuwen.agent_teams import organization

    if not hasattr(organization, "set_process_org_workspace_root_resolver") and _current is None:
        return
    organization.set_process_org_db_context_resolver(resolve_org_db_context)
    organization.set_process_org_messager_resolver(
        lambda session_id: _current.messager if session_uses_distributed_org(session_id) else None
    )
    organization.set_process_org_workspace_root_resolver(
        lambda session_id: _current.settings.workspace_root if session_uses_distributed_org(session_id) else None
    )


class OrganizationResources:
    def __init__(self, settings: OrganizationSettings, database, messager) -> None:
        self.settings = settings
        self.configuration_id = settings.configuration_id
        self.database = database
        self.messager = messager

    @classmethod
    async def start(cls, settings: OrganizationSettings) -> OrganizationResources:
        from openjiuwen.agent_teams import organization

        if not hasattr(organization, "OrgTurnRoutes"):
            raise RuntimeError("Distributed organization requires an agent-core build with OrgTurnRoutes")

        from openjiuwen.agent_teams.messager import MessagerTransportConfig, PyZmqMessager
        from jiuwenswarm.agents.harness.team.expert_org.wiring import register_expert_adapter_installer

        global _current
        if _current is not None:
            raise RuntimeError("distributed organization resources are already running")
        database = organization.PostgresOrgDbContext(
            settings.database_url, name=settings.configuration_id,
            initialize_schema=settings.node_id == settings.schema_node_id,
        )
        metadata = {"pubsub_bind": settings.node_id == settings.broker_node_id}
        if metadata["pubsub_bind"] and settings.broker_bind_host:
            metadata["pubsub_publish_bind_addr"] = (
                f"tcp://{settings.broker_bind_host}:{urlsplit(settings.publish_addr).port}"
            )
            metadata["pubsub_subscribe_bind_addr"] = (
                f"tcp://{settings.broker_bind_host}:{urlsplit(settings.subscribe_addr).port}"
            )
        messager = PyZmqMessager(MessagerTransportConfig(
            node_id=settings.node_id, pubsub_publish_addr=settings.publish_addr,
            pubsub_subscribe_addr=settings.subscribe_addr,
            metadata=metadata,
        ))
        try:
            await database.initialize()
            marker = settings.workspace_root / f".organization-{settings.configuration_id}"
            if settings.node_id == settings.schema_node_id:
                await asyncio.to_thread(marker.mkdir, exist_ok=True)
            if not await asyncio.to_thread(marker.is_dir):
                raise ValueError("organization workspace does not see the schema owner's shared mount")
            await messager.start()
            runtime = register_expert_adapter_installer()
            runtime.organization_runtime_manager.set_local_node_id(settings.node_id)
        except BaseException:
            await asyncio.gather(messager.stop(), database.close(), return_exceptions=True)
            raise
        resources = cls(settings, database, messager)
        _current = resources
        return resources

    async def close(self) -> None:
        global _current
        if _current is self:
            _current = None
            try:
                await self.messager.stop()
            finally:
                await self.database.close()
