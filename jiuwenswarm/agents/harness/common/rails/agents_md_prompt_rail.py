# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deliver workspace AGENTS.md through the append-only prompt attachments."""

import asyncio
import hashlib
from pathlib import Path

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts.prompt_attachment_manager import PromptAttachmentKind
from openjiuwen.harness.rails.base import DeepAgentRail

_SECTION = "project.agents_md"
_SOURCE = "jiuwenswarm.agents_md"
_MAX_ATTACHMENT_CHARS = 12_000
_MAX_DELTA_CHARS = 1_200


def _read_instructions(cwd: str | None, project_dir: str | None) -> tuple[Path, str, str | None] | None:
    """Read the nearest instructions within the bound project or working directory."""
    if not cwd and not project_dir:
        return None
    try:
        root = Path(project_dir or cwd).resolve()
        current = Path(cwd or project_dir).resolve()
        if not current.is_relative_to(root):
            current = root
        for directory in (current, *current.parents):
            if not directory.is_relative_to(root):
                break
            candidate = directory / "AGENTS.md"
            if not candidate.is_file() or not candidate.resolve().is_relative_to(root):
                continue
            with candidate.open("rb") as handle:
                raw = handle.read(_MAX_ATTACHMENT_CHARS * 4 + 1)
                if len(raw) > _MAX_ATTACHMENT_CHARS * 4:
                    handle.seek(0)
                    return candidate, hashlib.file_digest(handle, "sha256").hexdigest(), None
            text = raw.decode("utf-8-sig").strip()
            if text:
                return candidate, hashlib.sha256(raw).hexdigest(), text
            return None
    except (OSError, RuntimeError, UnicodeError):
        return None
    return None


def _revision_notice(path: Path, digest: str, previous: str | None, current: str | None) -> str:
    """Render a bounded update so the model has no reason to reload unchanged text."""
    notice = (
        f"Project instructions in `{path}` changed (revision {digest[:12]}). "
        "This revision supersedes older AGENTS.md content."
    )
    if previous is not None and current is not None:
        diff = _changed_lines(previous, current)
        if diff and len(diff) <= _MAX_DELTA_CHARS:
            return notice + "\nApply these changed lines to the earlier instructions:\n\n" + diff
    return notice + " If you have not read this revision, read only the sections needed for this turn."


def _changed_lines(previous: str, current: str) -> str:
    before, after = previous.splitlines(), current.splitlines()
    prefix = 0
    for old_line, new_line in zip(before, after):
        if old_line != new_line:
            break
        prefix += 1
    if prefix == len(before) == len(after):
        return ""
    suffix = 0
    for old_line, new_line in zip(reversed(before[prefix:]), reversed(after[prefix:])):
        if old_line != new_line:
            break
        suffix += 1
    removed = before[prefix:len(before) - suffix]
    added = after[prefix:len(after) - suffix]
    return "\n".join([
        f"Starting at line {prefix + 1}:",
        *("-" + line for line in removed),
        *("+" + line for line in added),
    ])


class AgentsMdPromptRail(DeepAgentRail):
    """Attach project instructions without replacing cached conversation prefixes."""

    def __init__(self) -> None:
        super().__init__()
        self._cwd: str | None = None
        self._project_dir: str | None = None

    def bind_workspace(self, *, cwd: str | None, project_dir: str | None) -> None:
        """Bind discovery to the workspace already resolved for this execution."""
        self._cwd = cwd
        self._project_dir = project_dir

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        """Publish an initial snapshot or a short revision notice."""
        manager = getattr(getattr(ctx, "agent", None), "prompt_attachment_manager", None)
        if manager is None or ctx.session is None or ctx.context is None:
            return
        writer = manager.bind_context(ctx)
        if not writer.session_id:
            return
        instructions = await asyncio.to_thread(_read_instructions, self._cwd, self._project_dir)
        state = ctx.session.get_state(_SOURCE) or {}
        if instructions is None:
            await writer.clear_section(_SECTION)
            if state:
                ctx.session.update_state({_SOURCE: {}})
            return

        path, digest, text = instructions
        heading = f"# Project instructions (from `{path}`, revision {digest[:12]})\n\n"
        if text is not None and len(heading) + len(text) > _MAX_ATTACHMENT_CHARS:
            text = None
        has_snapshot = manager.has_history_snapshot(ctx.context, writer.session_id)
        notice = ""
        if text is None or (has_snapshot and state and (
            state.get("path") != str(path) or state.get("digest") != digest
        )):
            previous = state.get("text") if state.get("path") == str(path) else None
            notice = _revision_notice(path, digest, previous, text)
        elif has_snapshot and state.get("path") == str(path):
            notice = state.get("notice") or ""
        if notice:
            content = notice
        else:
            content = heading + text
        await writer.add_section(
            _SECTION, content, PromptAttachmentKind.FILE, _SOURCE,
            priority=89, content_kind="text/markdown",
        )
        current = {"path": str(path), "digest": digest, "text": text, "notice": notice}
        if current != state:
            ctx.session.update_state({_SOURCE: current})
