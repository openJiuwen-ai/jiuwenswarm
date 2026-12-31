# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Swarm-managed enrollment for collective memory."""

import asyncio
import hashlib
import json
import logging
from collections.abc import Iterable
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

logger = logging.getLogger(__name__)
_local_rejoin_lock = Lock()


def supports_team_memory_membership() -> bool:
    """Whether the installed memory package exposes the collective management API."""
    from jiuwen_memory import api

    required_api = ("COLLECTIVE_MANAGER_ID", "Member", "Scope", "dimensions_of")
    if not all(hasattr(api, name) for name in required_api):
        return False
    if hasattr(api, "Dimension"):
        return True
    # Dimension was briefly available from the storage module before it was
    # re-exported from the public API. Keep supporting those installations.
    try:
        from jiuwen_memory.storage.collective_members import Dimension  # noqa: F401
    except ImportError:
        return False
    return True


def _dimension_type():
    """Resolve Dimension across JiuwenMemory releases which changed its export."""
    try:
        from jiuwen_memory.storage.collective_members import Dimension
    except ImportError:
        from jiuwen_memory.api import Dimension
    return Dimension


def _admin_context(org, *, http=False):
    from jiuwen_memory.api import COLLECTIVE_MANAGER_ID, Scope, Surface, new_request_context
    from jiuwen_memory.common.security.types import AuthContext, Role

    if http:
        return COLLECTIVE_MANAGER_ID
    return new_request_context(
        AuthContext(
            actor=Scope(org=org, user=COLLECTIVE_MANAGER_ID), role=Role.ADMIN,
            credential_type="internal", auth_method="internal", authenticated_at=datetime.now(UTC),
        ),
        surface=Surface.INTERNAL,
    )


async def enroll_team_memory(client, *, org, space, user, agents, project_agent, coordinates, http=False):
    await _enroll_members(
        client, org=org, space=space, user=user, agents=agents, project_agent=project_agent,
        coordinates=coordinates, security=_admin_context(org, http=http),
    )


async def _enroll_members(client, *, org, space, user, agents, project_agent, coordinates, security):
    from jiuwen_memory.api import Member, Scope, dimensions_of

    subjects = tuple(dict.fromkeys(agents))
    members = [Member(Scope(org=org, space=space, user=user, agent=name)) for name in subjects]
    for dimension in dimensions_of(
        Scope(org=org, space=space), {kind: key for kind, key in coordinates.items() if key},
    ):
        roster = members
        if dimension.kind == "project" and project_agent not in subjects:
            roster = [*members, Member(Scope(org=org, space=space, user=user, agent=project_agent))]
        await client.enroll_collective(dimension, roster, security)


class _ManagedMembershipClient:
    def __init__(self, manager):
        self._manager = manager

    async def _call(self, method, *args, **kwargs):
        return await asyncio.to_thread(self._manager.call_collective_management, method, *args, **kwargs)

    async def enroll_collective(self, dimension, members, admin):
        return await self._call("init_collective_dimension", dimension, members, security=admin)

    async def attach_collective(self, dimension, members, admin):
        return await self._call("add_collective_members", dimension, members, security=admin)


