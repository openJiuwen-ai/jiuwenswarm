# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deliver versioned workspace instructions in a separately tagged history stream."""

from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.llm import SystemMessage, ToolMessage, UserMessage
from openjiuwen.core.foundation.tool.base import ToolCard, ToolExposure
from openjiuwen.core.foundation.tool.function.function import LocalFunction
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts.prompt_attachment_manager import (
    PromptAttachment,
    PromptAttachmentContextWriter,
    PromptAttachmentKind,
    PromptAttachmentManager,
    register_prompt_attachment_rebuild_callback,
)
from openjiuwen.harness.rails.base import DeepAgentRail

from .workspace_instruction_memory import (
    INSTRUCTION_READ_TOOL as _READ_TOOL,
    INSTRUCTION_SOURCE as _SOURCE,
    instruction_terms,
    is_workspace_instruction_evidence,
)

_SECTION = "project.agents_md"
_MAX_ATTACHMENT_CHARS = 12_000
_MAX_DIFF_INPUT_BYTES = 128 * 1024
_MAX_DIFF_LINES = 1_200
_MAX_DELTA_CHARS = 1_200
_MAX_REVISION_CHARS = 3_600
_MAX_REVISIONS = 3
_INDEX_PAGE_LINES = 40
_MAX_SECTION_CHARS = 4_000
_MAX_INDEX_ENTRIES = 24
_COMPACTION_BOUNDARIES = ("[FULL_COMPACT_BOUNDARY]", "[SESSION_MEMORY_BOUNDARY]")
_COMPACTION_SUMMARIES = (
    "<memory_block_round>", "<memory_block_current>", "<memory_block_dialogue>", "<memory_block_session>",
)
_HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$")


@dataclass(frozen=True)
class _Instructions:
    path: Path
    digest: str
    text: str
    total_lines: int


def _read_instructions(cwd: str | None, project_dir: str | None) -> _Instructions | None:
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
                raw = handle.read(_MAX_DIFF_INPUT_BYTES)
                digest = hashlib.sha256(raw)
                newlines = raw.count(b"\n")
                last = raw[-1:]
                remaining = handle.read(64 * 1024)
                if remaining:
                    # Index only complete lines in the bounded prefix. Hash the whole
                    # file so edits beyond the index still invalidate the revision.
                    raw = raw[:raw.rfind(b"\n") + 1]
                while remaining:
                    digest.update(remaining)
                    newlines += remaining.count(b"\n")
                    last = remaining[-1:]
                    remaining = handle.read(64 * 1024)
            text = raw.decode("utf-8-sig")
            total_lines = newlines + int(bool(last and last != b"\n"))
            if text.strip() or total_lines > len(text.splitlines()):
                return _Instructions(candidate, digest.hexdigest(), text, total_lines)
            return None
    except (OSError, RuntimeError, UnicodeError):
        return None
    return None


def _line_changes(previous: str, current: str) -> list[tuple[str, int, int, int, int]] | None:
    """Return independent changed ranges without comparing unbounded histories."""
    before, after = previous.splitlines(), current.splitlines()
    if max(len(before), len(after)) > _MAX_DIFF_LINES:
        return None
    return [
        (kind, a, b, c, d)
        for kind, a, b, c, d in SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
        if kind != "equal"
    ]


def _format_delta(
    previous: str, current: str, changes: list[tuple[str, int, int, int, int]],
) -> str | None:
    before, after = previous.splitlines(), current.splitlines()
    parts = []
    size = 0
    for _, start_old, end_old, start_new, end_new in changes:
        rows = [
            f"Old line {start_old + 1}, new line {start_new + 1}:",
            *("-" + line for line in before[start_old:end_old]),
            *("+" + line for line in after[start_new:end_new]),
        ]
        size += sum(len(row) + 1 for row in rows)
        if size > _MAX_DELTA_CHARS:
            return None
        parts.extend(rows)
    return "\n".join(parts)


