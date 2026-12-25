# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Authenticated AgentServer-to-AgentServer directory and placement operations."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import re
import ssl
from contextlib import nullcontext
from urllib.parse import quote, urlsplit
from uuid import uuid4
from weakref import WeakValueDictionary

import httpx
import uvicorn
from agent_gateway.common.mode_matrix import is_team_mode
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from openjiuwen.agent_teams.context import reset_session_id, set_session_id
from openjiuwen.agent_teams import organization as org_core
from openjiuwen.agent_teams.organization import TeamOrganizationManager
from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
from openjiuwen.agent_teams.tools import tool_expert
from openjiuwen.harness.tools.base_tool import ToolOutput

from jiuwenswarm.agents.harness.team.expert_org.launcher import JiuwenExpertTeamLauncher
from jiuwenswarm.agents.harness.team.expert_org.wiring import register_expert_adapter_installer
from jiuwenswarm.agents.harness.team.experts.catalog import JiuwenExpertCatalog
from jiuwenswarm.enterprise.capabilities.experts.request_packages import (
    METADATA_KEY,
    allows,
    bind_background_subject,
    bind_request_subject,
    require_allowed,
)
from jiuwenswarm.server.runtime.distributed_organization import OrganizationResources, session_uses_distributed_org
from jiuwenswarm.server.runtime.session import lifecycle
from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata, init_session_metadata

logger = logging.getLogger(__name__)
_PREFIX = "/internal/v1/organizations"
_SAFE_ID = r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,159}$"
_active: OrganizationNodes | None = None


def current_org_nodes() -> OrganizationNodes:
    if _active is None:
        raise RuntimeError("organization node service is unavailable")
    return _active


def uses_organization_directory(session_id: str) -> bool:
    if session_id in ("", "new"):
        return _active is not None and _active.settings.mode == "distributed"
    return session_uses_distributed_org(session_id)


class PlacementAction(BaseModel):
    session_id: str = Field(pattern=_SAFE_ID)
    owner_team_id: str = Field(pattern=_SAFE_ID)
    configuration_id: str
    operation: str
    model_name: str | None = Field(default=None, max_length=512)
    display_name: str | None = Field(default=None, max_length=300)


class DirectoryQuery(BaseModel):
    session_id: str = Field(pattern=_SAFE_ID)
    kind: str
    language: str = "cn"
    browse: dict = Field(default_factory=dict)
    allowed_groups: list[str] = Field(default_factory=list)


