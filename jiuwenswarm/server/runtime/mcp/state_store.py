# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""MCP connection state store.

MCP connection state lives in ``<workspace>/mcp/state.json``.
connect/disconnect mutate this file; ``get_mcp_servers`` merges it with
config.yaml's hand-written ``mcp.servers`` so upper layers (adapter /
handlers / registry) read one combined list. The ``enabled`` flag here is
the TUI/global-default switch only — the web channel ignores it and loads
by chat.send's ``mcp`` field instead.

Layout::

    {
      "version": 1,
      "mcp": {
        "<name>": {
          "transport": "sse|stdio|streamable-http",
          "url": "...",            # remote
          "headers": {...},        # ${VAR} placeholders preserved verbatim
          "command": "...",        # stdio
          "args": [...],
          "env": {...},
          "timeout_s": 600,
          "integration_type": "remote-mcp|stdio-mcp|cli",
          "state": "connected|disconnected",
          "enabled": false,        # TUI-only default switch; web ignores
          "is_default": false,     # web session default-equipment switch
          "server_id_scope": "mcp:<name>",
          "skills": ["..."]        # cli/skill-only
        }
      },
      "mounts": {}
    }

Regular token values are never stored here — only ``${VAR}`` placeholders.
CredentialStore resolves protected records at ``McpServerConfig`` build time.
Access and refresh tokens live in the encrypted CredentialStore; connection
headers keep placeholders. Deployment may temporarily write a one-time
enrollment secret into the private state file. Keep it out of config views
and use it only for AgentServer enrollment.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from jiuwenswarm.common.paths import get_workspace_dir  # re-export for test patches
from jiuwenswarm.server.runtime.mcp.paths import resolve_mcp_workspace_dir

logger = logging.getLogger(__name__)

_STATE_VERSION = 1
_STATE_FILE = "state.json"

_MCP_ROOT = "mcp"


def _mcp_root() -> Path:
    """<workspace>/mcp/ — unified MCP data root."""
    return resolve_mcp_workspace_dir(get_workspace_dir) / _MCP_ROOT

# Serialize all state.json mutations; reload reads are concurrent-safe (a
# stale snapshot at worst yields a "not yet connected" result, which a retry
# on the next reload corrects).
_lock = threading.Lock()


def _state_path(workspace_dir: Path | None = None) -> Path:
    root = _mcp_root() if workspace_dir is None else Path(workspace_dir) / _MCP_ROOT
    return root / _STATE_FILE


def _empty_state() -> dict[str, Any]:
    return {"version": _STATE_VERSION, "mcp": {}, "mounts": {}}