@asynccontextmanager
async def _membership_client(config=None, *, create=False, sdk_media_globals=None, managed_only=True):
    """Open a host-only management lease through the configured transport."""
    from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

    from . import jiuwen_rail_builder as builder

    config = builder.load_memory_config() if config is None else config
    if not builder.is_jiuwen_builtin_memory(config):
        yield None
        return
    if builder.get_jiuwen_builtin_mode(config) == "local":
        from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import AgentMemoryMemoryProvider

        options, _ = builder.memory_connection_options(config)
        provider = AgentMemoryMemoryProvider(**options, portal={"enabled": False})
        try:
            await provider.initialize()
            membership = provider.local_collective_membership()
            if membership is None:
                yield None
                return
            # The Local service authorizes membership operations with the install token.
            yield membership, None, membership.owner
        finally:
            await provider.shutdown()
        return
    if not supports_team_memory_membership():
        yield None
        return
    owner = managed_memory_http.collective_owner()
    if owner is not None:
        yield _ManagedMembershipClient(managed_memory_http), _admin_context(owner[0]), owner
        return
    if managed_only:
        yield None
        return
    http = builder.get_jiuwen_builtin_mode(config) == "http"
    org, space, user = builder.get_collective_memory_owner(config)
    options, root = builder.memory_connection_options(config, sdk_media_globals=sdk_media_globals)
    if options.get("trusted_headers"):
        client = builder.trusted_http_client(options, {})
        try:
            await client.initialize()
            if not (client.collective_document or getattr(client, "collective_index", False) is True):
                yield None
                return
            yield client, _admin_context(org, http=True), (org, space, user)
        finally:
            await client.close()
        return
    has_members_db = bool(root) and (Path(root) / "memory" / ".shadow" / "members.db").is_file()
    if not create and not http and not has_members_db:
        yield None
        return
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import AgentMemoryMemoryProvider

    scope = builder.get_jiuwen_memory_scope(config)
    provider = AgentMemoryMemoryProvider(
        **options, portal={"enabled": False}, user_id=user, agent_id=scope["agent"], space=space,
    )
    try:
        await provider.initialize(scope_id=org, user_id=user, agent_id=scope["agent"], session_id="")
        client = getattr(provider, "_client", None)
        if client is None or (http and not client.collective_document):
            yield None
            return
        yield client, _admin_context(org, http=http), (org, space, user)
    finally:
        await provider.shutdown()


async def _prepare_members(config, coordinates, agents, *, sdk_media_globals=None, managed_only=True) -> bool:
    from . import jiuwen_rail_builder as builder

    project_agent = builder.get_jiuwen_memory_scope(config)["agent"]
    try:
        async with asyncio.timeout(10), _membership_client(
            config, create=True, sdk_media_globals=sdk_media_globals, managed_only=managed_only,
        ) as lease:
            if lease is None:
                return False
            client, admin, (org, space, user) = lease
            if coordinates.get("team") and builder.get_jiuwen_builtin_mode(config) == "local":
                await asyncio.to_thread(_restore_local_group, config, coordinates["team"], agents, retry=True)
            await _enroll_members(
                client, org=org, space=space, user=user, agents=agents or (project_agent,),
                project_agent=project_agent, coordinates=coordinates,
                security=admin,
            )
        return True
    except Exception as exc:
        logger.warning("Memory membership preparation failed: %s", type(exc).__name__)
        return False


async def prepare_project_memory(config, project: str, *, sdk_media_globals=None) -> bool:
    """Register the ordinary responder's host-bound project during rail assembly."""
    from .jiuwen_rail_builder import get_jiuwen_memory_scope

    if get_jiuwen_memory_scope(config)["session"]:
        return False
    return await _prepare_members(
        config, {"project": project}, (), sdk_media_globals=sdk_media_globals, managed_only=False,
    )


