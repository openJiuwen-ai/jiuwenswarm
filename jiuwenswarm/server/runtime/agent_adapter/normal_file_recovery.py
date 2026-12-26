"""File recovery for one unattended Normal session. No shared draft storage."""
from __future__ import annotations

import os
import secrets
import stat
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from openjiuwen.core.sys_operation.cwd import get_project_root
from openjiuwen.harness.tools import filesystem as fs
from openjiuwen.harness.tools.base_tool import ToolOutput


def _session_id(session=None):
    if session is None:
        session = fs.get_current_session()
    return getattr(session, "get_session_id", lambda: None)()


def _version(path):
    """Limit recovery to small, regular files inside the current project."""
    try:
        info = os.lstat(path)
        root = Path(get_project_root()).resolve(strict=True)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 512 * 1024:
            return None
        if root == root.parent or not Path(path).resolve(strict=True).is_relative_to(root):
            return None
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    except (OSError, RuntimeError, ValueError, TypeError):
        return None


@dataclass
class _Draft:
    path: str
    version: tuple
    content: str
    session_id: str | None
    key: str = field(default_factory=lambda: secrets.token_hex(6))
    ranges: list = field(default_factory=list)
    complete: bool = False


def _next_read(ranges):
    offset = fs._first_unread_offset(ranges)
    stop = min((start - 1 for start, _ in ranges if start > offset + 1), default=None)
    return f"offset={offset}" + (f", limit={stop - offset}" if stop is not None else "")


class EvalReader(fs.ReadFileTool):
    """Bounded per-tool ranges. Explicit reads only, invalidated on any version change."""

    draft: _Draft | None = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._coverage = {}

    def ranges_for(self, path, version, sid):
        cached = self._coverage.get(path)
        if cached and cached[:2] == (version, sid):
            return list(cached[2])
        return []

    async def invoke(self, inputs, **kwargs):
        try:
            path = fs._resolve_tool_file_path(self.operation, inputs.get("file_path"))
        except (AttributeError, ValueError):
            return await super().invoke(inputs, **kwargs)
        version = _version(path)
        result = await super().invoke(inputs, **kwargs)
        data = result.data
        if not result.success or not version or not isinstance(data, dict) or data.get("file_path") != path:
            return result
        sid = _session_id(kwargs.get("session"))
        draft = self.draft
        if draft and draft.path == path and draft.version != _version(path):
            self.draft = None
        state = fs._FILE_READ_REGISTRY.get(path)
        if (not state or not state.total_lines or not data.get("start_line") or not data.get("end_line")
                or version != _version(path)):
            return result
        interval = (data["start_line"], data["end_line"])
        ranges = fs._merge_range(self.ranges_for(path, version, sid), interval)
        self._coverage.pop(path, None)
        if len(self._coverage) >= 32:
            self._coverage.pop(next(iter(self._coverage)))
        self._coverage[path] = (version, sid, ranges)
        if draft and draft.path == path and draft.version == version and draft.session_id == sid:
            draft.ranges = fs._merge_range(draft.ranges, interval)
            draft.complete = fs._ranges_cover(draft.ranges, 1, state.total_lines)
        return result


