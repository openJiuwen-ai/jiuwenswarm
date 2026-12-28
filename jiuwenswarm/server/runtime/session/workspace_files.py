# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Read-only workspace browsing for an already-bound single-Agent session."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from jiuwenswarm.server.runtime.session.extension_runs import active_run


MAX_TREE_DEPTH = 8
MAX_TREE_NODES = 512
MAX_DIRECTORY_ENTRIES = 100
MAX_EXPANDED_DIRECTORIES = 100
MAX_TREE_BYTES = 96 * 1024
MAX_PATH_LENGTH = 1024
MAX_TEXT_BYTES = 16 * 1024

_IMAGE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".ico": "image/x-icon", ".avif": "image/avif", ".svg": "image/svg+xml",
}
_TEXT_SUFFIXES = frozenset({
    ".md", ".mdx", ".txt", ".log", ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs",
    ".ts", ".tsx", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".conf",
    ".cfg", ".xml", ".html", ".htm", ".css", ".scss", ".less", ".sh", ".bash",
    ".zsh", ".ps1", ".bat", ".cmd", ".c", ".h", ".cpp", ".hpp", ".cs", ".java",
    ".kt", ".kts", ".go", ".rs", ".rb", ".php", ".swift", ".sql", ".r", ".lua",
    ".vue", ".svelte", ".csv", ".tsv", ".env", ".gitignore", ".dockerignore",
    ".editorconfig", ".properties", ".rst", ".tex", ".graphql", ".proto", ".ipynb",
})


@dataclass(frozen=True, slots=True)
class SessionFileWorkspace:
    """A host-owned lookup result; unavailable results never have a root."""

    status: str
    root: Path | None = None
    cwd: Path | None = None
    project_root: Path | None = None
    message: str = ""


@dataclass
class _TreeBudget:
    nodes: int = 0
    bytes: int = 0
    truncated: bool = False
    read_failed: bool = False


def _valid_session_id(value: str) -> bool:
    return (
        isinstance(value, str) and bool(value) and len(value) <= 256
        and value not in {".", ".."}
        and not any(character in value for character in ("/", "\\", ":", "\0"))
    )


def _relative_path(value: str, *, allow_root: bool = False) -> str:
    if allow_root and value == "":
        return ""
    if not isinstance(value, str) or not value or len(value) > MAX_PATH_LENGTH:
        raise ValueError("A normalized relative workspace path is required")
    if "\\" in value or ":" in value or "\0" in value:
        raise ValueError("A normalized relative workspace path is required")
    if PurePosixPath(value).is_absolute() or PureWindowsPath(value).drive:
        raise ValueError("A normalized relative workspace path is required")
    if any(part in {"", ".", ".."} for part in value.split("/")):
        raise ValueError("A normalized relative workspace path is required")
    return value


def _confined(root: Path, relative: str) -> Path:
    relative = _relative_path(relative, allow_root=True)
    target = root
    for part in PurePosixPath(relative).parts:
        target = target / part
        if target.is_symlink():
            raise PermissionError("Symbolic links are not supported in session workspaces")
    target = target.resolve(strict=True)
    if target != root and root not in target.parents:
        raise PermissionError("The path leaves this session's workspace")
    return target


def _preview_type(path: Path) -> tuple[str, str]:
    suffix = path.suffix.lower()
    if suffix in _IMAGE_TYPES:
        return "image", _IMAGE_TYPES[suffix]
    if suffix == ".pdf":
        return "pdf", "application/pdf"
    mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if not suffix or suffix in _TEXT_SUFFIXES:
        return "text", "text/plain" if mime_type == "application/octet-stream" else mime_type
    if mime_type.startswith("text/") or mime_type in {
        "application/json", "application/xml", "application/javascript",
    }:
        return "text", "text/plain" if mime_type == "application/octet-stream" else mime_type
    return "unsupported", mime_type