class OrganizationNodes:
    def __init__(self, resources: OrganizationResources, *, client: httpx.AsyncClient | None, tokens: dict) -> None:
        self.resources = resources
        self.settings = resources.settings
        self._client = client
        self._tokens = tokens
        self._runtime = register_expert_adapter_installer()
        self.org = self._runtime.organization_runtime_manager
        self._launcher = JiuwenExpertTeamLauncher(runtime_manager=self._runtime, organization_runtime=self.org)
        self._locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()
        self._listener = None
        self._server_task = None

    @classmethod
    async def start(cls, resources: OrganizationResources, config: dict) -> OrganizationNodes:
        global _active
        local = resources.settings.node_id
        endpoints = resources.settings.endpoints
        client = None
        tokens = {}
        from jiuwenswarm.server.runtime.organization_routing import gateway_owner

        if len(endpoints) > 1:
            if not gateway_owner():
                raise ValueError("multi-node organization requires JIUWEN_ORG_GATEWAY_NODE")
            tls = config.get("tls", {})
            from jiuwenswarm.common.security.link_mtls import LinkMTLSConfig

            inherited = LinkMTLSConfig.from_env(role="agentserver") if not tls else None
            ca, cert, key = (
                str(tls.get(name) or getattr(inherited, name, None) or "")
                for name in ("ca_file", "cert_file", "key_file")
            )
            if not all((ca, cert, key)):
                raise ValueError("organization.tls requires ca_file, cert_file and key_file")
            for node, options in config["nodes"].items():
                env_name = options.get("auth_token_env") or f"JIUWEN_ORG_TOKEN_{node.upper().replace('-', '_')}"
                token = os.getenv(str(env_name), "")
                if len(token) < 24 or token in tokens.values():
                    raise ValueError(f"organization.nodes.{node}.auth_token_env requires a distinct token")
                tokens[node] = token
            context = ssl.create_default_context(cafile=ca)
            context.load_cert_chain(cert, key)
            client = httpx.AsyncClient(verify=context, trust_env=False, timeout=httpx.Timeout(30.0, connect=4.0))

        service = cls(resources, client=client, tokens=tokens)
        try:
            if client is not None:
                endpoint = urlsplit(endpoints[local])
                service._listener = uvicorn.Server(uvicorn.Config(
                    service.build_app(), host=config.get("listen_host", "0.0.0.0"), port=endpoint.port or 443,
                    ssl_certfile=cert, ssl_keyfile=key, ssl_ca_certs=ca, ssl_cert_reqs=ssl.CERT_REQUIRED,
                    access_log=False, timeout_keep_alive=2, timeout_graceful_shutdown=5,
                ))
                service._listener.capture_signals = nullcontext
                service._server_task = asyncio.create_task(service._listener.serve(), name="organization-node-http")
                async with asyncio.timeout(15):
                    while not service._listener.started:
                        if service._server_task.done():
                            await service._server_task
                            raise RuntimeError("organization node HTTPS listener did not start")
                        await asyncio.sleep(0.02)
        except BaseException:
            await service.close()
            raise
        _active = service
        tool_expert.set_process_org_group_discovery(service.browse_groups)
        return service

    async def close(self) -> None:
        global _active
        if _active is self:
            _active = None
            tool_expert.set_process_org_group_discovery(None)
        try:
            if self._listener is not None:
                self._listener.should_exit = True
            if self._server_task is not None:
                await self._server_task
        finally:
            if self._client is not None:
                await self._client.aclose()

    def _authenticate(self, request: Request) -> str:
        node = request.headers.get("x-organization-node", "")
        expected = self._tokens.get(node)
        supplied = request.headers.get("authorization", "")
        if request.url.scheme != "https" or not expected or not hmac.compare_digest(
            supplied.encode(), f"Bearer {expected}".encode(),
        ):
            raise HTTPException(status_code=403, detail="organization node authentication failed")
        return node

    def build_app(self) -> FastAPI:
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

        @app.post(f"{_PREFIX}/directory")
        async def directory(request: Request, query: DirectoryQuery):
            self._authenticate(request)
            try:
                return await self._directory(query)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        @app.post(f"{_PREFIX}/{{organization_id}}/teams/{{team_id}}/actions")
        async def actions(request: Request, organization_id: str, team_id: str, action: PlacementAction):
            node = self._authenticate(request)
            try:
                return await self._action(node, organization_id, team_id, action)
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

        return app

    async def _request(self, node: str, path: str, body: BaseModel):
        if self._client is None:
            raise ValueError(f"organization node {node} is unavailable")
        local = self.settings.node_id
        try:
            response = await self._client.post(
                self.settings.endpoints[node] + path, json=body.model_dump(),
                headers={"X-Organization-Node": local, "Authorization": f"Bearer {self._tokens[local]}"},
            )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            detail = exc.response.json().get("detail", "") if "application/json" in exc.response.headers.get(
                "content-type", "",
            ) else ""
            reason = detail or exc.response.status_code
            raise ValueError(f"organization node {node} rejected the request: {reason}") from exc
        except (httpx.RequestError, ValueError) as exc:
            raise ValueError(f"organization node {node} is unavailable") from exc

    def _organization(self, organization_id: str, session_id: str) -> TeamOrganizationManager:
        return TeamOrganizationManager(
            organization_id=organization_id, session_id=session_id, db_context=self.resources.database,
        )

    async def placed_packages(self, organization_id: str, session_id: str, names: list[str]) -> dict[str, str]:
        placements = self._organization(organization_id, session_id).placements
        ready = {}
        for name in names:
            row = await placements.get_for_package(name)
            if row is not None and row.state == org_core.OrgTeamPlacementState.READY:
                ready[name] = row.team_id
        return ready

    async def _directory(self, query: DirectoryQuery):
        if query.kind == "teams":
            return await type(self.org).list_available_teams(self.org, session_id=query.session_id)
        if query.kind == "profiles":
            from jiuwenswarm.common.team_template_config import list_team_template_summaries

            return list_team_template_summaries()
        if query.kind == "web_groups":
            from jiuwenswarm.server.runtime.extension_package_manager import list_agent_groups

            return await asyncio.to_thread(
                list_agent_groups, {"filter": "local", "query": query.browse.get("query")},
                remote_groups=set(query.allowed_groups),
            )
        if query.kind != "groups":
            raise ValueError("unknown organization directory kind")
        with bind_request_subject({METADATA_KEY: [
            {"kind": "agent_group", "id": name} for name in query.allowed_groups
        ]}):
            return await self._browse_local_groups(query)

    @staticmethod
    async def _browse_local_groups(query: DirectoryQuery) -> dict:
        tool = tool_expert.ViewExpertGroupsTool(
            JiuwenExpertCatalog(), lambda name, key=None: name, language=query.language,
        )
        result = await tool.browse_local(query.browse)
        return {"success": result.success, "data": result.data, "error": result.error}

    async def _find(self, node: str, query: DirectoryQuery):
        if node == self.settings.node_id:
            if query.kind == "web_groups":
                from jiuwenswarm.server.runtime.extension_package_manager import list_agent_groups

                params = {"filter": "local", "query": query.browse.get("query")}
                return await asyncio.to_thread(list_agent_groups, params)
            if query.kind == "groups":
                return await self._browse_local_groups(query)
            return await self._directory(query)
        return await self._request(node, f"{_PREFIX}/directory", query)

    async def _directories(self, query: DirectoryQuery):
        nodes = list(self.settings.endpoints)
        values = await asyncio.gather(*(self._find(node, query) for node in nodes), return_exceptions=True)
        return [(node, value) for node, value in zip(nodes, values) if not isinstance(value, BaseException)]

    async def browse_groups(self, session_id: str, inputs: dict, language: str) -> ToolOutput | None:
        if not session_uses_distributed_org(session_id):
            return None
        mapping = self.settings.expert_group_nodes
        action = inputs.get("action") or "list"
        if action not in ("get", "list"):
            return ToolOutput(success=False, error=f"Unknown action '{action}'; expected 'list' or 'get'")
        if action == "list" and not isinstance(inputs.get("capabilities") or [], list):
            return ToolOutput(success=False, error="'capabilities' must be a list of capability names")
        allowed = [name for name in mapping if allows("agent_group", name)]
        query = DirectoryQuery(
            session_id=session_id, kind="groups", browse=inputs, language=language, allowed_groups=allowed,
        )
        if action == "get":
            name = str(inputs.get("name") or "").strip()
            if not allows("agent_group", name):
                return ToolOutput(success=False, error="expert group is not available")
            try:
                result = await self._find(mapping.get(name, self.settings.node_id), query)
            except ValueError as exc:
                return ToolOutput(success=False, error=str(exc))
            return ToolOutput(**result)
        results = await self._directories(query)
        groups = []
        for node, result in results:
            for item in (result.get("data") or {}).get("groups", []):
                name = item["name"]
                if mapping.get(name, self.settings.node_id) == node and allows("agent_group", name):
                    groups.append(item)
        return ToolOutput(success=True, data={
            "action": "list", "groups": groups, "query": inputs.get("query"),
            "capabilities": inputs.get("capabilities") or [],
        })

    async def list_web_groups(self, session_id: str, params: dict) -> list[dict]:
        mapping = self.settings.expert_group_nodes
        query = DirectoryQuery(
            session_id=session_id or "new", kind="web_groups", browse={"query": params.get("query")},
            allowed_groups=[name for name in mapping if allows("agent_group", name)],
        )
        groups = []
        local_node = self.settings.node_id
        for node, cards in await self._directories(query):
            for card in cards:
                name = card["name"]
                if mapping.get(name, local_node) == node and allows("agent_group", name):
                    groups.append(dict(card, organizationCanOwn=node == local_node))
        return groups

    async def list_candidates(self, session_id: str, kind: str) -> list[dict]:
        rows = await self._directories(DirectoryQuery(session_id=session_id, kind=kind))
        return [dict(item, node_id=node) for node, items in rows for item in items]

    async def _owner(self, organization_id: str, session_id: str, owner_id: str):
        organization = self._organization(organization_id, session_id)
        spec = await organization.get_organization()
        if spec is None or spec.owner_team_id != owner_id:
            raise ValueError("organization owner does not match the shared session")
        return organization, spec

    async def invite_package(
        self, organization_id: str, session_id: str, owner_id: str, package: str, display_name: str | None = None,
    ) -> dict:
        if not package:
            raise ValueError("agent_group_name is required")
        require_allowed("agent_group", package)
        organization, _ = await self._owner(organization_id, session_id, owner_id)
        previous = await organization.placements.get_for_package(package)
        if previous is not None:
            if previous.state == org_core.OrgTeamPlacementState.READY:
                spec = await organization.get_organization()
                leaders = spec.leaders if spec else ()
                leader = next((item for item in leaders if item.team_id == previous.team_id), None)
                if leader is not None:
                    return self._bound_result(spec, leader, package)
            return await self._execute(previous, owner_id, "bind", display_name=display_name)
        node = self.settings.expert_group_nodes.get(package, self.settings.node_id)
        query = DirectoryQuery(
            session_id=session_id, kind="groups", browse={"action": "get", "name": package},
            allowed_groups=[package],
        )
        info = await self._find(node, query)
        if not info["success"]:
            raise ValueError(f"expert group {package} is unavailable on node {node}")
        version = info["data"]["group"]["version"]
        placement = await organization.placements.reserve(
            team_id=f"org-expert-{uuid4().hex}", node_id=node, source=org_core.OrgTeamPlacementSource.PACKAGE,
            agent_group_name=package, agent_group_version=version,
        )
        return await self._execute(placement, owner_id, "bind", display_name=display_name)

    async def invite_team(self, organization_id: str, session_id: str, owner_id: str, team_id: str):
        organization, _ = await self._owner(organization_id, session_id, owner_id)
        placement = await organization.placements.get(team_id)
        if placement is None:
            teams = await self.list_candidates(session_id, "teams")
            candidates = [item for item in teams if item["team_id"] == team_id]
            source, profile = org_core.OrgTeamPlacementSource.EXISTING, None
            if not candidates:
                profiles = await self.list_candidates(session_id, "profiles")
                candidates = [item for item in profiles if item["template_id"] == team_id]
                source, profile = org_core.OrgTeamPlacementSource.PROFILE, team_id
            if not candidates:
                raise ValueError(f"team or profile is unavailable: {team_id}")
            if len(candidates) > 1:
                raise ValueError(f"team or profile matches multiple nodes: {team_id}")
            node = candidates[0]["node_id"]
            if profile:
                key = f"{node}/{profile}/{organization_id}/{session_id}"
                team_id = "org-profile-" + hashlib.sha256(key.encode()).hexdigest()[:32]
            placement = await organization.placements.reserve(
                team_id=team_id, node_id=node, source=source, profile_id=profile,
            )
        await self._execute(placement, owner_id, "bind")
        return await organization.get_organization()

    async def detach_remote(self, organization_id: str, session_id: str, owner_id: str) -> None:
        org = self._organization(organization_id, session_id)
        spec = await org.get_organization()
        if spec is None or not spec.owner_team_id:
            return
        if spec.owner_team_id != owner_id:
            raise ValueError("organization owner does not match the shared session")
        owner = await org.placements.get(owner_id)
        if owner is not None and owner.node_id != self.settings.node_id:
            raise PermissionError("only the owner node can detach remote teams")
        rows = await org.placements.begin_detach()
        for row in rows:
            if row.node_id != self.settings.node_id:
                await self._execute(row, owner_id, "detach")

    async def _execute(
        self, placement, owner_id: str, operation: str, *,
        display_name: str | None = None, model_name: str | None = None,
    ):
        action = PlacementAction(
            session_id=placement.session_id, owner_team_id=owner_id,
            configuration_id=self.resources.configuration_id, operation=operation,
            display_name=display_name, model_name=model_name,
        )
        if placement.node_id == self.settings.node_id:
            return await self._action(self.settings.node_id, placement.organization_id, placement.team_id, action)
        organization_id = quote(placement.organization_id, safe="")
        team_id = quote(placement.team_id, safe="")
        path = f"{_PREFIX}/{organization_id}/teams/{team_id}/actions"
        return await self._request(placement.node_id, path, action)

    async def _action(self, node: str, organization_id: str, team_id: str, action: PlacementAction):
        if not all(re.fullmatch(_SAFE_ID, identifier) for identifier in (organization_id, team_id)):
            raise ValueError("invalid organization or team identity")
        if action.configuration_id != self.resources.configuration_id:
            raise ValueError("organization resource configuration does not match")
        if action.operation not in ("bind", "detach"):
            raise ValueError("unknown organization action")
        org, spec = await self._owner(organization_id, action.session_id, action.owner_team_id)
        owner = await org.placements.get(action.owner_team_id)
        if owner is None or owner.node_id != node:
            raise PermissionError("authenticated node does not host the organization owner")
        lock = self._locks.setdefault((action.session_id, team_id), asyncio.Lock())
        async with lock:
            placement = await org.placements.get(team_id)
            if placement is None and action.operation == "detach":
                return {"detached": True}
            if placement is None or placement.node_id != self.settings.node_id:
                raise ValueError("team is not reserved on this node")
            if action.operation == "detach":
                if placement.state != org_core.OrgTeamPlacementState.PENDING_DETACH:
                    raise ValueError("team is not pending detachment")
                await self._detach(org, placement)
                return {"detached": True}
            if (
                owner.state != org_core.OrgTeamPlacementState.READY
                or placement.state == org_core.OrgTeamPlacementState.PENDING_DETACH
            ):
                raise ValueError("organization invitation is no longer active")
            return await self._bind(placement, display_name=action.display_name)

    @staticmethod
    def _ensure_session(session_id: str) -> None:
        # An empty metadata read can also mean a damaged session. Only create
        # a missing session, using the same lock order as the metadata writer.
        try:
            with (
                lifecycle.resource_lock("project", lifecycle.project_id_for({})),
                lifecycle.resource_lock("session", session_id),
            ):
                lifecycle.guard(session_id)
                active, _ = lifecycle.session_paths(session_id)
                if not active.exists():
                    init_session_metadata(session_id=session_id, mode="team")
        except lifecycle.LifecycleError as exc:
            raise ValueError(str(exc)) from exc
        if not session_uses_distributed_org(session_id):
            raise ValueError("an existing local session cannot be rebound as distributed")

    async def _bind(self, placement, *, display_name: str | None = None) -> dict:
        session_id, team_id = placement.session_id, placement.team_id
        await asyncio.to_thread(self._ensure_session, session_id)
        entry = await self._runtime.pool.get(team_id)
        if entry is not None and entry.current_session_id != session_id:
            raise ValueError("team instance belongs to another session")
        if entry is None:
            if placement.source == org_core.OrgTeamPlacementSource.PACKAGE:
                from openjiuwen.agent_teams.experts import read_agent_group_card

                package = placement.agent_group_name
                with bind_request_subject({METADATA_KEY: [{"kind": "agent_group", "id": package}]}):
                    location = await JiuwenExpertCatalog().locate_group(package)
                    card = await read_agent_group_card(location.path)
                    if card.version != placement.agent_group_version:
                        raise ValueError("expert group version no longer matches the reservation")
                    await self._launcher.launch(
                        organization_id=placement.organization_id, team_id=team_id, agent_group_name=package,
                        session_id=session_id, display_name=display_name, enable_organization=True,
                        package_version=placement.agent_group_version,
                    )
            elif placement.source == org_core.OrgTeamPlacementSource.PROFILE and placement.profile_id:
                from jiuwenswarm.agents.harness.team.config_loader import load_team_spec_dict

                spec = load_team_spec_dict(template_id=placement.profile_id, strict_template=True)
                spec.update(team_name=team_id, enable_organization=True)
                profile = TeamAgentSpec.model_validate(spec)
                activation = await self._runtime.activate(profile, session_id)
                try:
                    agent = activation.agent
                    await agent.team_backend.build_team(
                        display_name=team_id, desc=profile.description or "",
                        leader_display_name=agent.member_name, leader_desc="",
                    )
                    await self._runtime.pause(team_name=team_id, session_id=session_id)
                except BaseException:
                    await self._runtime.stop_team(team_name=team_id, session_id=session_id)
                    raise
            else:
                raise ValueError("the reserved team is not running on this node")
        result = await self.org.bind_placed_team(
            organization_id=placement.organization_id, team_id=team_id, session_id=session_id,
        )
        leader = next(leader for leader in result.leaders if leader.team_id == team_id)
        return self._bound_result(result, leader, placement.agent_group_name or "")

    @staticmethod
    def _bound_result(spec, leader, package: str) -> dict:
        return {"organization": spec.model_dump(mode="json"), "team_id": leader.team_id,
                "leader_id": leader.leader_id, "capabilities": leader.capabilities, "agent_group_name": package}

    async def _detach(self, organization, placement) -> None:
        entry = await self._runtime.pool.get(placement.team_id)
        if entry is not None and entry.current_session_id == placement.session_id:
            if placement.source in (org_core.OrgTeamPlacementSource.PACKAGE, org_core.OrgTeamPlacementSource.PROFILE):
                await self._runtime.stop_team(team_name=placement.team_id, session_id=placement.session_id)
            else:
                await self.org.detach_placed_team(
                    organization_id=placement.organization_id,
                    team_id=placement.team_id,
                    session_id=placement.session_id,
                )
        await organization.placements.complete_detach(team_id=placement.team_id, node_id=placement.node_id)

    @staticmethod
    def _owner_session(placement: org_core.OrgTeamPlacement) -> dict | None:
        """Read the current local binding without creating or resuming a stopped session."""
        session = placement.session_id
        try:
            lifecycle.guard(session)
        except lifecycle.LifecycleError:
            return None
        saved = get_session_metadata(session, cache_bust=True)
        if not saved or saved.get("team_name") != placement.team_id or not is_team_mode(saved.get("mode")):
            return None
        if saved.get("organization_owner_stopped") or saved.get("is_paused"):
            return None
        if not session_uses_distributed_org(session):
            return None
        return saved

    async def _recover_owner(self, org: TeamOrganizationManager, placement: org_core.OrgTeamPlacement) -> None:
        """Rebind a dormant owner so Core can dispatch reviews missed while offline."""
        from jiuwenswarm.server.runtime.organization_execution import is_stopping

        session, team = placement.session_id, placement.team_id
        if not await org.task_pool.list_pending_reviews(team_id=team, limit=1):
            return
        from jiuwenswarm.agents.harness.team.team_manager import get_team_manager
        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
            _recovery_swarmflow_config_base,
            _resolve_session_swarmflow_config,
        )

        manager = get_team_manager()
        async with manager.get_startup_lock(session):
            if await self._runtime.pool.get(team) is not None or is_stopping(session, team):
                return
            saved = await asyncio.to_thread(self._owner_session, placement)
            if saved is None:
                return
            spec = await org.get_organization()
            if spec is None or spec.owner_team_id != team:
                return
            token = set_session_id(session)
            try:
                async with bind_background_subject(session):
                    group = saved.get("agent_group_name")
                    if group:
                        require_allowed("agent_group", group)
                    # Session metadata stores user preferences before enterprise policy is applied.
                    swarmflow_config = await asyncio.to_thread(
                        _resolve_session_swarmflow_config, None, await _recovery_swarmflow_config_base(),
                        session_id=session, project_dir=saved.get("project_dir"),
                    )
                    profile = await manager.get_swarm_enriched_team_spec(
                        session, mode=saved["mode"], channel_id=saved.get("channel_id"),
                        user_id=saved.get("user_id"), project_dir=saved.get("project_dir"),
                        agent_group_name=group, dispatch_mode=saved.get("session_team_dispatch_mode"),
                        bootstrap_mode=saved.get("session_team_bootstrap_mode"),
                        enable_hitt=saved.get("session_team_enable_hitt"),
                        leader_harness=saved.get("session_team_leader_harness"),
                        swarmflow_config=swarmflow_config,
                    )
                    await self._activate_owner(placement, profile)
            finally:
                reset_session_id(token)

    async def _activate_owner(self, placement: org_core.OrgTeamPlacement, profile: TeamAgentSpec) -> None:
        """Let Core queue the review, then release the leader for its background turn."""
        from jiuwenswarm.server.runtime.organization_execution import is_stopping

        session, team = placement.session_id, placement.team_id
        if profile.team_name != team or not profile.enable_organization:
            return
        if is_stopping(session, team) or await self._runtime.pool.get(team) is not None:
            return
        if await asyncio.to_thread(self._owner_session, placement) is None:
            return
        self._launcher.ensure_turn_runner_installed()
        try:
            activation = await self._runtime.activate(profile, session)
            if activation.agent is None:
                raise ValueError("owner activation rejected")
            backend = activation.agent.team_backend
            if getattr(backend.org_task_manager, "organization_id", None) != placement.organization_id:
                raise ValueError("owner organization binding failed")
            await self._runtime.pause(team_name=team, session_id=session)
        except BaseException:
            await self._runtime.stop_team(team_name=team, session_id=session)
            raise

    async def recover(self, stop: asyncio.Event) -> None:
        from jiuwenswarm.agents.harness.team.bootstrap import configure_agent_teams_home

        configure_agent_teams_home()
        while not stop.is_set():
            try:
                placements = await org_core.list_team_placements(self.resources.database, node_id=self.settings.node_id)
            except Exception:
                logger.warning("organization placement scan failed", exc_info=True)
                placements = []
            # The owner's cleanup call must retain local bindings until all remote nodes acknowledge.
            local_orgs = {
                (row.session_id, row.organization_id) for row in placements
                if row.source == org_core.OrgTeamPlacementSource.OWNER
            }
            for placement in placements:
                lock = self._locks.setdefault((placement.session_id, placement.team_id), asyncio.Lock())
                async with lock:
                    org = self._organization(placement.organization_id, placement.session_id)
                    try:
                        current = await org.placements.get(placement.team_id)
                        if current is None or current.node_id != self.settings.node_id:
                            continue
                        if current.state == org_core.OrgTeamPlacementState.PENDING_DETACH:
                            if (current.session_id, current.organization_id) in local_orgs:
                                continue
                            await self._detach(org, current)
                        elif (current.state == org_core.OrgTeamPlacementState.READY
                              and await self._runtime.pool.get(current.team_id) is None):
                            if current.source == org_core.OrgTeamPlacementSource.OWNER:
                                await self._recover_owner(org, current)
                            elif current.source in (
                                org_core.OrgTeamPlacementSource.PACKAGE, org_core.OrgTeamPlacementSource.PROFILE,
                            ):
                                await self._bind(current)
                    except Exception:
                        logger.warning(
                            "organization placement recovery failed for %s", placement.team_id, exc_info=True,
                        )
            try:
                await asyncio.wait_for(stop.wait(), timeout=10)
            except TimeoutError:
                pass
