"""CloudDocToolkit: the clouddoc tools.

The tool contract:

* The parameter is always ``doc_id``, accepts a URL or a bare id, and is
  **normalized at the entrance**. Authorization compares the normalized value;
  comparing the raw argument would fail every time a user pastes a link in chat.
* The framework passes every declared parameter, so an optional one arrives as
  ``None`` rather than absent: declare them all, default them all, and treat
  ``None`` as absent.
* Every return is a structured ``{"ok": bool, "detail": str, ...}``.
* **A refusal returns, it never raises.** An exception becomes a ``Tool execution
  error`` and trips ``ToolCallResilienceRail``, dressing up a deterministic safety
  refusal as a transient fault.
"""

from __future__ import annotations

from jiuwenswarm.clouddoc.tools.applying import ApplyingTools
from jiuwenswarm.clouddoc.tools.base import ToolkitBase
from jiuwenswarm.clouddoc.tools.cards import Tool
from jiuwenswarm.clouddoc.tools.common import (
    ALL_TOOL_NAMES,
    EFFECT_CLASSES,
    UNATTENDED_ALLOWLIST,
    UNATTENDED_DENYLIST,
    UNATTENDED_FAMILIES,
    UNATTENDED_FORBIDDEN_PREFIXES,
    unattended_allowlist_for,
)
from jiuwenswarm.clouddoc.tools.documents import DocumentTools
from jiuwenswarm.clouddoc.tools.editing import EditingTools
from jiuwenswarm.clouddoc.tools.reading import ReadingTools
from jiuwenswarm.clouddoc.tools.regions import RegionTools

__all__ = [
    "ALL_TOOL_NAMES",
    "EFFECT_CLASSES",
    "UNATTENDED_ALLOWLIST",
    "UNATTENDED_DENYLIST",
    "UNATTENDED_FAMILIES",
    "UNATTENDED_FORBIDDEN_PREFIXES",
    "CloudDocToolkit",
    "ToolkitBase",
    "unattended_allowlist_for",
]

# The order the tools are offered in, whichever groups are present.
_TOOL_ORDER = (
    "clouddoc_write_region",
    "clouddoc_add_page",
    "clouddoc_read",
    "clouddoc_list_comments",
    "clouddoc_reply_comment",
    "clouddoc_create_document",
    "clouddoc_share_document",
    "clouddoc_trash_document",
    "clouddoc_list_documents",
    "clouddoc_batch_edit",
    "clouddoc_apply_for_comment",
    "clouddoc_workmode_get",
    "clouddoc_workmode_edit",
)


class CloudDocToolkit(ReadingTools, EditingTools, ApplyingTools, RegionTools, DocumentTools):
    """One instance per session, caching the provider's revision so a read can be
    chained into an edit.

    ``turn_doc_id`` is where this turn's authorization scope is read: it returns the
    ``doc_id`` from the turn's metadata, or ``None`` on the chat path, which imposes
    no constraint. The real reader lives on the agentserver side; this stays an
    injectable seam so it can be tested offline.
    """

    def get_tools(self) -> list[Tool]:
        tools = [
            *self._reading_tools(),
            *self._editing_tools(),
            *self._applying_tools(),
            *self._regions_tools(),
            *self._documents_tools(),
        ]
        rank = {name: i for i, name in enumerate(_TOOL_ORDER)}
        return sorted(tools, key=lambda tool: rank[tool.card.name])