def _load(path: Path | None = None) -> dict[str, Any]:
    """Read state.json; tolerant of BOM and a missing/corrupt file."""
    p = path if path is not None else _state_path()
    if not p.is_file():
        return _empty_state()
    try:
        # utf-8-sig tolerates a BOM written by legacy tooling (PowerShell
        # Set-Content -Encoding utf8), matching CredentialStore's behavior.
        with p.open("r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("[mcp.state] failed to read %s: %s", p, exc)
        return _empty_state()
    if not isinstance(data, dict):
        return _empty_state()
    data.setdefault("version", _STATE_VERSION)
    data.setdefault("mcp", {})
    data.setdefault("mounts", {})
    return data


def _save(state: dict[str, Any], *, path: Path | None = None) -> bool:
    """Write a private state file atomically and report whether it persisted."""
    p = path if path is not None else _state_path()
    tmp = None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=p.parent,
                                         prefix=".state-", delete=False) as fh:
            tmp = Path(fh.name)
            json.dump(state, fh, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(tmp, p)
    except OSError as exc:
        logger.warning("[mcp.state] failed to write %s: %s", p, exc)
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                logger.warning("[mcp.state] could not remove temporary state file")
        return False
    return True


def read_mcp_state() -> dict[str, Any]:
    """Public read for ``get_mcp_servers`` to merge. Returns a fresh dict."""
    with _lock:
        return _load()


def get_mcp_record(name: str, *, workspace_dir: Path | None = None) -> dict[str, Any] | None:
    """Return one MCP's state record, or None if absent."""
    n = str(name or "").strip()
    if not n:
        return None
    with _lock:
        return _load(_state_path(workspace_dir)).get("mcp", {}).get(n)


def list_connected_mcps() -> list[dict[str, Any]]:
    """All MCPs that should be treated as live (state in {connected, connecting}).

    Both states mean "the MCP has an entry the agent should register / a token
    it should inject / skills it should see":

    * ``connected`` — fully registered, tools available.
    * ``connecting`` — connect in progress (CLI OAuth in flight, or the
      handler hasn't flipped it to connected yet). The entry was persisted so
      a restart re-reads it (connecting is treated like connected for the
      reload/init path), but the frontend must show "connecting" until the
      handler flips it.

    ``registered`` (custom MCP freshly created, never connected) and
    ``disconnected`` are excluded — they have no live MCP server and no
    reason to be registered on restart.

    Used by get_mcp_servers (MCP registration), init, and credential sync.
    For the frontend's "is this connected" check, use
    :func:`list_truly_connected_mcps` (connected only) — ``connecting`` must
    render as "connecting", not "connected".
    """
    with _lock:
        cons = _load().get("mcp", {})
    out: list[dict[str, Any]] = []
    for name, c in cons.items():
        if isinstance(c, dict) and c.get("state") in ("connected", "connecting"):
            rec = dict(c)
            rec["name"] = name
            out.append(rec)
    return out


def list_truly_connected_mcps() -> list[dict[str, Any]]:
    """MCPs with state==connected ONLY (``connecting`` excluded).

    The frontend's "connected" badge reflects only fully-registered MCPs —
    an MCP mid-connect (state==connecting) must show "connecting", so the
    user doesn't see "connected" while apply is still running or may fail.
    Use this for connection_state derivation; use :func:`list_connected_mcps`
    for registration/credential paths that must include connecting MCPs too.
    """
    with _lock:
        cons = _load().get("mcp", {})
    out: list[dict[str, Any]] = []
    for name, c in cons.items():
        if isinstance(c, dict) and c.get("state") == "connected":
            rec = dict(c)
            rec["name"] = name
            out.append(rec)
    return out


def list_connecting_mcps() -> list[dict[str, Any]]:
    """MCPs with state==connecting (connect in progress, not yet connected).

    Drives the frontend's "connecting" badge. Distinct from connected (the
    apply/register is not done) and from registered (the user did initiate
    connect, so a restart should re-register it — list_connected_mcps
    includes both connected and connecting for that reason).
    """
    with _lock:
        cons = _load().get("mcp", {})
    out: list[dict[str, Any]] = []
    for name, c in cons.items():
        if isinstance(c, dict) and c.get("state") == "connecting":
            rec = dict(c)
            rec["name"] = name
            out.append(rec)
    return out


def list_tui_enabled_mcps() -> list[dict[str, Any]]:
    """Live state.json MCPs whose TUI/global-default ``enabled`` flag is True.

    The TUI channel (root adapter) loads the union of config.yaml
    ``enabled`` and these state.json ``enabled=True`` records — its global
    default set. Web ignores ``enabled`` (it loads by chat.send's ``mcp``
    field), so a web-connected MCP with ``enabled=False`` stays out of the
    TUI set until the user enables it there.

    ``state`` in {connected, connecting} means "live entry to register";
    ``registered``/``disconnected`` are excluded (no live server). C/D
    (skill-only / pure-cli) have no MCP host and are filtered out by
    ``record_to_mcp_entry`` at the call site (they surface via skills, and
    the root adapter never scans MCP skill dirs).
    """
    out: list[dict[str, Any]] = []
    for rec in list_connected_mcps():
        if rec.get("enabled") is True:
            out.append(rec)
    return out


def connected_mcp_skill_dirs() -> list[dict[str, str]]:
    """Derive the MCP skill scan dirs from state.json's connected records.

    An MCP's bundled skills surface to the agent only while it is connected
    (state==connected). Deriving the dir list from state.json makes the skill
    scan always reflect the live connection state — disconnect removes the
    state.json record, and the skill disappears on the next scan.

    Returns ``[{"name": <mcp>, "dir": <abs skills dir>}]`` for each connected
    MCP whose ``mcp/skills/<name>/`` dir exists on disk. remote/stdio MCPs
    (no bundled skills) never get a dir written, so they're naturally absent.
    """
    skills_root = _mcp_root() / "skills"
    out: list[dict[str, str]] = []
    for rec in list_connected_mcps():
        name = str(rec.get("name", "") or "").strip()
        if not name:
            continue
        d = skills_root / name
        if d.is_dir():
            out.append({"name": name, "dir": str(d)})
    return out


def list_registered_mcps() -> list[dict[str, Any]]:
    """All custom MCP records, regardless of lifecycle state.

    Used by mcp.list so custom MCPs surface in every state — the user needs
    to see a registered one to click connect, a connecting one must keep its
    card visible (with the "connecting" badge) instead of vanishing mid-probe
    (#8368: any concurrent mine-list refresh during the up-to-60s connecting
    window used to drop the record and make the card disappear), and a
    connected/disconnected one is plainly part of "mine". The consumer
    (registry.list_marketplace_mcps) maps every state — including the
    connecting branch and an else fallback to disconnected — so no state may
    be filtered out here. Marketplace MCPs aren't returned here (they're
    discovered by scanning the package dir); this only returns custom MCPs
    whose definition lives in state.json because they have no package on disk.
    """
    with _lock:
        cons = _load().get("mcp", {})
    out: list[dict[str, Any]] = []
    for name, c in cons.items():
        if not isinstance(c, dict):
            continue
        rec = dict(c)
        rec["name"] = name
        out.append(rec)
    return out


def upsert_mcp_record(
    name: str,
    entry: dict[str, Any],
    *,
    state: str = "connected",
    integration_type: str | None = None,
    skills: list[str] | None = None,
    enabled: bool | None = None,
    update_time: int | None = None,
) -> dict[str, Any]:
    """Insert or update an MCP record. ``entry`` is the build_config_entry
    result (or a custom-mcp dict); its transport/url/headers/command/args/env
    fields are stored verbatim (placeholders preserved for CredentialStore).

    ``enabled`` is the TUI/global-default switch (default False on first
    insert): only the TUI channel reads it to decide its loaded set; web
    ignores it entirely (web loads by chat.send's ``mcp`` field). Pass
    ``enabled=True`` when the TUI creates an MCP (add = immediately on);
    leave False (default) for web-connected MCPs so they don't pollute the
    TUI default set. Pass a non-None value on update to flip it; ``None``
    leaves the existing value untouched.
    """
    n = str(name or "").strip()
    if not n:
        raise ValueError("mcp name is required")
    with _lock:
        st = _load()
        cons = st.setdefault("mcp", {})
        prior = cons.get(n)
        record = dict(prior) if isinstance(prior, dict) else {}
        # First insert defaults enabled=False; later upserts preserve it
        # unless the caller passes an explicit value.
        if "enabled" not in record and prior is None:
            record["enabled"] = False
        # Merge the entry's transport/connection fields (placeholders kept).
        # None / "" clears optional fields so edit forms can wipe timeout /
        # dynamic_token_url instead of leaving the previous value behind.
        for k in (
            "transport", "url", "headers", "command", "args", "env",
            "timeout_s", "server_id_scope", "dynamic_token_url", "ssl_verify", "server_tls_verify",
            "cwd",
        ):
            if k not in entry:
                continue
            value = entry[k]
            if value is None or value == "":
                record.pop(k, None)
            else:
                record[k] = value
        record["state"] = state
        if integration_type is not None:
            record["integration_type"] = integration_type
        if skills is not None:
            record["skills"] = list(skills)
        if enabled is not None:
            record["enabled"] = bool(enabled)
        if update_time is not None:
            record["update_time"] = int(update_time)
        cons[n] = record
        _save(st)
        return dict(record)


def remove_mcp_record(name: str) -> dict[str, Any] | None:
    """Delete an MCP record. Returns the removed record or None."""
    n = str(name or "").strip()
    if not n:
        return None
    with _lock:
        st = _load()
        cons = st.get("mcp", {})
        removed = cons.pop(n, None)
        if removed is not None:
            _save(st)
        return removed


def set_mcp_state(name: str, *, state: str) -> None:
    """Flip an MCP's connection state (e.g. registered -> connected).

    Used by connect_mcp for custom MCPs whose definition already lives in
    state.json — connecting just flips the state, the definition fields stay
    as-is.
    """
    n = str(name or "").strip()
    if not n:
        raise ValueError("mcp name is required")
    with _lock:
        st = _load()
        cons = st.get("mcp", {})
        rec = cons.get(n)
        if not isinstance(rec, dict):
            raise KeyError(f"mcp '{n}' not found in state")
        rec["state"] = str(state or "").strip()
        _save(st)


def set_mcp_state_if(name: str, *, expected: str, state: str) -> bool:
    """Flip state only when the record is still in ``expected``.

    Lets a startup probe settle a ``connecting`` record without overwriting a
    connect that completed while the probe was in flight.
    """
    n = str(name or "").strip()
    if not n:
        raise ValueError("mcp name is required")
    with _lock:
        st = _load()
        rec = (st.get("mcp") or {}).get(n)
        if not isinstance(rec, dict) or rec.get("state") != expected:
            return False
        rec["state"] = str(state or "").strip()
        _save(st)
        return True


def clear_mcp_bootstrap_secret(name: str, *, workspace_dir: Path, expected: str) -> bool:
    """Clear the consumed secret without removing a replacement from a rotation."""
    path = _state_path(workspace_dir)
    with _lock:
        st = _load(path)
        record = st.get("mcp", {}).get(name)
        if not isinstance(record, dict) or record.get("bootstrap_secret") != expected:
            return False
        record.pop("bootstrap_secret", None)
        if record.get("auth_mode") == "bootstrap":
            record["auth_mode"] = "oauth"
        return _save(st, path=path)


def record_to_mcp_entry(name: str, record: dict[str, Any]) -> dict[str, Any] | None:
    """Convert a state.json MCP record into an mcp.servers-shaped dict.

    Mirrors the shape build_config_entry produces, so get_mcp_servers can
    merge state.json MCPs into the same list config.yaml uses, and the
    adapter's _build_mcp_server_config consumes them identically.

    Returns None for skill-only MCPs (no transport/url/command — only a
    ``server_id_scope`` + skills). These have no MCP server to register, so
    they must NOT appear in the merged mcp.servers list. Skill-only MCPs
    surface via their bundled skills (SkillManager), not the MCP server
    registry.
    """
    n = str(name or "").strip()
    has_mcp_host = bool(
        record.get("transport")
        or record.get("url")
        or record.get("command")
    )
    if not has_mcp_host:
        return None
    entry: dict[str, Any] = {"name": n}
    transport = record.get("transport") or "streamable-http"
    entry["transport"] = transport
    for k in (
        "url", "headers", "command", "args", "env",
        "timeout_s", "server_id_scope", "dynamic_token_url", "ssl_verify", "server_tls_verify",
        "cwd", "description",
    ):
        if k in record and record[k] is not None:
            entry[k] = record[k]
    # enabled is TUI-only; carry it through so TUI's loader can filter on it.
    # Absent (legacy record) reads as False via .get default at the call site.
    if "enabled" in record:
        entry["enabled"] = bool(record["enabled"])
    return entry


def set_mcp_enabled(name: str, *, enabled: bool) -> None:
    """Flip an MCP's TUI/global-default ``enabled`` flag (connect state stays).

    TUI-only: the web channel never reads ``enabled`` (it loads by chat.send's
    ``mcp`` field). Flipping ``enabled`` off keeps the connection alive (config
    + credentials stay), it only hides the MCP from the TUI default set.
    """
    n = str(name or "").strip()
    if not n:
        raise ValueError("mcp name is required")
    with _lock:
        st = _load()
        cons = st.get("mcp", {})
        rec = cons.get(n)
        if not isinstance(rec, dict):
            raise KeyError(f"mcp '{n}' not found in state")
        rec["enabled"] = bool(enabled)
        _save(st)


def list_default_mcps() -> list[str]:
    """Names of live MCPs flagged ``is_default`` (web session default set).

    Only ``state`` in {connected, connecting} records qualify — a default
    flag on a disconnected/registered MCP is inert (skipped at restore time;
    ``reconcile_session_mcp`` failure isolation is the backstop).
    """
    with _lock:
        cons = _load().get("mcp", {})
    out: list[str] = []
    for name, c in cons.items():
        if not isinstance(c, dict):
            continue
        if c.get("is_default") is True and c.get("state") in ("connected", "connecting"):
            out.append(name)
    return sorted(out)


def list_default_flagged_mcps() -> list[str]:
    """Names of ALL records flagged ``is_default`` (any state).

    For the settings UI: a default-flagged MCP whose connection dropped must
    still show as "default but unavailable", not silently vanish.
    """
    with _lock:
        cons = _load().get("mcp", {})
    return sorted(
        name
        for name, c in cons.items()
        if isinstance(c, dict) and c.get("is_default") is True
    )


def replace_default_mcps(names: list[str]) -> None:
    """Atomically replace the whole ``is_default`` set under one lock.

    Clears ``is_default`` on every record not in ``names`` and sets it on
    every record in ``names``. Raises ``KeyError`` for a name with no
    state.json record (validation of connect state is the caller's job).
    """
    with _lock:
        st = _load()
        cons = st.get("mcp", {})
        wanted = {str(n or "").strip() for n in names if str(n or "").strip()}
        missing = wanted - set(cons)
        if missing:
            raise KeyError(f"mcp not found in state: {sorted(missing)}")
        changed = False
        for name, rec in cons.items():
            if not isinstance(rec, dict):
                continue
            target = name in wanted
            # Missing key reads as None, which covers the "set a new flag"
            # case; the single branch below handles both set and clear.
            if rec.get("is_default") is not target:
                rec["is_default"] = target
                changed = True
        if changed:
            _save(st)


__all__ = [
    "read_mcp_state",
    "get_mcp_record",
    "list_connected_mcps",
    "list_truly_connected_mcps",
    "list_connecting_mcps",
    "list_tui_enabled_mcps",
    "list_default_mcps",
    "list_default_flagged_mcps",
    "connected_mcp_skill_dirs",
    "list_registered_mcps",
    "upsert_mcp_record",
    "remove_mcp_record",
    "set_mcp_state",
    "set_mcp_state_if",
    "clear_mcp_bootstrap_secret",
    "set_mcp_enabled",
    "replace_default_mcps",
    "record_to_mcp_entry",
]


# --------------------------------------------------------------------------- #
# common 注入点自注册：import 即注册，供 common 经
# ``common.external_providers.provider("mcp_state")`` 反向取用（分层规则 R1）。
# --------------------------------------------------------------------------- #
def _register_common_provider() -> None:
    import sys

    from e2a.provider_domains import PROVIDER_DOMAIN_MCP_STATE

    from jiuwenswarm.common.external_providers import register

    register(PROVIDER_DOMAIN_MCP_STATE, sys.modules[__name__])


_register_common_provider()
