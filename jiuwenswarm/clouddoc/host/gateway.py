"""The gateway's side of co-scribe: build the watchers from the configuration, run
them, stop them.

Connections and documents come from the configuration only. Each connection is one
account and one watcher; all of them share one comment-state store, one watch
registry and one dispatcher, which is why a document may belong to one connection
only -- state and sessions are keyed by document id.

**A broken connection skips only itself.** A corrupt key is logged loudly at start
and the other connections come up; an unparseable document id skips only that
document. Nothing here makes an admission check (can the account edit, is the
document shared): those need the network, and the watcher makes them on its first
tick. The account's address is read from the key file; only a key that names none
asks the platform.

Nothing here runs on the Gateway's event loop while co-scribe is off:
``switched_on`` is the one read the plugin makes then, and it makes it in a worker
thread.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from jiuwenswarm.clouddoc.settings import deployment_config

logger = logging.getLogger(__name__)


@dataclass
class WatchedConnection:
    """One account and the watcher that polls its documents."""

    address: str
    credentials_file: str
    watcher: Any


def switched_on() -> bool:
    """Whether ``clouddoc.enabled`` is set, read from the configuration file as plain
    YAML: no model setup and no runtime imports, so a deployment that never turns
    co-scribe on pays one small file read. A file plain YAML cannot read is left to
    the full reader in ``watchers_enabled``, which is the one that decides.
    """
    try:
        import yaml

        from jiuwenswarm.common.paths import get_config_file

        with open(get_config_file(), encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh)
    except FileNotFoundError:
        return False
    except Exception:  # noqa: BLE001 - not plain YAML: let the full reader decide
        return True
    section = cfg.get("clouddoc") if isinstance(cfg, dict) else None
    return isinstance(section, dict) and bool(section.get("enabled"))


def watchers_enabled() -> bool:
    """Whether the watchers may start: co-scribe is on, and the agent will build the
    permission rail whose scene hook refuses every tool outside a comment turn's
    closed set. Without that rail the strip at the start of the turn would be the
    only boundary, and a tool added to the session later in the turn would run.
    An unreadable config is off.
    """
    try:
        cfg = deployment_config()
    except Exception:  # noqa: BLE001 - an unreadable config starts nothing
        logger.warning("[clouddoc] configuration unreadable; co-scribe not started", exc_info=True)
        return False
    section = cfg.get("clouddoc")
    if not isinstance(section, dict) or not section.get("enabled"):
        return False
    from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import (
        permission_rail_required,
    )

    if permission_rail_required(cfg.get("permissions")):
        return True
    logger.error(
        "[clouddoc] permissions are off with no always-on component, so comment turns "
        "would run without the permission rail; the watchers are not started"
    )
    return False


def _number(cfg: dict, key: str, default: float) -> float:
    """A numeric setting; the default when it is missing, not a number or not finite."""
    try:
        value = float(cfg.get(key, default))
    except (TypeError, ValueError):
        value = math.nan
    if math.isfinite(value):
        return value
    logger.warning("[clouddoc] %s is not a finite number, using %s", key, default)
    return default


def _stale_policy_grant(registry: Any, doc_id: str, policy: str) -> bool:
    """A grant the policy made that no longer matches it: another level, or a term
    that has run out -- judged by the registry's gate, so a term past its date counts
    before anything has flagged it.
    """
    entry = registry.get(doc_id)
    if entry is None or entry.get("issued_by") != "policy" or entry.get("revoked"):
        return False
    return entry.get("mode") != policy or registry.check(doc_id).reason == "expired"


def issue_by_policy(registry: Any, doc_ids: list[str], policy: str) -> list[str]:
    """Make the registry's policy grants match the adoption policy; returns the
    documents granted now.

    ``auto_watch_on_adopt: apply_scoped`` in the configuration is the owner's batch
    signature over the documents listed beside it, and it stands as long as the
    configuration says so: the grant has no term, and a grant the policy made
    earlier at another level, or under a term that has run out, is issued again.
    ``off`` (the default) issues nothing and withdraws every grant the policy made,
    so listing a document does not by itself let anyone dispatch a turn in it, and a
    document no longer listed loses the grant the policy gave it. A
    retired or unknown value reads as off, never as the one live level. Any other
    entry -- issued by hand, or revoked -- is the owner's word on that document and
    is left alone, and so is a document whose watch the owner revoked.
    """
    from jiuwenswarm.clouddoc.authority.watch_registry import MODES

    policy = (policy or "").strip()
    if policy not in ("", "off") and policy not in MODES:
        logger.warning("[clouddoc] auto_watch_on_adopt=%r is not a level, read as off", policy)
        policy = "off"
    covered = set() if policy in ("", "off") else set(doc_ids)
    for doc_id in list(registry.snapshot()["watches"]):
        if doc_id not in covered:
            registry.withdraw_policy_grant(doc_id)
    if not covered:
        return []
    issued = []
    for doc_id in doc_ids:
        if _stale_policy_grant(registry, doc_id, policy):
            registry.withdraw_policy_grant(doc_id)
        if registry.get(doc_id) is not None or registry.terminated_by_owner(doc_id):
            continue
        registry.issue(doc_id, policy, issued_by="policy", expires_at=None)
        issued.append(doc_id)
    return issued


class CloudDocService:
    """Every configured connection's watcher, started and stopped together.

    ``build`` and ``start`` are separate so a test can inspect what the
    configuration produced before anything polls.
    """

    def __init__(
        self,
        agent_client: Any,
        *,
        provider_factory: Callable[..., Any] | None = None,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self._agent_client = agent_client
        self._provider_factory = provider_factory
        self._now_fn = now_fn
        self.connections: list[WatchedConnection] = []

    async def build(self, cfg: dict | None = None) -> list[WatchedConnection]:
        """Build one watcher per usable connection. Returns them; nothing polls yet."""
        from jiuwenswarm.clouddoc.authority.watch_registry import (
            DEFAULT_DISPATCH_RATE_MAX,
            DEFAULT_DISPATCH_RATE_WINDOW_SECONDS,
            WatchRegistry,
        )
        from jiuwenswarm.clouddoc.providers.base import read_connection_specs
        from jiuwenswarm.clouddoc.providers.factory import build_provider
        from jiuwenswarm.clouddoc.state.store import CloudDocStore
        from jiuwenswarm.clouddoc.watch.dispatch import (
            DEFAULT_SESSION_MAX_TURNS,
            CloudDocDispatcher,
            make_cancel_fn,
        )
        from jiuwenswarm.clouddoc.watch.watcher import WatcherConfig

        if cfg is None:
            cfg = deployment_config().get("clouddoc") or {}
        roster = tuple(str(x) for x in (cfg.get("agent_roster") or []))
        factory = self._provider_factory or build_provider
        watcher_cfg = WatcherConfig(
            poll_interval_seconds=_number(cfg, "poll_interval_seconds", 30.0),
            turn_timeout_seconds=_number(cfg, "turn_timeout_seconds", 540.0),
            workmode_file=str(cfg.get("workmode_file") or ""),
        )
        store = CloudDocStore()
        dispatcher = CloudDocDispatcher(
            self._agent_client, store, watcher_cfg, now_fn=self._now_fn,
            session_max_turns=int(_number(cfg, "session_max_turns", DEFAULT_SESSION_MAX_TURNS)),
            cancel_fn=make_cancel_fn(self._agent_client, now_fn=self._now_fn),
        )
        registry = WatchRegistry(
            now_fn=self._now_fn,
            rate_max=int(_number(cfg, "dispatch_rate_max", DEFAULT_DISPATCH_RATE_MAX)),
            rate_window_seconds=_number(
                cfg, "dispatch_rate_window_seconds", DEFAULT_DISPATCH_RATE_WINDOW_SECONDS
            ),
        )
        policy = str(cfg.get("auto_watch_on_adopt") or "off")
        shared = (store, dispatcher, registry, watcher_cfg)
        taken: set[str] = set()
        self.connections = []
        for spec in read_connection_specs(cfg):
            if not spec["credentials_file"]:
                continue  # an empty key path leaves the connection off
            try:
                conn = await self._connect(spec, factory(spec["credentials_file"], agent_roster=roster),
                                           taken, shared)
            except Exception as exc:  # noqa: BLE001 - one bad connection must not block the rest
                logger.error(
                    "[clouddoc] connection %s skipped: %s", spec["credentials_file"], exc,
                )
                continue
            if conn is None:
                continue
            self.connections.append(conn)
        try:
            issue_by_policy(registry, [d for c in self.connections for d in c.watcher.docs], policy)
        except Exception:  # noqa: BLE001 - the watchers still start; the gate refuses without a watch
            logger.exception("[clouddoc] the adoption policy was not applied")
        return self.connections

    async def _connect(self, spec: dict, provider: Any, taken: set[str], shared: tuple) -> Any:
        from jiuwenswarm.clouddoc.providers.base import (
            UNSUPPORTED_KIND_DETAIL,
            is_supported_kind,
        )
        from jiuwenswarm.clouddoc.providers.factory import credential_address
        from jiuwenswarm.clouddoc.providers.kinds import persisted_kinds
        from jiuwenswarm.clouddoc.receipts import ReceiptStore
        from jiuwenswarm.clouddoc.watch.triggers import TriggerConfig
        from jiuwenswarm.clouddoc.watch.watcher import CloudDocCommentWatcher

        store, dispatcher, registry, watcher_cfg = shared
        address = credential_address(spec["credentials_file"])
        if not address:
            address = (await provider.self_identity()).address
        if not address:
            # A display name never matches a mention, so the watcher would answer nothing.
            logger.error("[clouddoc] connection %s names no account address, skipped", spec["credentials_file"])
            return None
        if any(c.address == address for c in self.connections):
            # The same account twice is two watchers answering every mention.
            logger.error("[clouddoc] connection %s repeats the account %s, skipped",
                         spec["credentials_file"], address)
            return None
        # Every unattended write goes through a receipt; without a sink the write
        # paths refuse, so a connection that cannot record does not start.
        provider.receipt_sink = ReceiptStore()
        docs = []
        for ref in spec["documents"]:
            try:
                doc_id = provider.parse_doc_ref(ref)
            except Exception as exc:  # noqa: BLE001 - one bad id must not drop the connection
                logger.error("[clouddoc] %s: document %r skipped: %s", address, ref, exc)
                continue
            if doc_id in taken:
                logger.warning("[clouddoc] %s is listed under two connections; kept under the first", doc_id)
                continue
            taken.add(doc_id)
            docs.append(doc_id)
        kinds = persisted_kinds(docs)
        retired = [d for d in docs if not is_supported_kind(kinds.get(d, ""))]
        if retired:
            logger.warning("[clouddoc] %s not watched: %s (%s)", address, ", ".join(retired),
                           UNSUPPORTED_KIND_DETAIL)
        watcher = CloudDocCommentWatcher(
            provider, store, TriggerConfig(sa_address=address), watcher_cfg,
            dispatch=dispatcher, now_fn=self._now_fn, registry=registry,
        )
        for doc_id in docs:
            if doc_id not in retired:
                watcher.watch(doc_id)
        return WatchedConnection(address=address, credentials_file=spec["credentials_file"], watcher=watcher)

    def start(self) -> None:
        for conn in self.connections:
            conn.watcher.start()
        logger.info(
            "[clouddoc] watching %d document(s) under %d connection(s)",
            sum(len(c.watcher.docs) for c in self.connections), len(self.connections),
        )

    async def stop(self) -> None:
        """Stop every watcher. A turn in flight is cancelled on the agentserver too,
        which is why this has to run before the agent client disconnects.
        """
        connections, self.connections = self.connections, []
        for conn in connections:
            try:
                await conn.watcher.stop()
            except Exception:  # noqa: BLE001 - one watcher failing to stop must not keep the rest running
                logger.exception("[clouddoc] watcher for %s did not stop cleanly", conn.address)