class SessionWorkspaceFiles:
    """Read only an active session's verified project. Never infer a root from process cwd."""

    async def workspace(self, session_id: str, channel_id: str = "web") -> SessionFileWorkspace:
        del channel_id
        run = active_run(session_id) if _valid_session_id(session_id) else None
        if run is None or run.project_root is None or run.cwd is None:
            return SessionFileWorkspace("unavailable", message="No active project for this session")
        try:
            root = await asyncio.to_thread(run.project_root.resolve, strict=True)
            cwd = await asyncio.to_thread(run.cwd.resolve, strict=True)
            if not root.is_dir() or not cwd.is_dir() or not cwd.is_relative_to(root):
                return SessionFileWorkspace("unavailable", message="The workspace is unavailable")
            return SessionFileWorkspace("ready", root=root, cwd=cwd, project_root=root)
        except (OSError, RuntimeError, ValueError):
            return SessionFileWorkspace("unavailable", message="The workspace is unavailable")

    async def files(
        self,
        session_id: str,
        expanded_paths: list[str],
        channel_id: str = "web",
    ) -> dict[str, Any]:
        """List the root and explicitly expanded directories within tree budgets."""
        if not isinstance(expanded_paths, list) or len(expanded_paths) > MAX_EXPANDED_DIRECTORIES:
            return {"status": "error", "treeData": [], "message": "Invalid expanded directory list"}
        try:
            expanded = {_relative_path(path) for path in expanded_paths}
        except (TypeError, ValueError):
            return {"status": "error", "treeData": [], "message": "Invalid expanded directory path"}
        workspace = await self.workspace(session_id, channel_id)
        if workspace.status != "ready":
            return {"status": workspace.status, "treeData": [], "message": workspace.message}
        try:
            return await asyncio.to_thread(self._files, workspace.root, expanded)
        except (OSError, RuntimeError, ValueError):
            return {"status": "error", "treeData": [], "message": "The workspace directory could not be read"}

    def _files(self, root: Path, expanded: set[str]) -> dict[str, Any]:
        # Expanded keys are repeated in the component props, so charge their
        # serialized bytes to the same budget before adding directory nodes.
        budget = _TreeBudget(bytes=len(json.dumps(sorted(expanded), ensure_ascii=True).encode("utf-8")))
        tree, truncated = self._directory(root, "", expanded, 1, budget)
        result: dict[str, Any] = {
            "status": "ready", "treeData": tree,
            "truncated": budget.truncated or truncated, "readFailed": budget.read_failed,
        }
        if result["readFailed"]:
            result["message"] = "Some workspace directories could not be read; refresh to retry"
        elif result["truncated"]:
            result["message"] = "Only part of this directory tree is shown because the browsing limit was reached"
        return result

    def _directory(
        self,
        root: Path,
        relative: str,
        expanded: set[str],
        depth: int,
        budget: _TreeBudget,
    ) -> tuple[list[dict[str, Any]], bool]:
        directory = _confined(root, relative)
        entries: list[os.DirEntry[str]] = []
        truncated = False
        with os.scandir(directory) as iterator:
            for entry in iterator:
                if len(entries) == MAX_DIRECTORY_ENTRIES:
                    truncated = True
                    break
                entries.append(entry)
        entries.sort(key=lambda item: (not item.is_dir(follow_symlinks=False), item.name.casefold(), item.name))
        nodes: list[dict[str, Any]] = []
        for entry in entries:
            path = f"{relative}/{entry.name}" if relative else entry.name
            try:
                if entry.is_symlink():
                    continue
                path = _relative_path(path)
                target = _confined(root, path)
                file_stat = target.stat()
            except (OSError, RuntimeError, ValueError):
                budget.read_failed = True
                continue
            if not stat.S_ISDIR(file_stat.st_mode) and not stat.S_ISREG(file_stat.st_mode):
                continue
            node: dict[str, Any] = {
                "key": path, "title": entry.name, "path": path,
                "kind": "directory" if stat.S_ISDIR(file_stat.st_mode) else "file",
            }
            node_bytes = len(json.dumps(node, ensure_ascii=True).encode("utf-8")) + 64
            if budget.nodes >= MAX_TREE_NODES or budget.bytes + node_bytes > MAX_TREE_BYTES:
                truncated = True
                break
            budget.nodes += 1
            budget.bytes += node_bytes
            if node["kind"] == "directory":
                node["loaded"] = False
                if path in expanded and depth < MAX_TREE_DEPTH:
                    try:
                        children, child_truncated = self._directory(root, path, expanded, depth + 1, budget)
                        node.update({"children": children, "loaded": True})
                        if child_truncated:
                            node["truncated"] = True
                    except (OSError, RuntimeError, ValueError):
                        budget.read_failed = True
                elif path in expanded:
                    node["truncated"] = True
                    truncated = True
            nodes.append(node)
        budget.truncated = budget.truncated or truncated
        return nodes, truncated

    async def read_file(
        self, session_id: str, path: str, channel_id: str = "web", *, user_id: str = "",
    ) -> dict[str, Any]:
        """Return a bounded UTF-8 text preview within this session’s project.

        The caller supplies the session from its trusted invocation context.
        """
        try:
            relative = _relative_path(path)
        except (TypeError, ValueError):
            return {"status": "forbidden", "file": None}
        workspace = await self.workspace(session_id, channel_id)
        if workspace.status != "ready":
            return {"status": workspace.status, "file": None}
        try:
            return await asyncio.to_thread(
                self._read_file, workspace.root, relative, session_id=session_id, user_id=user_id,
            )
        except FileNotFoundError:
            return {"status": "missing", "file": None}
        except PermissionError:
            return {"status": "forbidden", "file": None}
        except (OSError, RuntimeError, ValueError):
            return {"status": "error", "file": None}

    @staticmethod
    def _read_file(root: Path, relative: str, *, session_id: str, user_id: str = "") -> dict[str, Any]:
        target = _confined(root, relative)
        kind, mime_type = _preview_type(target)
        if kind != "text":
            return {"status": "unsupported", "file": None}
        initial = target.stat()
        if not stat.S_ISREG(initial.st_mode):
            return {"status": "unsupported", "file": None}
        if initial.st_size > MAX_TEXT_BYTES:
            return {"status": "too_large", "file": None}
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NONBLOCK", 0)
        descriptor = os.open(target, flags, 0o600)
        with os.fdopen(descriptor, "rb") as stream:
            current = os.fstat(stream.fileno())
            if not stat.S_ISREG(current.st_mode):
                return {"status": "unsupported", "file": None}
            if _confined(root, relative) != target or not os.path.samestat(current, initial):
                raise PermissionError("The file changed while opening it")
            if current.st_size > MAX_TEXT_BYTES:
                return {"status": "too_large", "file": None}
            data = stream.read(MAX_TEXT_BYTES + 1)
            if len(data) > MAX_TEXT_BYTES:
                return {"status": "too_large", "file": None}
            if b"\0" in data:
                return {"status": "unsupported", "file": None}
            try:
                content = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                return {"status": "unsupported", "file": None}
            return {"status": "ready", "file": {
                "name": Path(relative).name, "path": relative, "mimeType": mime_type,
                "size": len(data), "content": content,
            }}
