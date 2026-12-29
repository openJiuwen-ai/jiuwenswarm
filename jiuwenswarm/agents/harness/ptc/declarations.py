# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Single-source-of-truth tool partitioning and TS declaration generator for PTC.

Implements Section 5.11.1 of D-20261202-1105-ptc-mode:
- Class A (outer direct tools kept top-level, excluded from JS `tools.*` & `ALL_TOOLS`):
  PTC entry tools (`run_code`, `wait_code`), user interaction & delivery
  (`ask_user`, `send_file_to_user`, client tools, Plan transition tools),
  subagent & delegation family, multimodal tools, and selected memory tools.
- Class B (high-frequency `DIRECT` tools embedded as TS signatures in `run_code.description`):
  Selected tools intersected with active `AbilityManager` registrations.
- Class C (deferred / long-tail tools discovered via `ALL_TOOLS` + `tools.tool_search`
  and invoked via `tools.tool_call({ name, args })`).
- Class D (outer-hidden meta tools moved inside script namespace): `tool_search`, `tool_call`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
import re
from typing import Any

PTC_ENTRY_TOOLS: frozenset[str] = frozenset({"run_code", "wait_code"})

PTC_USER_INTERACTION_TOOLS: frozenset[str] = frozenset(
    {
        "ask_user",
        "send_file_to_user",
        "enter_plan_mode",
        "exit_plan_mode",
        "switch_mode",
    }
)

PTC_SUBAGENT_DELEGATION_TOOLS: frozenset[str] = frozenset(
    {
        "task_tool",
        "subagent_wait",
        "subagent_spawn",
        "subagent_send_input",
        "subagent_list",
        "subagent_close",
        "subagent_resume",
        "spawn_sub_agent",
        "session_new",
        "session_cancel",
    }
)

# Mirrors multimodal_config.MULTIMODAL_TOOL_NAMES union {"image_reading"}.
PTC_MULTIMODAL_TOOLS: frozenset[str] = frozenset(
    {
        "image_ocr",
        "visual_question_answering",
        "image_reading",
        "audio_transcription",
        "audio_question_answering",
        "audio_metadata",
        "video_understanding",
        "generate_image",
        "generate_visual",
        "generate_video",
        "check_video_status",
    }
)

PTC_CODING_MEMORY_TOOLS: frozenset[str] = frozenset(
    {
        "agent_memory_coding_memory_write",
        "agent_memory_coding_memory_read",
        "agent_memory_coding_memory_edit",
    }
)

PTC_AGENT_MEMORY_TOOLS: frozenset[str] = frozenset(
    {
        "agent_memory_conclude",
        "agent_memory_search",
        "agent_memory_read_md_file",
        "agent_memory_edit_md_file",
        "agent_memory_delete_md_file",
        "agent_memory_continuity_task",
    }
)

PTC_OUTER_DIRECT_TOOLS: frozenset[str] = (
    PTC_ENTRY_TOOLS
    | PTC_USER_INTERACTION_TOOLS
    | PTC_SUBAGENT_DELEGATION_TOOLS
    | PTC_MULTIMODAL_TOOLS
    | PTC_CODING_MEMORY_TOOLS
    | PTC_AGENT_MEMORY_TOOLS
)

# Script-direct tools ordered for deterministic output.
PTC_HIGH_FREQ_DIRECT_TOOLS: tuple[str, ...] = (
    "bash",
    "todo_write",
    "fetch_webpage",
    "read_file",
    "write_file",
    "edit_file",
    "grep",
    "glob",
    "skill_tool",
    "symphony_compose_graph",
    "tool_search",
    "tool_call",
)

PTC_HIGH_FREQ_DIRECT_SET: frozenset[str] = frozenset(PTC_HIGH_FREQ_DIRECT_TOOLS)

PTC_OUTER_HIDDEN_META_TOOLS: frozenset[str] = frozenset({"tool_search", "tool_call"})

_JS_IDENTIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_JS_RESERVED_WORDS = frozenset(
    {
        "break", "case", "catch", "class", "const", "continue", "debugger", "default",
        "delete", "do", "else", "enum", "export", "extends", "false", "finally",
        "for", "function", "if", "import", "in", "instanceof", "new", "null",
        "return", "super", "switch", "this", "throw", "true", "try", "typeof",
        "var", "void", "while", "with", "yield", "let", "static", "implements",
        "interface", "package", "private", "protected", "public", "await",
    }
)


def is_valid_js_identifier(name: str) -> bool:
    """Return True if *name* can be emitted unquoted in JS/TS property syntax."""
    return bool(_JS_IDENTIFIER_RE.match(name)) and name not in _JS_RESERVED_WORDS


