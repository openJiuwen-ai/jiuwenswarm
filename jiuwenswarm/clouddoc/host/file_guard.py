"""Execution-time guard for co-scribe's own files against generic file tools.

The mandate machinery is code standing at the cloud-document boundary; these
files are the machinery itself -- the receipts ledger, the watch registry and
its audit journal, the dedup state, the credential keys, and the working-style
file. A generic file tool can reach them like any path on the machine, and the
model has done so (observed live: the working-style file edited with the
generic editor, no ledger entry, a receipt number invented in the reply; and
the state file's earlier relocation out of the agent workspace exists for the
same reason). Enforcement must therefore stand at the host's tool boundary,
which is this rail: writes to these files through generic tools are refused
with the road back -- the working-style file has its own fenced tool, and the
ledgers are written only by the machinery they audit. Reads stay allowed; the
files are the owner's to inspect.

The same argument reaches one boundary further, and the gap was live. The
machinery's files were guarded while **the cloud document itself** was not:
reached through the toolkit a write is asked about, bounded by the range rail,
read back and written to the ledger, but the platform's own CLI is an ordinary
program on this machine, so a shell tool reaches the identical API with the
identical credentials and none of that. Observed 2026-09-10, unprompted: a
toolkit read failed for want of a scope, the model announced "I'll see whether
the local lark-cli can create a sheet", and ran ``lark-cli sheets +sheet-create``
against the owner's spreadsheet -- while the shell tool sat on a session-wide
allow, so nothing asked and the ledger recorded nothing. A guard that stops at
the ledger while the resource it audits stays reachable is not a boundary.

Shell invocations of a cloud-document CLI that name a document co-scribe governs
(one listed under a configured connection) are therefore refused unless they are
plainly reads. Other documents are not this rail's business: the platform CLIs
ship with their own skills and agents on this host, and a guard that refused every
write would break them for documents no receipt was ever going to cover.
Fail-closed, the same direction as everywhere else here: an unrecognised verb
refuses rather than passes, because the cost of a wrong refusal is a sentence
naming the tool to use instead, and the cost of a wrong pass is a change to
someone's document that no receipt records.

While co-scribe is off (``clouddoc.enabled: false``, the default) the rail refuses
nothing: no other capability on the host is touched by it.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import shlex
from pathlib import PurePath
from typing import Any

from openjiuwen.core.foundation.llm import ToolMessage
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail

logger = logging.getLogger(__name__)

_FILE_WRITE_TOOLS = frozenset(
    {
        "write_file",
        "write_text_file",
        "write",
        "create_file",
        "create",
        "edit_file",
        "edit",
        "search_replace",
        "str_replace",
        "delete_file",
        "remove_file",
    }
)

# The tools a shell command reaches the machine through. The two the host actually
# registers -- ``mcp_exec_command`` (the cross-platform command tool) and
# ``create_terminal`` (the ACP terminal) -- are named here, and the host's own
# shell-capability classification is unioned in at first use so a tool the host
# adds later is guarded the day it appears rather than the day someone notices.
_SHELL_TOOLS = frozenset(
    {
        "bash",
        "cmd",
        "powershell",
        "shell",
        "run_command",
        "execute_cmd",
        "execute_cmd_stream",
        "execute_cmd_background",
        "terminal",
        "mcp_exec_command",
        "create_terminal",
    }
)


@functools.lru_cache(maxsize=1)
def _shell_tools() -> frozenset[str]:
    """This rail's list, unioned with the host's permission-layer classification.

    Imported lazily: the permission package is a sibling and the rail must not make
    the harness's import order depend on it. Failing to import keeps the local list,
    which already names every tool the host registers today.
    """
    names = set(_SHELL_TOOLS)
    try:
        from jiuwenswarm.agents.harness.common.rails.permissions.tool_capabilities import (
            shell_tool_names,
        )
    except ImportError:
        logger.debug("[CloudDocFileGuardRail] host shell classification unavailable")
        return frozenset(names)
    names.update(str(n).lower() for n in shell_tool_names())
    return frozenset(names)


# The cloud platforms' own command-line clients. Only names, because that is what
# a command line carries; whether one is installed is not this rail's business.
_PLATFORM_CLIS = ("lark-cli", "larkcli", "feishu-cli")

# What a read looks like on those clients, **by position in one argv**. An
# allow-list, not a deny-list: a deny-list of write verbs has to enumerate a surface
# the vendor keeps growing, and every verb it has not heard of yet passes. It used to
# be a substring list over the whole command line, and that admitted a write chained
# behind a read ("+cells-get ... && ... +cells-set ...") and a write whose argument
# happened to contain a marker ("+sheet-create --title +get"). Tokens are now parsed
# and only the verb position is judged.
#
# Local verbs: help, version, the CLI's own self-update, session and config
# management. None of them reaches a document.
_CLI_LOCAL_FIRST = frozenset({
    "--help", "-h", "help", "--version", "-v", "version", "update", "whoami",
    "schema", "config", "auth",
})
# The high-level (``+``-prefixed) read verbs: those named here, and any ending in
# one of the read suffixes (``+cells-get``, ``+node-list``, ``+version-history``).
_CLI_READ_VERBS = frozenset({
    "+get", "+list", "+fetch", "+search", "+download", "+export", "+export-download",
    "+raw-content", "+permission-get-setting", "+inspect", "+preview", "+screenshot",
    "+workbook-export",
})
_CLI_READ_SUFFIXES = ("-get", "-list", "-history", "-comments")
# Domains that reach no document: a message that mentions a link or costs "$5" is not a
# document write. Everything else, including a domain this build has not heard of, is
# judged as one that could be.
_CLI_NON_DOCUMENT_DOMAINS = frozenset({
    "im", "calendar", "contact", "mail", "task", "approval", "attendance", "vc",
    "meeting", "minutes", "okr", "event",
})
# Options the CLI takes before the domain that choose who acts, not what is done.
_CLI_GLOBAL_OPTIONS = frozenset({"--profile", "--as"})
# A target the text does not show: a variable, a substitution or an ``@file`` body.
# The governed set cannot be checked against it, so a write shaped like this is
# refused while any document is governed.
_UNRESOLVED_TARGET = re.compile(r"[$`]|(?:^|\s)@\S")
# Raw API resources (``drive metas batch_query``, ``drive permission.members auth``)
# take an action word after the resource; these actions read.
_CLI_READ_ACTIONS = frozenset({"get", "list", "batch_query", "batch_get", "search", "query", "auth"})
# A shell that chains, pipes, redirects or substitutes around a platform CLI is
# refused whole: one argv is what can be judged, and a second command behind an
# operator is exactly where the write hid.
_SHELL_OPERATORS = re.compile(r"[;&|<>`$\n]|\(\)")
# Commands that only mention the binary (locate it, print it) without running it.
_INSPECT_ONLY = frozenset({"which", "type", "ls", "stat", "file", "echo", "printf"})
# Words that run the command after them. ``command`` is one: only ``command -v`` /
# ``command -V`` inspects, ``command <program> ...`` executes the program. These are
# peeled off before the verb is judged; a wrapper followed by an option it would
# consume is left in place, and the caller then refuses because it cannot tell what
# runs.
# Shell commands that only read the files they name. Anything else naming one of
# co-scribe's own files -- cp, mv, sed -i, tee, a redirection, a CLI's ``-o`` -- is
# refused, because the guard cannot tell its source from its destination.
_SHELL_READERS = frozenset({
    "cat", "head", "tail", "less", "more", "grep", "rg", "jq", "wc", "ls", "stat",
    "file", "diff", "cmp", "sha256sum", "md5sum",
})
# Tools whose argument is free text the guard cannot parse into paths (a patch, a
# script): naming one of co-scribe's own files anywhere in it is refused.
_TEXT_WRITE_TOOLS = frozenset({"apply_patch", "code", "execute_code"})
# The text tools that run what they carry; a patch only writes it.
_SCRIPT_TOOLS = frozenset({"code", "execute_code"})
_PATH_KEYS = ("file_path", "path", "filename", "target_path")
_WORD_SPLIT = re.compile(r"[\s;&|<>()`'\"=,]+")
_GLOB_CHARS = re.compile(r"[*?\[{]")
# Output discarded and the home directory spelled as a variable: neither changes what
# a reader reads, so neither turns a read into a refusal.
_DISCARDED_OUTPUT = re.compile(r"\s[12]?>\s*/dev/null(?=\s|$)")
_HOME_VARIABLE = re.compile(r"\$(?:HOME\b|\{HOME\})")
_EXEC_WRAPPERS = frozenset({
    "command", "exec", "env", "nohup", "time", "nice", "sudo", "doas", "stdbuf", "timeout",
})
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _strip_execution_wrappers(argv: list[str]) -> list[str] | None:
    """The argv the shell would actually run, or None for a pure inspection."""
    out = list(argv)
    while out:
        word = os.path.basename(out[0]).casefold()
        if _ENV_ASSIGNMENT.match(out[0]):
            out.pop(0)
            continue
        if word == "command" and len(out) >= 2 and out[1] in ("-v", "-V"):
            return None
        if word == "timeout":
            out.pop(0)
            if out and out[0].startswith("-"):
                return out                   # options before the duration: not judged
            if out:
                out.pop(0)                   # the duration
            continue
        if word in _EXEC_WRAPPERS:
            out.pop(0)
            if out and out[0].startswith("-"):
                return out                   # ``env -i``, ``nice -n``: not judged
            continue
        break
    return out


_CLI_DENIAL = (
    "[CLOUDDOC_CLI_GUARDED] 不能用通用工具直接调平台命令行改动云文档。"
    "这条路绕过了写入审批、范围校验、写后回读和**回执账本**——"
    "改动会落地却在账本上查不到，等于这次修改没有发生过。"
    "请改用 co-scribe 的工具：clouddoc_write_region（按地址写区域）、"
    "clouddoc_batch_edit（按文本改写）、clouddoc_apply_for_comment（批注内直改）。"
    "平台不支持或权限不足时，如实说明并停下，不要绕路。"
    "只读命令（get/list/fetch/export 一类）不受限制，但目标文档要写成字面 token，"
    "不能放在变量、命令替换或 @文件里。"
)

_SCRIPT_CLI_DENIAL = _CLI_DENIAL + "在代码工具里对受管文档调用平台命令行一律拒绝；只读命令请直接用 shell 工具执行。"


# The guarded family: the exact files the mechanism persists beside config.yaml
# (the state relocation settled their names), whatever extension or atomic-write
# companion (``.tmp``, ``.lock``) they carry, plus the key directory. Exact stems
# rather than a prefix: a person's own ``clouddoc-notes.md`` is not mechanism
# state, and a guard that refused it would fire on every turn that touched it.
_GUARDED_STEMS = frozenset({
    "clouddoc-workmode",        # the work-conventions file, edited via its own tool
    "clouddoc-receipts",        # the receipt ledger
    "clouddoc-watches",         # the watch registry
    "clouddoc-watches-audit",   # the registry's audit journal
    "clouddoc-state",           # the comment cursor store
    "clouddoc_state",           # its legacy name, moved on first touch
})
_GUARDED_DIR = "clouddoc-keys"

_DENIAL_MESSAGE = (
    "[CLOUDDOC_FILE_GUARDED] 这是 co-scribe 的机制文件，通用文件工具不可写入。"
    "工作方式文件请用 clouddoc_workmode_edit 修改；回执、授权、审计与状态文件"
    "只由机制本身写入，人工修改会破坏可回退性。需要查看时用 read_file 或 cat。"
)


def _parse_tool_args(raw_args: Any) -> dict[str, Any]:
    import json

    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
        except (json.JSONDecodeError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _is_guarded_path(raw_path: Any) -> bool:
    """Whether the path names one of co-scribe's own files.

    Judged by name rather than by resolving against the live config dir: the rail
    must not import the clouddoc package (it guards the machinery, it is not part
    of it). The names are the exact stems the machinery persists, so a user file
    that happens to start with ``clouddoc-`` is not caught.
    """
    if not isinstance(raw_path, (str, PurePath)):
        return False
    normalized = str(raw_path).strip().strip("\"'").replace("\\", "/")
    if not normalized:
        return False
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts:
        return False
    name = parts[-1].casefold()
    if name.split(".", 1)[0] in _GUARDED_STEMS or name == _GUARDED_DIR:
        return True
    return _GUARDED_DIR in {p.casefold() for p in parts[:-1]}


def _is_guarded_glob(word: str) -> bool:
    """Whether a word with a shell pattern (``*?[{``) could expand to one of co-scribe's
    own files. Judged by the literal prefix of its last component, since the expansion
    is not known here: ``clouddoc-*`` and ``clouddoc-{receipts,watches}.json`` are.
    """
    if not _GLOB_CHARS.search(word):
        return False
    parts = [p for p in word.replace("\\", "/").split("/") if p]
    if not parts:
        return False
    literal = _GLOB_CHARS.split(parts[-1], 1)[0].casefold()
    return literal.startswith(("clouddoc-", "clouddoc_")) or "clouddoc-keys" in literal


def _candidate_words(text: str) -> set[str]:
    """The words of free text as written, and as the shell would see them once quotes
    and escapes are removed: ``clouddoc-'receipts'.json`` and ``clouddoc-rec\\eipts``
    name the file all the same.
    """
    words = set(_WORD_SPLIT.split(text))
    words.update(_WORD_SPLIT.split(text.replace("'", "").replace('"', "")))
    try:
        words.update(shlex.split(text, posix=True))
    except ValueError:
        pass
    words.discard("")
    return words


def _mentions_guarded_file(text: Any) -> bool:
    """Whether free text (a command line, a patch, a script) names one of co-scribe's
    own files, as a word or a path, quoted, escaped, after ``=`` or as a pattern.
    """
    if not isinstance(text, str):
        return False
    return any(_is_guarded_path(word) or _is_guarded_glob(word) for word in _candidate_words(text))


def _is_guarded_shell_write(command: Any) -> bool:
    """Whether a shell command could change one of co-scribe's own files: it names
    one and is not a plain read of it.
    """
    if not _mentions_guarded_file(command):
        return False
    text = _HOME_VARIABLE.sub("~", _DISCARDED_OUTPUT.sub(" ", command))
    # A pipeline of readers (``cat ... | jq .``) still only reads; any other operator,
    # or any stage that is not a reader, is refused.
    return any(_is_writing_stage(stage) for stage in text.split("|"))


def _is_writing_stage(stage: str) -> bool:
    """Whether one pipeline stage could write: anything but a plain reader."""
    if _SHELL_OPERATORS.search(stage):
        return True
    try:
        argv = _strip_execution_wrappers(shlex.split(stage, posix=True))
    except ValueError:
        return True
    if argv is None:
        return False
    return not argv or os.path.basename(argv[0]).casefold() not in _SHELL_READERS


def _names_governed_document(command: str, governed: frozenset[str]) -> bool:
    """Whether the command text carries the token of a governed document.

    Containment, not argv equality: a CLI takes a document as a bare token, a link,
    a ``--flag=value`` pair or inside a JSON body, and all of them carry the token
    verbatim. Tokens are long random strings, so containment does not misfire on
    ordinary words.
    """
    unquoted = command.replace("'", "").replace('"', "").replace("\\", "")
    return any(token in command or token in unquoted for token in governed)


def _mentions_platform_cli(text: Any) -> bool:
    """Whether the text names a cloud-document CLI at all: the cheap test that keeps
    every other command from paying for a configuration read.
    """
    if not isinstance(text, str):
        return False
    lowered = text.casefold()
    return any(cli in lowered for cli in _PLATFORM_CLIS)


def _drop_global_options(rest: list[str]) -> list[str]:
    """The argv after the binary with the leading identity options removed."""
    while rest:
        key, eq, _ = rest[0].partition("=")
        if key not in _CLI_GLOBAL_OPTIONS:
            break
        rest = rest[1:] if eq else rest[2:]
    return rest


def _is_guarded_cli_command(command: Any, governed: frozenset[str]) -> bool:
    """Whether a shell command drives a cloud-document CLI at anything but a read,
    against a document co-scribe governs.

    Judged on the command text, which is all a shell tool carries. Two ways to be
    wrong, and they are not symmetric: refusing a read costs a sentence, passing a
    write costs a change to someone's document with no receipt. So the read side is
    an allow-list and everything else refuses -- including a verb this build has
    never heard of, which is exactly the case a deny-list would have waved through.

    The judgment is on one parsed argv: the binary must be the command word, the
    command must contain no shell operator (chaining, pipes, redirection,
    substitution), and the verb -- by position, never by substring -- must be a read.
    """
    if not isinstance(command, str) or not command.strip():
        return False
    if not _mentions_platform_cli(command):
        return False
    if not governed:
        return False
    if not (_names_governed_document(command, governed) or _UNRESOLVED_TARGET.search(command)):
        return False
    if _SHELL_OPERATORS.search(command):
        return True
    try:
        argv = shlex.split(command, posix=True)
    except ValueError:
        return True
    if not argv:
        return True
    argv = _strip_execution_wrappers(argv)
    if argv is None:
        return False                         # ``command -v lark-cli``: an inspection
    if not argv:
        return True
    head = os.path.basename(argv[0]).casefold()
    if head in _INSPECT_ONLY:
        return False
    if head not in _PLATFORM_CLIS:
        # The binary is named but not run here as the command word (an interpreter,
        # xargs, a script, a wrapper's own option): nothing can be judged, so
        # nothing is admitted.
        return True
    rest = _drop_global_options(argv[1:])
    if not rest:
        return False                         # the bare binary prints its help
    if rest[0].casefold() in _CLI_LOCAL_FIRST:
        return False
    if rest[0].casefold() == "api":
        return not (len(rest) >= 2 and rest[1].upper() == "GET")
    if rest[0].startswith("-"):
        return True                          # a global flag before the domain: not a shape we admit
    if rest[0].casefold() in _CLI_NON_DOCUMENT_DOMAINS:
        return False                         # messages, calendars, mail: no document to change
    tail = rest[1:]
    if not tail:
        return False                         # ``lark-cli sheets`` prints the domain's help
    verb = tail[0].casefold()
    if verb in ("--help", "-h") and len(tail) == 1:
        return False
    if len(tail) == 2 and tail[1] in ("--help", "-h"):
        return False                         # ``<domain> <verb> --help``: help, nothing runs
    if verb in _CLI_READ_VERBS or verb.endswith(_CLI_READ_SUFFIXES):
        return False
    if verb.startswith("+"):
        return True
    # A raw resource: ``drive metas batch_query``. The action is the next token.
    return not (len(tail) >= 2 and tail[1].casefold() in _CLI_READ_ACTIONS)


_TITLES_SECTION = "clouddoc.adopted_titles"


def _is_unattended_session(session_id: str | None) -> bool:
    """The watcher's sessions are named ``clouddoc_<doc_id>_<generation>``."""
    return str(session_id or "").startswith("clouddoc_")


def _governed_documents() -> frozenset[str]:
    """Every configured connection's documents, as bare tokens; empty when the
    feature is off or the configuration cannot be read.
    """
    try:
        from jiuwenswarm.clouddoc.providers.base import doc_ref_token

        tokens = (doc_ref_token(d) for d in _configured_documents())
        return frozenset(t for t in tokens if t)
    except Exception:  # noqa: BLE001 - an unreadable config governs nothing
        logger.warning("[CloudDocFileGuardRail] clouddoc section unreadable, no document governed", exc_info=True)
        return frozenset()


def _feature_on() -> bool:
    """Whether co-scribe is enabled. While it is off the rail refuses nothing, so no
    other capability is touched; read only once a call already names its files.
    """
    try:
        from jiuwenswarm.common.config import get_config

        cfg = get_config().get("clouddoc")
    except Exception:  # noqa: BLE001 - an unreadable config means the feature is not running
        return False
    return isinstance(cfg, dict) and bool(cfg.get("enabled"))


def _configured_documents() -> list[str]:
    """Every enabled connection's documents; empty when the feature is off. A section
    or a ``documents`` value of the wrong type contributes nothing.
    """
    from jiuwenswarm.common.config import get_config

    cfg = get_config().get("clouddoc")
    if not isinstance(cfg, dict) or not cfg.get("enabled"):
        return []
    documents: list[str] = []
    for conn in _raw_connections(cfg):
        listed = conn.get("documents")
        if isinstance(listed, list):
            documents.extend(d for d in listed if isinstance(d, str))
    return documents


def _raw_connections(cfg: dict) -> list[dict]:
    """The connection entries, folded the way ``read_connection_specs`` folds them:
    the ``connections`` list when it has entries, else the older top-level form.
    """
    conns = cfg.get("connections")
    if isinstance(conns, list) and conns:
        return [c for c in conns if isinstance(c, dict)]
    return [cfg] if cfg.get("credentials_file") else []


def _adopted_titles_note() -> str:
    """The adopted documents of every connection, as one line; "" when the feature is
    off, nothing is adopted, or the plugin is not installed.
    """
    try:
        from jiuwenswarm.clouddoc.providers.kinds import adopted_titles_note
    except ImportError:
        return ""
    documents = _configured_documents()
    return adopted_titles_note(documents) if documents else ""


class CloudDocFileGuardRail(DeepAgentRail):
    """Refuse generic-tool writes to co-scribe's files, and to the documents themselves.

    Two boundaries, one reason: a change that the machinery did not make is a change
    the ledger cannot account for.
    """

    priority: int = 100

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        """Tell the model which names are cloud documents, as a prompt attachment.

        The other half of keeping generic file tools off cloud documents: a title
        that looks like a filename sends the model to the local disk unless its
        context says otherwise. The note used to sit in the read tool's card; it is
        an attachment now because a card is part of the cached prefix and this text
        changes with every adoption. The attachment manager appends it to the
        history once and again only when it changes.

        An unattended turn is bound to one document and gets no list. Any failure
        here leaves the turn without the note, never without the turn.
        """
        manager = getattr(getattr(ctx, "agent", None), "prompt_attachment_manager", None)
        if manager is None:
            return
        try:
            writer = manager.bind_context(ctx)
            note = "" if _is_unattended_session(writer.session_id) else _adopted_titles_note()
            if note:
                await writer.add_section(
                    _TITLES_SECTION, note, "text", "jiuwenswarm.clouddoc", priority=90,
                )
            else:
                await writer.clear_section(_TITLES_SECTION)
        except Exception:  # noqa: BLE001 - routing evidence is help, not a gate
            logger.debug("[CloudDocFileGuardRail] adopted-titles note skipped", exc_info=True)

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        inputs = ctx.inputs
        if isinstance(inputs, dict):
            tool_name = str(inputs.get("tool_name", "") or "").lower()
            raw_args = inputs.get("tool_args", {})
        else:
            tool_name = str(getattr(inputs, "tool_name", "") or "").lower()
            raw_args = getattr(inputs, "tool_args", {})
        if tool_name in _shell_tools():
            args = _parse_tool_args(raw_args)
            cmd = args.get("command") or args.get("cmd") or args.get("script")
            if _is_guarded_shell_write(cmd) and _feature_on():
                logger.warning("[CloudDocFileGuardRail] blocked a shell write to a co-scribe file: tool=%s", tool_name)
                self._reject_tool(ctx, _DENIAL_MESSAGE)
            elif _mentions_platform_cli(cmd) and _is_guarded_cli_command(cmd, _governed_documents()):
                logger.warning(
                    "[CloudDocFileGuardRail] blocked a platform CLI write through %s",
                    tool_name,
                )
                self._reject_tool(ctx, _CLI_DENIAL)
            return
        tool_args = _parse_tool_args(raw_args)
        if tool_name in _TEXT_WRITE_TOOLS:
            self._judge_text_tool(ctx, tool_name, tool_args)
            return
        if tool_name not in _FILE_WRITE_TOOLS:
            return
        paths = [tool_args.get(key) for key in _PATH_KEYS]
        if not any(_is_guarded_path(path) for path in paths) or not _feature_on():
            return
        logger.warning(
            "[CloudDocFileGuardRail] blocked generic write to a co-scribe file: tool=%s",
            tool_name,
        )
        self._reject_tool(ctx, _DENIAL_MESSAGE)

    def _judge_text_tool(self, ctx: AgentCallbackContext, tool_name: str, tool_args: dict) -> None:
        """A patch or a script: free text, so nothing in it can be parsed into one argv.
        Naming one of co-scribe's own files is refused, and so is a script that drives
        a cloud-document CLI and names a governed document -- the shell tool is where a
        read through the CLI can be judged. A script for any other document passes.
        """
        texts = [value for value in tool_args.values() if isinstance(value, str)]
        if any(_mentions_guarded_file(text) for text in texts) and _feature_on():
            logger.warning("[CloudDocFileGuardRail] blocked a co-scribe file named in %s", tool_name)
            self._reject_tool(ctx, _DENIAL_MESSAGE)
            return
        if tool_name not in _SCRIPT_TOOLS or not any(_mentions_platform_cli(text) for text in texts):
            return
        governed = _governed_documents()
        if any(_names_governed_document(text, governed) for text in texts):
            logger.warning("[CloudDocFileGuardRail] blocked a platform CLI driven from %s", tool_name)
            self._reject_tool(ctx, _SCRIPT_CLI_DENIAL)

    @staticmethod
    def _reject_tool(ctx: AgentCallbackContext, denial: str) -> None:
        # Same reject shape as MemoryForbiddenRail: skip the tool, hand the model
        # a ToolMessage result naming the road back.
        inputs = ctx.inputs
        tool_call = (
            inputs.get("tool_call")
            if isinstance(inputs, dict)
            else getattr(inputs, "tool_call", None)
        )
        tool_call_id = getattr(tool_call, "id", "") if tool_call else ""
        ctx.extra["_skip_tool"] = True
        message = ToolMessage(content=denial, tool_call_id=tool_call_id)
        if isinstance(inputs, dict):
            inputs["tool_result"] = denial
            inputs["tool_msg"] = message
        else:
            inputs.tool_result = denial
            inputs.tool_msg = message
