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
# Leave room for the path and Markdown wrapper in the attachment renderer.
_MAX_CONTENT_BYTES = 10_000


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
                raw = handle.read(_MAX_CONTENT_BYTES + 1)
                if len(raw) > _MAX_CONTENT_BYTES:
                    handle.seek(0)
                    return candidate, hashlib.file_digest(handle, "sha256").hexdigest(), None
            text = raw.decode("utf-8-sig").strip()
            if text:
                return candidate, hashlib.sha256(raw).hexdigest(), text
            return None
    except (OSError, RuntimeError, UnicodeError):
        return None
    return None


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
        revision = f"{path}:{digest}"
        has_snapshot = manager.has_history_snapshot(ctx.context, writer.session_id)
        use_notice = text is None or (
            has_snapshot and bool(state) and (
                state.get("revision") != revision or state.get("notice") is True
            )
        )
        if use_notice:
            content = (
                f"Use the current project instructions in `{path}` (revision {digest[:12]}). "
                "Read that file now if this revision has not been read. "
                "This revision supersedes any earlier copy of AGENTS.md."
            )
        else:
            content = f"# Project instructions (from `{path}`, revision {digest[:12]})\n\n{text}"
        await writer.add_section(
            _SECTION, content, PromptAttachmentKind.FILE, _SOURCE,
            priority=89, content_kind="text/markdown",
        )
        ctx.session.update_state({_SOURCE: {"revision": revision, "notice": use_notice}})