def format_js_key(name: str) -> str:
    """Quote property or tool names containing hyphens, dots, slashes, or reserved words."""
    if is_valid_js_identifier(name):
        return name
    escaped = name.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def is_client_tool(tool_or_card: Any) -> bool:
    """Detect whether a registered tool or ToolCard belongs to ClientTool."""
    card = getattr(tool_or_card, "card", tool_or_card)
    for target in (tool_or_card, card):
        if target is None:
            continue
        execution = getattr(target, "execution", None)
        exec_val = getattr(execution, "value", execution)
        if isinstance(exec_val, str) and exec_val.strip().lower() == "client":
            return True
        if isinstance(target, Mapping):
            raw_exec = target.get("execution")
            raw_exec_val = getattr(raw_exec, "value", raw_exec)
            if isinstance(raw_exec_val, str) and raw_exec_val.strip().lower() == "client":
                return True
        cls_name = type(target).__name__
        if "ClientTool" in cls_name:
            return True
        if getattr(target, "is_client_tool", False) is True:
            return True
        metadata = getattr(target, "metadata", None)
        if isinstance(metadata, Mapping) and metadata.get("client_tool") is True:
            return True
    return False


def is_outer_direct_tool(name: str, tool_or_card: Any = None) -> bool:
    """Return True if *name* belongs to Class A (outer top-level direct tool)."""
    if name in PTC_OUTER_DIRECT_TOOLS:
        return True
    if tool_or_card is not None and is_client_tool(tool_or_card):
        return True
    return False


@dataclass(frozen=True, slots=True)
class PTCToolPartition:
    """Single-source-of-truth partition derived from one AbilityManager snapshot."""

    outer_direct_names: tuple[str, ...]
    high_freq_direct_cards: tuple[Any, ...]
    deferred_cards: tuple[Any, ...]
    all_script_tool_names: tuple[str, ...]
    all_tools_metadata: tuple[dict[str, str], ...]


def _extract_card_name(card: Any) -> str:
    if isinstance(card, Mapping):
        return str(card.get("name") or "").strip()
    return str(getattr(card, "name", "") or "").strip()


def _extract_card_description(card: Any) -> str:
    if isinstance(card, Mapping):
        raw = card.get("description") or ""
    else:
        raw = getattr(card, "description", "") or ""
    return _compress_jsdoc(str(raw))


def _extract_card_category(card: Any, name: str) -> str:
    if isinstance(card, Mapping):
        cat = card.get("category")
    else:
        cat = getattr(card, "category", None)
    if isinstance(cat, str) and cat.strip():
        return cat.strip()
    if name in {"read_file", "write_file", "edit_file", "grep", "glob", "list_files"}:
        return "filesystem"
    if name in {"bash", "powershell"}:
        return "shell"
    if name in {"tool_search", "tool_call"}:
        return "tool_discovery"
    if name.startswith("mcp__"):
        return "mcp"
    if name.startswith("memory_") or name.endswith("_memory") or name.startswith("ltm_"):
        return "memory"
    if name in {"fetch_webpage", "free_search", "paid_search"}:
        return "web"
    if name.startswith("cron_") or name.startswith("heartbeat_"):
        return "scheduling"
    if "skill" in name:
        return "skill"
    return "general"


def _extract_input_schema(card: Any) -> Mapping[str, Any]:
    if isinstance(card, Mapping):
        schema = card.get("input_params") or card.get("parameters") or {}
    else:
        schema = getattr(card, "input_params", None) or getattr(card, "parameters", None) or {}
    return schema if isinstance(schema, Mapping) else {}


def _compress_jsdoc(text: str, max_chars: int = 120) -> str:
    first_line = " ".join(text.strip().splitlines()[:1]).strip()
    first_line = re.sub(r"\s+", " ", first_line)
    first_line = first_line.replace("*/", "* /")
    if len(first_line) > max_chars:
        return first_line[: max_chars - 1].rstrip() + "…"
    return first_line