def _team_membership_config(ctx, active_config: dict | None = None) -> tuple[dict, bool] | None:
    """Resolve the roster config and managed_only flag for enrollment and changes."""
    from jiuwenswarm.common.memory_config import team_memory_route, uses_personal_memory_service

    config = ctx.config or {}
    # Local and managed membership callbacks predate the mode field.
    if uses_personal_memory_service():
        return (config if active_config is None else active_config), True
    if team_memory_route(config, getattr(ctx, "mode", "")) != "external":
        return None
    from .plugin import external_memory_options

    options = external_memory_options(config)
    if not options:
        return None
    return {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": options}}}, False


async def prepare_team_memory(ctx, *, seed: dict | None = None, active_config: dict | None = None) -> bool:
    """Prepare the roster and sync the readiness result to the member build seed."""
    from jiuwenswarm.common.memory_config import bundled_memory_enabled, uses_personal_memory_service
    from jiuwenswarm.common.team_memory_binding import expert_memory_subject, uses_jiuwen_team_memory

    if ctx is None or not getattr(ctx, "memory_team", None):
        return False
    config = (ctx.config or {}) if active_config is None else active_config
    if not uses_jiuwen_team_memory(config, ctx.mode):
        return False
    enabled = await asyncio.to_thread(bundled_memory_enabled)
    if enabled and active_config is None and uses_personal_memory_service():
        from .jiuwen_rail_builder import get_jiuwen_builtin_mode

        # Enroll on the first real turn, after the plugin has prepared Local.
        enabled = get_jiuwen_builtin_mode(config) != "local"
    membership = _team_membership_config(ctx, active_config) if enabled else None
    ready = False
    if membership is not None:
        roster = tuple(expert_memory_subject(ctx.memory_group, name) for name in ctx.memory_experts)
        config, managed_only = membership
        ready = await _prepare_members(
            config, {"project": ctx.memory_project, "team": ctx.memory_team},
            ("main_agent", *roster), managed_only=managed_only,
        )
    ctx.extras["team.memory_members_ready"] = ready
    if seed is not None:
        seed.update(ctx.to_seed())
    return ready


def apply_membership_change(api: Any, org: str, user: str, kind: str, subject: str,
                            team: str, project: str) -> None:
    """Apply a journaled membership change against the listener's own store."""
    from jiuwen_memory.api import Member, Scope, dimensions_of
    from jiuwenswarm.common.team_memory_binding import team_memory_key

    dimension_type = _dimension_type()
    admin = _admin_context(org)
    if kind == "group":
        dimension = dimension_type(org, "", "team", team_memory_key(org, "", user, subject))
        targets = [member.scope for member in api.list_collective_members(dimension, status="active", security=admin)]
        if targets:
            api.remove_collective_members(dimension, targets, security=admin)
        return

    target = Scope(org=org, user=user, agent=subject)
    if kind == "group_rejoin":
        dimension = dimension_type(org, "", "team", team)
        departed = api.list_collective_members(dimension, status="departed", security=admin)
        if any(member.scope == target for member in departed):
            api.add_collective_members(dimension, [Member(target)], security=admin)
    elif kind == "template":
        api.remove_collective_members(None, [target], security=admin)
    elif kind == "member":
        coordinates = {key: value for key, value in (("team", team), ("project", project)) if value}
        for dimension in dimensions_of(target, coordinates):
            api.remove_collective_members(dimension, [target], security=admin)


def _package_memory_config() -> dict:
    # The Worker may have connected Local since the package manager last read the configuration.
    from . import jiuwen_rail_builder as builder
    from .config import clear_config_cache

    clear_config_cache()
    return builder.load_memory_config()


def restore_expert_group_memory(group: str, templates: Iterable[str]) -> None:
    """Restore a validated roster only on the transition to installed."""
    from jiuwenswarm.common.memory_config import uses_personal_memory_service
    from jiuwenswarm.common.team_memory_binding import expert_memory_subject, team_memory_key
    from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

    from . import jiuwen_rail_builder as builder

    if not uses_personal_memory_service():
        return
    config = _package_memory_config()
    if builder.get_jiuwen_builtin_mode(config) != "local":
        managed_memory_http.restore_group_members(group, templates)
        return
    if not builder.is_jiuwen_builtin_memory(config) or not builder.local_memory_install_id(
        builder.get_jiuwen_builtin_config(config),
    ):
        return
    team = team_memory_key(*builder.get_collective_memory_owner(config), group)
    agents = ("main_agent", *(expert_memory_subject(group, name) for name in templates))
    _restore_local_group(config, team, agents)


def _local_rejoin_path(install_id: str, team: str) -> Path:
    from jiuwenswarm.common.paths import get_agent_root_dir

    key = hashlib.sha256(json.dumps([install_id, team]).encode()).hexdigest()[:32]
    return get_agent_root_dir() / "memory" / "local-rejoin" / f"{key}.json"


def _read_local_rejoin(path: Path) -> tuple[str, list[str]] | None:
    """Read a pending roster under the rejoin lock, discarding only malformed records."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        record = json.loads(data)
    except (ValueError, RecursionError):
        record = None
    match record:
        case [str() as connector, list() as agents]:
            if connector and all(isinstance(name, str) and name for name in agents):
                return connector, agents
    logger.warning("Discarding Local Team memory restoration: invalid pending roster")
    path.unlink(missing_ok=True)
    return None


def _cancel_local_rejoin(config: dict, team: str, subject: str = "") -> None:
    """A later removal takes precedence over a pending reinstall."""
    from jiuwenswarm.common.config_persistence import atomic_write

    from . import jiuwen_rail_builder as builder

    install_id = builder.local_memory_install_id(builder.get_jiuwen_builtin_config(config))
    path = _local_rejoin_path(install_id, team)
    with _local_rejoin_lock:
        if not subject:
            path.unlink(missing_ok=True)
            return
        record = _read_local_rejoin(path)
        if record is None:
            return
        connector, agents = record
        if subject in agents:
            agents = [name for name in agents if name != subject]
            atomic_write(path, json.dumps([connector, agents]).encode())


def _restore_local_group(config: dict, team: str, agents: tuple[str, ...], *, retry: bool = False) -> None:
    """Queue an install or retry it on the first Team turn with a live Local service."""
    from jiuwenswarm.common.config_persistence import atomic_write

    from . import jiuwen_rail_builder as builder

    settings = builder.get_jiuwen_builtin_config(config)
    install_id = builder.local_memory_install_id(settings)
    if not install_id or Path(install_id).name != install_id or install_id in {".", ".."}:
        return
    queued = retry
    try:
        path = _local_rejoin_path(install_id, team)
        if retry and not path.is_file():
            return
        with _local_rejoin_lock:
            from jiuwen_memory_entry.local.install import select_install
            from jiuwenswarm.server.runtime.memory_local_service import resolve_local_memory_home

            home = resolve_local_memory_home(settings)
            install = select_install(home, "jiuwenswarm", install_id=install_id)
            if install is None or install.state != "connected" or not install.connector_id:
                return
            if retry:
                record = _read_local_rejoin(path)
                if record is None:
                    return
                connector, pending = record
                if connector != install.connector_id:
                    logger.warning("Discarding Local Team memory restoration: connector changed")
                    path.unlink(missing_ok=True)
                    return
                agents = tuple(name for name in agents if name in pending)
            else:
                atomic_write(path, json.dumps([install.connector_id, agents]).encode())
                queued = True
            if _rejoin_departed_members(home, install, team, agents):
                path.unlink(missing_ok=True)
    except Exception as exc:
        if not queued:
            # The package manager reports installation failures before a retry file exists.
            raise
        logger.warning("Local Team memory restoration deferred (%s)", type(exc).__name__)


def _rejoin_departed_members(home, install, team: str, agents: Iterable[str]) -> bool:
    """Use the installed project's management endpoint without starting a Local service."""
    from jiuwen_memory.api import Member, Scope
    from jiuwen_memory_entry.local.client import ServiceClient
    from jiuwen_memory_entry.local.discovery import live_discovery

    instance = live_discovery(home)
    if instance is None:
        return False
    token = (home.installs_dir / install.install_id / "token").read_text(encoding="utf-8").strip()
    client = ServiceClient(instance, token, timeout=2.0)
    status = client.status()
    if not client.matches_installation(status, install.install_id, {
        "actor": asdict(install.actor), "project": install.project, "connector_id": install.connector_id,
    }):
        raise RuntimeError("Local installation identity changed")
    org, space, user = install.actor.org, install.project, install.actor.user
    dimension = _dimension_type()(org, space, "team", team)

    # The adapter only exposes the active roster. Query departures explicitly
    # so installing a new group cannot grant access to a new subject.
    def call(verb: str, **fields: Any) -> Any:
        code, result = client.post("/local/swarm/collective", {
            "verb": verb, "dimension": asdict(dimension), **fields,
        })
        if code != 200:
            raise RuntimeError(f"Local membership request failed ({code})")
        return result

    departed = [row["scope"] for row in call("list_collective_members", status="departed")]
    scopes = [Scope(org=org, space=space, user=user, agent=name) for name in agents]
    members = [asdict(Member(scope)) for scope in scopes if asdict(scope) in departed]
    if members:
        call("add_collective_members", members=members)
    return True


async def _revoke_membership(kind: str, subject: str, *, config: dict | None = None,
                             team: str = "", project: str = "") -> None:
    from jiuwenswarm.enterprise import is_enterprise
    from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

    from . import jiuwen_rail_builder as builder

    if is_enterprise():
        return
    config = _package_memory_config() if config is None else config
    if not builder.is_jiuwen_builtin_memory(config):
        return
    if builder.get_jiuwen_builtin_mode(config) == "local":
        # The Local service owns a separate data root and never replays the
        # managed HTTP journal, so the revocation must reach it directly.
        await _revoke_local_membership(kind, subject, config, team=team, project=project)
        return
    await asyncio.to_thread(managed_memory_http.revoke_membership, kind, subject, team=team, project=project)


async def _revoke_local_membership(kind: str, subject: str, config: dict, *,
                                  team: str, project: str) -> None:
    """Apply a revocation through the Local service's collective management lease."""
    from jiuwen_memory.api import Scope
    from jiuwenswarm.common.team_memory_binding import team_memory_key

    from . import jiuwen_rail_builder as builder

    if kind == "group":
        team = team_memory_key(*builder.get_collective_memory_owner(config), subject)
        await asyncio.to_thread(_cancel_local_rejoin, config, team)
    elif kind == "member" and team:
        await asyncio.to_thread(_cancel_local_rejoin, config, team, subject)
    dimension_type = _dimension_type()
    async with asyncio.timeout(10), _membership_client(config) as lease:
        if lease is None:
            logger.warning(
                "Memory membership revocation for %s was not applied: Local memory membership is unavailable",
                subject,
            )
            return
        membership, admin, (org, space, user) = lease
        if kind == "group":
            # Same key the team was enrolled under; the Local space is the installed project.
            dimension = dimension_type(org, space, "team", team)
            targets = await membership.active_collective_members(dimension, admin)
            if targets:
                await membership.detach_collective(dimension, targets, admin)
            return
        target = Scope(org=org, space=space, user=user, agent=subject)
        if kind == "template":
            await membership.detach_collective(None, [target], admin)
            return
        if kind == "member":
            coordinates = {key: value for key, value in (("team", team), ("project", project)) if value}
            for dimension in (dimension_type(org, space, key, value) for key, value in coordinates.items()):
                await membership.detach_collective(dimension, [target], admin)


async def revoke_expert_group_memory(group: str) -> None:
    """Revoke durable Team memberships after package uninstall."""
    if group:
        await _revoke_membership("group", group)


async def revoke_expert_template_memory(template: str) -> None:
    """Revoke memberships for a deleted standalone expert template."""
    from jiuwenswarm.common.team_memory_binding import expert_memory_subject

    if template:
        await _revoke_membership("template", expert_memory_subject(None, template))



async def change_expert_membership(ctx, member_name: str, template_ref: dict, added: bool) -> None:
    """Mirror a deliberate roster change through the trusted management lease."""
    from jiuwenswarm.common.team_memory_binding import resolve_expert_memory_subject

    agent = resolve_expert_memory_subject(ctx.memory_group, ctx.memory_experts, member_name, template_ref)
    if agent is None:
        return

    try:
        membership = _team_membership_config(ctx)
        if membership is None:
            return
        config, managed_only = membership
        if not added and managed_only:
            await _revoke_membership(
                "member", agent, config=config, team=ctx.memory_team, project=ctx.memory_project,
            )
            return

        async with _membership_client(config, create=True, managed_only=managed_only) as session:
            if session is None:
                return
            from jiuwen_memory.api import Member, Scope, dimensions_of

            client, admin, (org, space, user) = session
            scope = Scope(org=org, space=space, user=user, agent=agent)
            coordinates = {"team": ctx.memory_team}
            if ctx.memory_project:
                coordinates["project"] = ctx.memory_project
            for dimension in dimensions_of(scope, coordinates):
                if added:
                    await client.attach_collective(dimension, [Member(scope)], admin)
                else:
                    await client.detach_collective(dimension, [scope], admin)
    except Exception as exc:
        # Local mode has no journal replay, so name the subject for manual follow-up.
        logger.warning(
            "Memory membership change failed for %s (team=%s, project=%s, added=%s): %s",
            agent, ctx.memory_team, ctx.memory_project, added, type(exc).__name__,
        )