class EvalWriter(fs.WriteFileTool):
    """Retry through the original Core writer after an explicit, complete read."""

    RETRY_GUIDANCE = (
        "To reuse a draft, read the full file with read_file, then pass the same file_path "
        "and retry_id (omit content). "
        "For new text use file_path and content (omit retry_id)."
    )

    def __init__(self, reader):
        super().__init__(reader.operation, language="en")
        self.reader = reader
        self.card.input_params = deepcopy(self.card.input_params)
        params = self.card.input_params
        params["required"] = ["file_path"]
        params["properties"]["retry_id"] = {
            "type": "string",
            "description": "Reuse the blocked draft after a full read_file. Omit content.",
        }
        params["properties"]["content"]["description"] += " Omit when using retry_id."

    async def invoke(self, inputs, **kwargs):
        if not isinstance(inputs, dict):
            return await super().invoke(inputs, **kwargs)
        if "retry_id" in inputs:
            return await self._retry(inputs, kwargs)
        content = inputs.get("content")
        try:
            path = fs._resolve_tool_file_path(self.operation, inputs.get("file_path"))
        except ValueError:
            return await super().invoke(inputs, **kwargs)
        draft = self.reader.draft
        if draft and draft.path == path:
            self.reader.draft = None
        result = await super().invoke(inputs, **kwargs)
        blocked = ("Error: File has not been read yet:", "Error: File has not been fully read yet.")
        if result.success or not str(result.error).startswith(blocked):
            return result
        if not isinstance(content, str) or not content or len(content.encode("utf-8", "replace")) > 256 * 1024:
            return result
        version = _version(path)
        if not version or not self.reader._is_plain_text_candidate(path):
            return result
        draft = _Draft(path, version, content, _session_id(kwargs.get("session")))
        draft.ranges = self.reader.ranges_for(path, version, draft.session_id)
        # If Core has lost its read state it must be rebuilt before any overwrite.
        state = fs._FILE_READ_REGISTRY.get(path)
        if not state or not state.total_lines or fs._ranges_cover(draft.ranges, 1, state.total_lines):
            draft.ranges = []
        self.reader.draft = draft
        return ToolOutput(
            success=False,
            error=(
                f'Write refused. Latest draft retry_id="{draft.key}". '
                f'Continue read_file at {_next_read(draft.ranges)}. '
                f"{self.RETRY_GUIDANCE} "
                "For a partial change use edit_file instead."
            ),
        )

    async def _retry(self, inputs, kwargs):
        draft = self.reader.draft
        if (not draft or inputs.get("retry_id") != draft.key or "content" in inputs
                or draft.session_id != _session_id(kwargs.get("session"))):
            return ToolOutput(success=False, error=(
                ("Never send content and retry_id together. " if "content" in inputs else "Invalid draft. ")
                + self.RETRY_GUIDANCE
            ))
        try:
            path = fs._resolve_tool_file_path(self.operation, inputs.get("file_path"))
        except ValueError as error:
            return ToolOutput(success=False, error=str(error))
        if path != draft.path:
            return ToolOutput(success=False, error="Draft belongs to a different file.")
        async with fs._get_file_edit_lock(path):
            if self.reader.draft is not draft or draft.version != _version(path):
                if self.reader.draft is draft:
                    self.reader.draft = None
                return ToolOutput(
                    success=False,
                    error="Draft expired or file changed. Reread, then use file_path and content only (omit retry_id).",
                )
            if not draft.complete:
                next_read = _next_read(draft.ranges)
                return ToolOutput(success=False, error=(
                    f"Draft not written. Continue read_file at {next_read}. {self.RETRY_GUIDANCE}"
                ))
            self.reader.draft = None
            return await super().invoke({"file_path": path, "content": draft.content}, **kwargs)


class EvalEditor(fs.EditFileTool):
    """Allow scoped literal edits and preview rejected edits for model confirmation."""

    direct_edit = False

    def _can_edit_unread(self, path: str) -> bool:
        return (
            self.direct_edit
            and bool(_version(path))
            and self.reader._is_plain_text_candidate(path)
        )

    def __init__(self, reader):
        super().__init__(reader.operation, language="en")
        self.reader = reader

    async def invoke(self, inputs, **kwargs):
        result = await super().invoke(inputs, **kwargs)
        changed = str(result.error).startswith("Error: File has been modified since read:")
        if result.success or not (changed or str(result.error).startswith("Error: File must be read before editing:")):
            return result
        old = inputs.get("old_string") if isinstance(inputs, dict) else None
        if not isinstance(old, str) or not old.strip() or len(old) > 2048 or inputs.get("replace_all"):
            return result
        try:
            path = fs._resolve_tool_file_path(self.operation, inputs.get("file_path"))
        except ValueError:
            return result
        version = _version(path)
        if not version or not self.reader._is_plain_text_candidate(path):
            return result
        raw = await self.reader._read_raw_text_for_edit_state(path)
        if not raw or raw.content.count(old) != 1 or version != _version(path):
            return result
        offset = raw.content.count("\n", 0, raw.content.index(old))
        limit = len(old.splitlines())
        lines = raw.content.splitlines()[offset:offset + limit]
        if limit > 40 or sum(map(len, lines)) > 2300 or old.rstrip("\n") not in "\n".join(lines):
            return result
        # An edit preview never counts as explicit approval to reuse a write draft.
        preview = await fs.ReadFileTool.invoke(
            self.reader, {"file_path": path, "offset": offset, "limit": limit},
        )
        if not preview.success or version != _version(path) or preview.data.get("line_count") != limit:
            return result
        return ToolOutput(
            success=False,
            data=result.data,
            error=(
                ("File changed since your read. Check the current version. " if changed else "") +
                "No edit made. read_file returned the matching lines below. "
                "Check them, then retry edit_file only if correct.\n" + preview.data["content"]
            ),
        )