def _json_schema_to_ts(schema: Mapping[str, Any] | Any, *, depth: int = 0) -> str:
    if not isinstance(schema, Mapping):
        return "any"
    if "enum" in schema and isinstance(schema["enum"], Sequence) and not isinstance(schema["enum"], str):
        literals: list[str] = []
        for item in schema["enum"]:
            if isinstance(item, str):
                escaped = item.replace("\\", "\\\\").replace('"', '\\"')
                literals.append(f'"{escaped}"')
            elif isinstance(item, bool):
                literals.append("true" if item else "false")
            elif isinstance(item, (int, float)):
                literals.append(str(item))
        if literals:
            return " | ".join(literals)

    for union_key in ("anyOf", "oneOf"):
        variants = schema.get(union_key)
        if isinstance(variants, Sequence) and not isinstance(variants, str):
            rendered = [_json_schema_to_ts(v, depth=depth + 1) for v in variants]
            deduped = list(dict.fromkeys(rendered))
            if deduped:
                return " | ".join(deduped)

    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        parts = [_json_schema_to_ts({**schema, "type": t}, depth=depth) for t in schema_type]
        return " | ".join(dict.fromkeys(parts))

    if schema_type == "string":
        return "string"
    if schema_type in {"integer", "number"}:
        return "number"
    if schema_type == "boolean":
        return "boolean"
    if schema_type == "null":
        return "null"
    if schema_type == "array":
        items = schema.get("items")
        if depth >= 2 or not isinstance(items, Mapping):
            return "any[]"
        item_ts = _json_schema_to_ts(items, depth=depth + 1)
        if "\n" in item_ts or " | " in item_ts:
            return f"Array<{item_ts}>"
        return f"{item_ts}[]"
    if schema_type == "object" or "properties" in schema:
        props = schema.get("properties")
        if depth >= 3 or not isinstance(props, Mapping) or not props:
            return "Record<string, any>"
        required = set(schema.get("required") or [])
        indent = "  " * (depth + 2)
        closing_indent = "  " * (depth + 1)
        lines = ["{"]
        for prop_name, prop_schema in props.items():
            key_str = format_js_key(str(prop_name))
            opt = "" if prop_name in required else "?"
            prop_ts = _json_schema_to_ts(prop_schema, depth=depth + 1)
            default_note = ""
            if isinstance(prop_schema, Mapping) and "default" in prop_schema:
                default_val = prop_schema["default"]
                if isinstance(default_val, (str, int, float, bool)):
                    if isinstance(default_val, str):
                        default_note = f" // default {default_val!r}"
                    else:
                        rendered_default = (
                            str(default_val).lower() if isinstance(default_val, bool) else default_val
                        )
                        default_note = f" // default {rendered_default}"
            lines.append(f"{indent}{key_str}{opt}: {prop_ts};{default_note}")
        lines.append(f"{closing_indent}}}")
        return "\n".join(lines)
    return "any"


_HIGH_FREQ_RETURN_TYPES: dict[str, str] = {
    "bash": (
        "{ content: string } | { pid: number; status: string }"
    ),
    "todo_write": (
        "{ revision: string | null; todos: Array<{ id: string; content: string; "
        "status: string }> }"
    ),
    "fetch_webpage": "string",
    "read_file": (
        "{ content: string; file_path: string; line_count: number; "
        "start_line?: number; end_line?: number; next_offset?: number; "
        "multimodal?: Array<Record<string, unknown>> }"
    ),
    "write_file": (
        "{ file_path: string; bytes_written: number; type: string; "
        "created: boolean; original_file: string | null }"
    ),
    "edit_file": "{ file_path: string; replacements: number; created?: boolean }",
    "grep": (
        "{ stdout: string; stderr: string; exit_code: number; mode: "
        '"content" | "files_with_matches" | "count"; '
        "appliedOffset: number | null; appliedLimit: number | null; "
        "content?: string; filenames: string[]; numFiles: number; "
        "numLines?: number; numMatches?: number; count: number }"
    ),
    "glob": (
        "{ durationMs: number; numFiles: number; filenames: string[]; "
        "truncated: boolean; matching_files: string[]; count: number }"
    ),
    "skill_tool": (
        "{ skill_directory: string; skill_content: string; content: string; "
        "directory_tree?: string[]; directory_tree_truncated?: boolean; "
        "directory_tree_partial_errors?: string; discovered_skill_names: string[]; "
        "discovered_skill_names_truncated: boolean }"
    ),
    "symphony_compose_graph": "Record<string, unknown>",
    "tool_search": (
        "{ query: string; results: Array<{ name: string; description: string; "
        "parameters: Record<string, unknown> }>; count: number }"
    ),
    # The discovered tool determines this payload at runtime; it is still a
    # JSON value, never a host-side ToolOutput wrapper.
    "tool_call": "unknown",
}


def _return_type_for_card(name: str, schema: Mapping[str, Any]) -> str:
    """Return the model-facing result type for a live tool-card schema."""
    if name == "tool_search":
        properties = schema.get("properties")
        if isinstance(properties, Mapping) and "operation" in properties:
            # JiuwenSwarm's optimized catalogue serializes its listing/schema
            # response as text; openJiuwen's legacy progressive search returns
            # the structured query/results/count object instead.
            return "string"
    return _HIGH_FREQ_RETURN_TYPES.get(name, "any")


