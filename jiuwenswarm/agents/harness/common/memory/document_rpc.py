"""TUI management of the host's document memory and session plugin selection."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_gateway.common.mode_matrix import is_team_mode

from jiuwenswarm.common.coding_memory_paths import resolve_coding_memory_project_name
from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.team_memory_binding import team_memory_key
from jiuwenswarm.server.runtime.session.session_metadata import (
    get_session_equipment,
    get_session_metadata,
    save_session_equipment,
)

from .plugin import MEMORY_PLUGIN_ID, memory_plugin_selected_by_default


@dataclass(frozen=True)
class SessionScope:
    session_id: str
    mode: str
    project_dir: str
    agent_group: str


@dataclass(frozen=True)
class DocumentScope(SessionScope):
    project: str
    team: str
    root: Path
    documents: tuple[tuple[Path, str], ...]


def _session_scope(params: dict[str, Any]) -> SessionScope:
    from jiuwenswarm.enterprise import is_enterprise

    if is_enterprise():
        raise ValueError("Document file management requires a personal local Memory service")
    session_id = str(params.get("session_id") or "")
    metadata = get_session_metadata(session_id, cache_bust=True, enable_writeback=False) if session_id else {}
    if not metadata:
        raise ValueError("An existing session is required for memory management")
    mode = str(metadata.get("mode") or "agent.work.normal")
    if mode.startswith("team.design"):
        raise ValueError("Design sessions do not use document memory")
    project_dir = str(metadata.get("project_dir") or "")
    return SessionScope(session_id, mode, project_dir, str(metadata.get("agent_group_name") or ""))


def resolve_document_scope(params: dict[str, Any]) -> DocumentScope:
    return _document_scope(_session_scope(params))


def _document_scope(session: SessionScope) -> DocumentScope:
    from jiuwen_memory.storage.markdown_impl._md_path import collective_document_path

    from jiuwenswarm.server.runtime.managed_memory_http import (
        _memory_identity, _memory_root, bundled_memory_http_config,
        bundled_memory_uses_local, managed_memory_http,
    )

    from .jiuwen_rail_builder import get_collective_memory_owner, get_jiuwen_memory_scope
    from .local_documents import local_document_binding

    config, options = bundled_memory_http_config()
    project = resolve_coding_memory_project_name(session.project_dir)
    if bundled_memory_uses_local(config):
        root, agent = local_document_binding(config)
        # Match SwarmBuildContext's stable team key, not the installation's space.
        owner = get_collective_memory_owner(config)
    else:
        root = _memory_root().resolve()
        agent = get_jiuwen_memory_scope(config)["agent"]
        managed_owner = managed_memory_http.collective_owner()
        org, user = (managed_owner[0], managed_owner[2]) if managed_owner else _memory_identity(options)
        owner = (org, "", user)
    team = team_memory_key(*owner, session.agent_group) if is_team_mode(session.mode) else ""
    documents = [
        (root / "USER.md", "profile"),
        (root / "memory" / project / "MEMORY.md", "document_project"),
    ]
    for kind, key in (("agent", agent), ("project", project), ("team", team)):
        if key:
            parent_project = project if kind == "team" else ""
            path = collective_document_path(kind, key, project=parent_project)
            documents.append((root / path, "document_" + kind))
    return DocumentScope(session.session_id, session.mode, session.project_dir, session.agent_group,
                         project, team, root, tuple(documents))


def _document_files(scope: DocumentScope) -> list[dict[str, Any]]:
    from jiuwen_memory.storage.markdown_impl._md_path import is_diary_filename

    candidates = list(scope.documents)
    for path, kind in scope.documents:
        if kind == "document_project":
            candidates.extend((daily, kind) for daily in (path.parent / "daily_memory").glob("*.md")
                              if is_diary_filename(daily.name))
    files = []
    for path, kind in candidates:
        # A symbolic link must not broaden the selected document scope.
        if path.resolve() != path.absolute() or not path.is_relative_to(scope.root):
            continue
        exists = path.is_file()
        stat = path.stat() if exists else None
        text = path.read_text(encoding="utf-8") if exists else ""
        files.append({"path": str(path), "relative_path": str(path.relative_to(scope.root)),
                      "kind": kind, "exists": exists, "size": stat.st_size if stat else 0,
                      "mtime": stat.st_mtime if stat else 0, "lines": len(text.splitlines()), "chars": len(text)})
    return files


def _enabled(scope: SessionScope) -> bool:
    from jiuwenswarm.server.runtime.extension_package_manager import is_plugin_allowed

    saved = get_session_equipment(scope.session_id, cache_bust=True)
    if "plugin_names" in saved:
        return MEMORY_PLUGIN_ID in saved["plugin_names"] and is_plugin_allowed(MEMORY_PLUGIN_ID)
    return memory_plugin_selected_by_default({"mode": scope.mode})


def _toggle(scope: SessionScope, params: dict[str, Any]) -> dict[str, Any]:
    from jiuwenswarm.server.runtime.extension_package_manager import is_plugin_allowed

    old = _enabled(scope)
    new = params.get("value", not old)
    if not isinstance(new, bool):
        raise TypeError("Memory plugin selection must be a boolean")
    if new and not is_plugin_allowed(MEMORY_PLUGIN_ID):
        raise ValueError("The memory plugin is not installed or is disabled")
    saved = get_session_equipment(scope.session_id, cache_bust=True)
    names = [name for name in saved.get("plugin_names", []) if name != MEMORY_PLUGIN_ID]
    if new:
        names.append(MEMORY_PLUGIN_ID)
    save_session_equipment(scope.session_id, agent_template_name=saved.get("agent_template_name", ""),
                           plugin_names=names, mcp=saved.get("mcp"))
    return {"key": "memory_enabled", "old_value": old, "new_value": new,
            "mode_affected": scope.mode, "needs_restart": False}


def _selection_status(session: SessionScope) -> dict[str, Any]:
    from jiuwenswarm.agents.harness.common import memory_rpc as legacy

    return {"current_mode": session.mode, "storage_mode": "document", "engine": "jiuwen",
              "enabled": _enabled(session), "proactive": False, "auto_memory_enabled": False,
              "forbidden_enabled": legacy.is_forbidden_enabled(get_config())}


async def handle_document_memory(method: str, workspace: str, params: dict[str, Any]) -> dict[str, Any]:
    from jiuwenswarm.agents.harness.common import memory_rpc as legacy

    session = await asyncio.to_thread(_session_scope, params)
    if method == "memory.toggle":
        if params.get("key") == "memory_forbidden_enabled":
            return await legacy.handle_memory_toggle(workspace, session.mode, params)
        if params.get("key") not in {"memory_enabled", "plugin_enabled"}:
            raise ValueError("Use memory_enabled to select the session memory plugin")
        return await asyncio.to_thread(_toggle, session, params)

    status = await asyncio.to_thread(_selection_status, session) if method == "memory.status" else {}
    if method == "memory.status" and params.get("selection_only") is True:
        return status
    try:
        scope = await asyncio.to_thread(_document_scope, session)
        files = await asyncio.to_thread(_document_files, scope)
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        if method != "memory.status":
            raise exc
        return {**status, "document_error": str(exc)}
    if method == "memory.list":
        return {"files": files, "mode": scope.mode, "provider": "jiuwen",
                "project_dir": scope.project_dir}
    if method == "memory.edit":
        path = Path(str(params.get("path") or "")).expanduser()
        if not path.is_absolute():
            path = scope.root / path
        selected = next((item for item in files if item["path"] == str(path.absolute())), None)
        if selected is None:
            return {"path": str(path), "exists": False, "editable": False,
                    "kind": "unknown", "content_preview": "", "reason": "File is outside this session's document scope"}
        text = await asyncio.to_thread(path.read_text, encoding="utf-8") if selected["exists"] else ""
        return {**selected, "editable": True, "content_preview": "\n".join(text.splitlines()[:20])}
    if method == "memory.open":
        return {"memory_dir": str(scope.root), "project_memory_dir": scope.project_dir or workspace,
                "directories": [{"label": kind, "path": str(path.parent)}
                                for path, kind in scope.documents
                                if path.resolve() == path.absolute() and path.is_relative_to(scope.root)]}
    if method == "memory.status":
        return {**status,
                "document_root": str(scope.root), "project": scope.project, "team": scope.team,
                "project_memory": {"files_count": sum(item["exists"] for item in files),
                                   "total_chars": sum(item["chars"] for item in files),
                                   "project_dir": scope.project_dir}}
    raise ValueError("Unsupported memory management operation")