def _sections(document: _Instructions) -> list[tuple[int, int, str]]:
    lines = document.text.splitlines()
    sections = []
    first, title = 1, "Preamble"
    fence = ""
    for number, line in enumerate(lines, 1):
        stripped = line.lstrip()
        for delimiter in ("```", "~~~"):
            if stripped.startswith(delimiter) and (not fence or fence == delimiter):
                fence = "" if fence else delimiter
                break
        match = _HEADING.match(line) if not fence else None
        if match:
            if first < number:
                sections.append((first, number - 1, title))
            first, title = number, match.group(1)[:96]
    if first <= len(lines):
        sections.append((first, len(lines), title))
    if len(lines) < document.total_lines:
        sections.append((len(lines) + 1, document.total_lines, "Unindexed remainder"))
    return sections


def _section_index(
    document: _Instructions, changes: list[tuple[str, int, int, int, int]] | None = None,
) -> str:
    sections = _sections(document)
    if changes:
        affected = set()
        for index, (first, last, _) in enumerate(sections):
            if any(first - 1 < max(start + 1, end) and start < last for _, _, _, start, end in changes):
                affected.add(index)
        sections = [
            (first, last, ("[changed] " if index in affected else "") + title)
            for index, (first, last, title) in enumerate(sections)
        ]
        sections.sort(key=lambda item: not item[2].startswith("[changed]"))
    entries = [f"- lines {first}-{last}: {title}" for first, last, title in sections[:_MAX_INDEX_ENTRIES]]
    if len(sections) > _MAX_INDEX_ENTRIES:
        entries.append(f"- {len(sections) - _MAX_INDEX_ENTRIES} additional sections are on disk.")
    return "\n".join([
        f"Current file has {document.total_lines} lines. Indexed sections are not loaded instructions.",
        f"Use {_READ_TOOL} with this revision and one-based start_line/end_line (at most {_INDEX_PAGE_LINES} lines).",
        "Read only the sections needed for the task, starting with changed sections on a new revision. "
        "Reuse results already read for this revision; do not reread a section just to reconfirm it.",
        *entries,
    ])


def _snapshot(document: _Instructions) -> tuple[str, bool]:
    heading = f"# Project instructions (from `{document.path}`, revision {document.digest[:12]})\n\n"
    text = document.text.rstrip()
    if len(heading) + len(text) <= _MAX_ATTACHMENT_CHARS and len(document.text.splitlines()) == document.total_lines:
        return heading + text, False
    return heading + _section_index(document), True


def _revision(document: _Instructions, state: dict[str, Any]) -> tuple[str, bool]:
    changes = None
    previous_text = state.get("text")
    has_complete_index = (
        state.get("indexed_lines") == state.get("total_lines")
        and len(document.text.splitlines()) == document.total_lines
    )
    if state.get("path") == str(document.path) and has_complete_index and isinstance(previous_text, str):
        changes = _line_changes(previous_text, document.text)
    previous = str(state.get("digest") or "")[:12]
    intro = (
        f"Project instructions in `{document.path}` changed (revision {document.digest[:12]}, "
        f"previous {previous}). This revision supersedes older AGENTS.md content."
    )
    if changes is not None and not state.get("indexed") and len(document.text) < _MAX_ATTACHMENT_CHARS:
        delta = _format_delta(state["text"], document.text, changes)
        if delta == "":
            return intro + " Instruction lines are unchanged; reuse sections already read.", False
        if delta is not None:
            return intro + "\nApply these changed lines to the earlier instructions:\n\n" + delta, False
    return intro + "\n\n" + _section_index(document, changes), True


def _own_message(message: Any, session_id: str) -> bool:
    return (getattr(message, "metadata", None) or {}).get(_SOURCE) == session_id


def _active_instructions(messages: list, session_id: str) -> list:
    active = []
    for message in messages:
        content = getattr(message, "content", None)
        if (
            isinstance(message, SystemMessage)
            and isinstance(content, str)
            and content.startswith(_COMPACTION_BOUNDARIES)
        ):
            active.clear()
        if _own_message(message, session_id):
            active.append(message)
    return active