class PTCTypeDeclarationGenerator:
    """Stateless converter from AbilityManager tool cards to PTC partition & TS signatures."""

    @staticmethod
    def partition_tools(cards: Iterable[Any]) -> PTCToolPartition:
        """Partition all active tool cards into Classes A / B / C deterministically."""
        by_name: dict[str, Any] = {}
        for card in cards:
            name = _extract_card_name(card)
            if name and name not in by_name:
                by_name[name] = card

        outer_direct: list[str] = []
        high_freq: list[Any] = []
        deferred: list[Any] = []

        for name in PTC_HIGH_FREQ_DIRECT_TOOLS:
            if name in by_name and not is_outer_direct_tool(name, by_name[name]):
                high_freq.append(by_name[name])

        for name, card in by_name.items():
            if is_outer_direct_tool(name, card):
                outer_direct.append(name)
            elif name not in PTC_HIGH_FREQ_DIRECT_SET:
                deferred.append(card)

        deferred.sort(key=_extract_card_name)
        all_script_cards = [*high_freq, *deferred]
        all_script_names = tuple(_extract_card_name(c) for c in all_script_cards)
        all_tools_meta = tuple(
            {
                "name": _extract_card_name(c),
                "category": _extract_card_category(c, _extract_card_name(c)),
                "description": _extract_card_description(c),
            }
            for c in all_script_cards
        )
        return PTCToolPartition(
            outer_direct_names=tuple(sorted(outer_direct)),
            high_freq_direct_cards=tuple(high_freq),
            deferred_cards=tuple(deferred),
            all_script_tool_names=all_script_names,
            all_tools_metadata=all_tools_meta,
        )

    @staticmethod
    def render_ts_declarations(high_freq_cards: Sequence[Any]) -> str:
        """Render deterministic shallow TypeScript ``declare namespace tools`` block."""
        lines: list[str] = ["declare namespace tools {"]
        for card in high_freq_cards:
            name = _extract_card_name(card)
            if not name:
                continue
            desc = _extract_card_description(card)
            schema = _extract_input_schema(card)
            if desc:
                lines.append(f"  /** {desc} */")
            fn_name = name if is_valid_js_identifier(name) else f"[{format_js_key(name)}]"
            props = schema.get("properties") if isinstance(schema, Mapping) else None
            ret_ts = _return_type_for_card(name, schema)
            if isinstance(props, Mapping) and props:
                args_ts = _json_schema_to_ts(schema, depth=1)
                required = set(schema.get("required") or [])
                args_opt = "" if required else "?"
                lines.append(f"  {fn_name}(args{args_opt}: {args_ts}): Promise<{ret_ts}>;")
            else:
                lines.append(f"  {fn_name}(args?: Record<string, any>): Promise<{ret_ts}>;")
        lines.append("}")
        return "\n".join(lines)

    @staticmethod
    def render_deferred_catalogue(deferred_cards: Sequence[Any]) -> str:
        """Render compact grouped deferred-tool directory for PTCPromptSection."""
        if not deferred_cards:
            return "(No additional deferred tools registered in this session.)"
        grouped: dict[str, list[str]] = {}
        for card in deferred_cards:
            name = _extract_card_name(card)
            if not name:
                continue
            cat = _extract_card_category(card, name)
            grouped.setdefault(cat, []).append(name)
        lines: list[str] = []
        for cat in sorted(grouped):
            names = ", ".join(f"`{n}`" for n in sorted(grouped[cat]))
            lines.append(f"- **{cat}**: {names}")
        return "\n".join(lines)


__all__ = [
    "PTC_AGENT_MEMORY_TOOLS",
    "PTC_ENTRY_TOOLS",
    "PTC_HIGH_FREQ_DIRECT_SET",
    "PTC_HIGH_FREQ_DIRECT_TOOLS",
    "PTC_MULTIMODAL_TOOLS",
    "PTC_OUTER_DIRECT_TOOLS",
    "PTC_OUTER_HIDDEN_META_TOOLS",
    "PTC_SUBAGENT_DELEGATION_TOOLS",
    "PTC_USER_INTERACTION_TOOLS",
    "PTCToolPartition",
    "PTCTypeDeclarationGenerator",
    "format_js_key",
    "is_client_tool",
    "is_outer_direct_tool",
    "is_valid_js_identifier",
]