def _compaction_view(messages: list, terms: list[str]) -> tuple[list, str]:
    """Keep conversation summaries while dropping attributed workspace-rule lines."""
    result = []
    signature = hashlib.sha256()
    found = False
    for message in messages:
        content = getattr(message, "content", None)
        if isinstance(content, str) and content.startswith(_COMPACTION_SUMMARIES):
            found = True
            cleaned = "\n".join(
                line for line in content.splitlines()
                if not is_workspace_instruction_evidence(line, terms)
            )
            signature.update(cleaned.encode("utf-8"))
            if cleaned != content:
                message = message.model_copy(update={"content": cleaned})
        result.append(message)
    return result, signature.hexdigest() if found else ""


def _read_section(
    document: _Instructions, start_line: int, end_line: int, character_offset: int,
) -> dict[str, Any] | None:
    digest = hashlib.sha256()
    output = []
    chars = 0
    last_line = start_line - 1
    continuation = None
    with document.path.open("rb") as handle:
        for number, raw in enumerate(handle, 1):
            digest.update(raw)
            if continuation is not None or not start_line <= number <= end_line:
                continue
            line = raw.decode("utf-8-sig" if number == 1 else "utf-8")
            offset = character_offset if number == start_line else 0
            if offset > len(line):
                return {"error": "The character offset is past the end of the start line."}
            text = line[offset:]
            remaining = _MAX_SECTION_CHARS - chars
            output.append(text[:remaining])
            chars += len(output[-1])
            if len(text) > remaining:
                continuation = {"start_line": number, "character_offset": offset + remaining}
            else:
                last_line = number
    if digest.hexdigest() != document.digest:
        return None
    return {
        "revision": document.digest[:12], "start_line": start_line, "end_line": last_line,
        "content": "".join(output), "truncated": continuation is not None, "continuation": continuation,
    }


class AgentsMdPromptRail(DeepAgentRail):
    """Append ordinary revisions and replace only the tagged instruction stream on rebuild."""

    def __init__(self) -> None:
        super().__init__()
        self._cwd: str | None = None
        self._project_dir: str | None = None

    def init(self, agent: Any) -> None:
        """Register a reader restricted to the same file as native delivery."""
        manager = getattr(agent, "ability_manager", None)
        if manager is None:
            return
        card = ToolCard(
            id="jiuwenswarm_read_project_instructions",
            name=_READ_TOOL,
            idempotent=True,
            description="Read a bounded section of the active AGENTS.md revision shown in project instructions.",
            input_params={
                "type": "object",
                "properties": {
                    "revision": {"type": "string", "description": "Revision from the current instruction index"},
                    "start_line": {"type": "integer", "minimum": 1},
                    "end_line": {"type": "integer", "minimum": 1},
                    "character_offset": {"type": "integer", "minimum": 0},
                },
                "required": ["revision", "start_line", "end_line"],
            },
        )
        card.exposure = ToolExposure.DIRECT
        card.set_exposure_declared(True)
        manager.add_ability(card, LocalFunction(card=card, func=self.read_section))

    async def read_section(
        self, revision: str, start_line: int, end_line: int, character_offset: int | None = None,
    ) -> dict[str, Any]:
        """Read only the currently bound file, at the requested exact revision."""
        if character_offset is None:
            character_offset = 0
        if not 1 <= start_line <= end_line < start_line + _INDEX_PAGE_LINES or character_offset < 0:
            return {"error": f"Specify an inclusive range of 1 to {_INDEX_PAGE_LINES} lines."}
        document = await asyncio.to_thread(_read_instructions, self._cwd, self._project_dir)
        if document is None:
            return {"error": "There is no active AGENTS.md."}
        if revision not in (document.digest, document.digest[:12]):
            return {"error": "AGENTS.md has changed. Use the current index.", "revision": document.digest[:12]}
        if start_line > document.total_lines:
            return {"error": "The requested range starts after the end of the file."}
        try:
            result = await asyncio.to_thread(_read_section, document, start_line, end_line, character_offset)
        except (OSError, UnicodeError):
            return {"error": "The current AGENTS.md section is unavailable."}
        if result is None:
            return {"error": "AGENTS.md changed while reading. Use the next index."}
        return result

    def bind_workspace(self, *, cwd: str | None, project_dir: str | None) -> None:
        """Bind discovery to the workspace already resolved for this execution."""
        self._cwd = cwd
        self._project_dir = project_dir

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        """Publish a coherent snapshot or revision before the next model request."""
        manager = getattr(getattr(ctx, "agent", None), "prompt_attachment_manager", None)
        if manager is None or ctx.session is None or ctx.context is None:
            return
        writer = manager.bind_context(ctx)
        if not writer.session_id:
            return
        document = await asyncio.to_thread(_read_instructions, self._cwd, self._project_dir)
        await self._sync_instructions(ctx, manager, writer, document)

        if manager.group_after_user_message:
            async def rebuild() -> None:
                await self._sync_instructions(ctx, manager, writer, document)

            register_prompt_attachment_rebuild_callback(ctx.extra, _SECTION, rebuild)

    @staticmethod
    async def _sync_instructions(
        ctx: AgentCallbackContext,
        manager: PromptAttachmentManager,
        writer: PromptAttachmentContextWriter,
        document: _Instructions | None,
    ) -> None:
        session_id = writer.session_id
        state = ctx.session.get_state(_SOURCE) or {}
        messages = ctx.context.get_messages(with_history=True)
        identity = (str(document.path), document.digest) if document is not None else (None, None)
        same_revision = identity == (state.get("path"), state.get("digest"))
        terms = state.get("memory_terms", [])
        if not same_revision or "memory_terms" not in state:
            previous = instruction_terms(terms, state.get("text") or "")
            terms = instruction_terms(previous, document.text if document is not None else "")
        cleaned, compaction = _compaction_view(messages, terms)
        history = _active_instructions(messages, session_id)
        operation = getattr(ctx.context, "summary_compaction_id", None)
        compacted = compaction != state.get("compaction", "") or operation != state.get("compaction_operation")
        snapshot_present = bool(history and history[0].metadata.get("mode") == "snapshot")
        if document is None and not state.get("path") and not history:
            return
        if not compacted and snapshot_present and same_revision:
            return
        rebuild = (
            compacted or not snapshot_present or document is None or state.get("path") != identity[0]
            or len(history) > _MAX_REVISIONS
        )
        content, indexed = _revision(document, state) if not rebuild and document is not None else ("", False)
        if not rebuild and sum(len(message.content) for message in history[1:]) + len(content) > _MAX_REVISION_CHARS:
            rebuild = True
        if rebuild:
            remaining = []
            for message in cleaned:
                if _own_message(message, session_id):
                    continue
                if isinstance(message, ToolMessage) and message.name == _READ_TOOL:
                    message = message.model_copy(
                        update={"content": "[Earlier workspace instructions read; use the current revision.]"},
                    )
                remaining.append(message)
            if remaining != messages:
                ctx.context.set_messages(remaining)
            # Retire the previous shared attachment section on upgrade. Its
            # historical envelopes may also contain unrelated dynamic sections.
            if "notice" in state:
                await writer.clear_section(_SECTION)
            if document is not None:
                content, indexed = _snapshot(document)
            else:
                content = (
                    "The workspace AGENTS.md is no longer active. "
                    "Disregard instructions from its earlier revisions."
                )
        attachment = PromptAttachment(
            id=_SECTION, section=_SECTION, kind=PromptAttachmentKind.FILE,
            content=content, source=_SOURCE, session_id=session_id, content_kind="text/markdown",
        )
        rendered = (
            manager.render_history_snapshot([attachment]) if rebuild
            else manager.render_delta([attachment], [])
        )
        await ctx.context.add_messages(UserMessage(
            content=rendered,
            metadata={
                # The shared attachment manager prunes its own history after
                # compaction. This stream has an independent revision lifecycle.
                _SOURCE: session_id,
                "mode": "snapshot" if rebuild else "delta",
                "project_instructions_revision": identity[1],
            },
        ))
        ctx.session.update_state({_SOURCE: {
            "path": identity[0], "digest": identity[1], "text": document.text if document else "",
            "indexed_lines": len(document.text.splitlines()) if document else 0,
            "total_lines": document.total_lines if document else 0,
            "indexed": indexed,
            "memory_terms": terms,
            "compaction": compaction,
            "compaction_operation": operation,
        }})
